"""Планирует и применяет согласованное исправление исторических связей."""

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from clean_data import REPORTS_DIR, ROOT_DIR
from load_database import (
    BOOKS_FILE, RECORDS_FILE, Book, BookAuthor, SourceRecord, create_database_engine,
    get_or_create_author, insert_book, load_new_records, read_jsonl,
)


PLAN_FILE = REPORTS_DIR / "edition_reconciliation_plan.json"
RESULT_FILE = REPORTS_DIR / "edition_reconciliation_result.json"


def build_plan(connection, records, books):
    rows = connection.execute(text("""
        SELECT sr.id, sr.book_id, s.code, sr.external_id, sr.source_url, b.url AS book_url
        FROM source_records sr JOIN sources s ON sr.source_id = s.id
        JOIN books b ON b.id = sr.book_id ORDER BY sr.id
    """)).mappings().all()
    keys = {(record["source"], record["external_id"]): record["book_key"] for record in records}
    old_groups = defaultdict(list)
    desired_groups = defaultdict(list)
    for row in rows:
        identity = row["code"], row["external_id"]
        if identity not in keys:
            raise ValueError(f"В подготовленных данных нет источника {identity}")
        old_groups[row["book_id"]].append(row)
        desired_groups[keys[identity]].append(row)

    book_for_key = {}
    split_books = set()
    for book_id, group in old_groups.items():
        counts = Counter(keys[(row["code"], row["external_id"])] for row in group)
        if len(counts) > 1:
            split_books.add(book_id)
        anchor = min(group, key=lambda row: (
            not (row["book_url"] and row["book_url"] == row["source_url"]),
            -counts[keys[(row["code"], row["external_id"])]], row["id"],
        ))
        key = keys[(anchor["code"], anchor["external_id"])]
        if key in book_for_key:
            raise ValueError(f"Две старые книги требуют сохранения одного издания: {key}")
        book_for_key[key] = book_id

    moves = [
        {"source_record_id": row["id"], "source": row["code"], "external_id": row["external_id"],
         "old_book_id": row["book_id"], "target_book_id": book_for_key.get(key), "target_key": key}
        for key, group in sorted(desired_groups.items())
        for row in group if row["book_id"] != book_for_key.get(key)
    ]
    return {
        "processed_sha256": {file.name: hashlib.sha256(file.read_bytes()).hexdigest()
                             for file in (BOOKS_FILE, RECORDS_FILE)},
        "existing_source_records": len(rows),
        "new_source_records": len(records) - len(rows),
        "final_editions": len(books),
        "historical_books_to_split": sorted(split_books),
        "source_record_moves": moves,
        "existing_book_for_group": book_for_key,
    }


def check_backup(path):
    checksum = path.with_suffix(".sha256").read_text(encoding="ascii").split()[0]
    if hashlib.sha256(path.read_bytes()).hexdigest() != checksum:
        raise ValueError("Контрольная сумма резервной копии не совпадает.")
    return checksum


def baseline_snapshot(connection):
    queries = {
        "books": "SELECT id, dedup_key FROM books",
        "authors": "SELECT id, name, normalized_name FROM authors",
        "book_authors": "SELECT book_id, author_id, position FROM book_authors",
        "sources": "SELECT id, code, name FROM sources",
        "source_records": """SELECT id, source_id, external_id, source_url, raw_data::text,
                                    price, price_currency, collected_at FROM source_records""",
    }
    return {table: set(map(tuple, connection.execute(text(query))))
            for table, query in queries.items()}


def update_existing_book(session, book, data, rebuild):
    changes = Counter()
    fields = ("title", "normalized_title", "publisher", "published_date", "published_year",
              "description", "page_count", "language", "isbns", "categories", "url",
              "image_url", "catalog_issue")
    for name in fields:
        old, new = getattr(book, name), data[name]
        if old != new and (rebuild or name in ("isbns", "catalog_issue") or not old and new):
            setattr(book, name, new)
            changes[name] += 1
    if rebuild or not session.scalar(select(BookAuthor.book_id).where(
        BookAuthor.book_id == book.id
    ).limit(1)):
        for position, name in enumerate(data["authors"], 1):
            author = get_or_create_author(session, name)
            if author and session.get(BookAuthor, (book.id, author.id)) is None:
                session.add(BookAuthor(book_id=book.id, author_id=author.id, position=position))
                changes["author_links_added"] += 1
    return changes


def apply_plan(session, plan, records, books):
    before = baseline_snapshot(session)
    book_for_key = dict(plan["existing_book_for_group"])
    split_ids = set(plan["historical_books_to_split"])
    changes = Counter()
    data_by_key = {data["dedup_key"]: data for data in books}
    for key, book_id in book_for_key.items():
        book = session.get(Book, book_id)
        changes.update(update_existing_book(session, book, data_by_key[key], book_id in split_ids))

    moved = []
    for move in plan["source_record_moves"]:
        key = move["target_key"]
        if key not in book_for_key:
            book_for_key[key] = insert_book(session, data_by_key[key]).id
        new_id = book_for_key[key]
        session.get(SourceRecord, move["source_record_id"]).book_id = new_id
        moved.append(move | {"target_book_id": new_id})
    session.flush()
    imported = load_new_records(session, books, records)
    session.flush()

    verified = build_plan(session, records, books)
    count = session.scalar(select(text("count(*)")).select_from(Book))
    if (verified["source_record_moves"] or verified["new_source_records"]
            or count != plan["final_editions"]
            or imported["new_records"] != plan["new_source_records"]):
        raise ValueError("Группы источников или итоговые количества не совпадают с планом.")
    after = baseline_snapshot(session)
    if any(not rows.issubset(after[table]) for table, rows in before.items()):
        raise ValueError("После загрузки не сохранились прежние данные или исходный JSON.")
    return {"moved_source_records": moved, "updated_fields": dict(changes),
            "imported": dict(imported), "books": count}


def write_report(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan-file", type=Path, default=PLAN_FILE)
    parser.add_argument("--result-file", type=Path, default=RESULT_FILE)
    parser.add_argument("--apply", action="store_true", help="Применить ранее сохранённый план.")
    parser.add_argument("--backup", type=Path, help="Дамп и одноимённый файл SHA-256.")
    args = parser.parse_args()
    if args.apply and args.backup is None:
        parser.error("--apply требует --backup")
    records, books = read_jsonl(RECORDS_FILE), read_jsonl(BOOKS_FILE)
    engine = create_database_engine()
    try:
        with Session(engine) as session:
            if args.apply:
                digest = check_backup(args.backup)
                session.execute(text("SELECT pg_advisory_xact_lock(735834012)"))
                plan = build_plan(session, records, books)
                if plan != json.loads(args.plan_file.read_text(encoding="utf-8")):
                    raise ValueError("Содержимое базы или исходные файлы изменились после сверки.")
                migration = (ROOT_DIR / "database" / "003_catalog_presentation.sql").read_text(encoding="utf-8")
                body = migration.replace("BEGIN;", "", 1).rsplit("COMMIT;", 1)[0]
                session.connection().exec_driver_sql(body)
                result = apply_plan(session, plan, records, books)
                session.commit()
                write_report(args.result_file, result | {"backup_sha256": digest})
                print("Транзакция сохранена. Итоговое число изданий:", result["books"])
            else:
                session.execute(text("SET TRANSACTION READ ONLY"))
                plan = build_plan(session, records, books)
                write_report(args.plan_file, plan)
                print("Исторических книг для разделения:", len(plan["historical_books_to_split"]))
                print("Исторических связей для переноса:", len(plan["source_record_moves"]))
                print("Новых записей источников:", plan["new_source_records"])
                print("Ожидаемое число изданий:", plan["final_editions"])
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
