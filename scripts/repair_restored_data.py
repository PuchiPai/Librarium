"""Исправление подтверждённых расхождений в восстановленной базе."""

import argparse
import json
from collections import Counter, defaultdict

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from clean_data import REPORTS_DIR, merge_group, normalize_record
from load_database import Book, Source, SourceRecord, create_database_engine, insert_book


# (Источник, ID записи, ID старой книги, год из каталога).
# У Accounts and Papers два тома 1939 года (№ 21 и № 23), подтверждённые в API.
CONFIRMED_SPLITS = (
    ("google_books", "VtU80AEACAAJ", 678, 1844),
    ("google_books", "g319JXsTN1oC", 679, 1883),
    ("google_books", "-mA0AQAAMAAJ", 704, 1919),
    ("internet_archive", "bwb_S0-DTS-612_64_z1z6", 1662, 1968),
    ("internet_archive", "accountspapers0021vari_n1f1", 1764, 1939),
    ("internet_archive", "accountspapers0023vari_n9d9", 1764, 1939),
    ("internet_archive", "bwb_S0-DBC-905_5", 1935, 1967),
)


def repair(session):
    session.execute(text("SELECT pg_advisory_xact_lock(735834012)"))
    rows = session.execute(
        select(Source.code, SourceRecord).join(Source, Source.id == SourceRecord.source_id)
    ).all()
    by_identity = {(code, row.external_id): row for code, row in rows}
    normalized = {row.id: normalize_record(code, row.raw_data) for code, row in rows}
    original_links = {row.id: row.book_id for _, row in rows}
    book_ids = set(session.scalars(select(Book.id)))
    changes = []

    for code, external_id, old_book_id, year in CONFIRMED_SPLITS:
        row = by_identity[(code, external_id)]
        record = normalized[row.id]
        old_book = session.get(Book, old_book_id)
        if record["published_year"] != year or old_book is None:
            raise ValueError(f"Исходные данные отличаются от проверенной версии: {external_id}")
        if not any(other.book_id == old_book_id and other.source_url == old_book.url
                   and other.id != row.id for _, other in rows):
            raise ValueError(f"У старой книги не найдена исходная запись: {old_book_id}")
        data = merge_group([record])
        if row.book_id != old_book_id:
            if session.get(Book, row.book_id).dedup_key == data["dedup_key"]:
                continue
            raise ValueError(f"Связь уже изменена: {external_id}")
        new_book = insert_book(session, data)
        row.book_id = new_book.id
        changes.append({"source": code, "external_id": external_id, "year": year,
                        "old_book_id": old_book_id, "new_book_id": new_book.id})

    by_book = defaultdict(list)
    for _, row in rows:
        by_book[row.book_id].append(normalized[row.id])
    if not book_ids.issubset(by_book):
        raise ValueError("Обнаружена книга без исходных записей.")

    date_stats = Counter()
    for book in session.scalars(select(Book)):
        records = by_book[book.id]
        available = [record for record in records if record["published_year"] is not None]
        years = {record["published_year"] for record in available}
        current = book.published_date, book.published_year
        electronic_dates = {record["raw_data"].get("issued") for record in records
                            if record["source"] == "gutenberg"}
        if len(years) == 1:
            preferred = next((record for record in available if record["url"] == book.url),
                             min(available, key=lambda record: (record["source"], record["external_id"])))
            new_date = preferred["published_date"], preferred["published_year"]
            if new_date != current:
                date_stats["filled_from_catalog" if current[1] is None else "corrected_from_catalog"] += 1
                book.published_date, book.published_year = new_date
        elif current[0] and current[0] in electronic_dates:
            book.published_date, book.published_year = None, None
            date_stats["cleared_electronic_release_date"] += 1
        if len(years) > 1:
            date_stats["books_with_conflicting_catalog_years"] += 1

    session.flush()
    changed_links = {row.id for _, row in rows if row.book_id != original_links[row.id]}
    allowed_links = {by_identity[(change["source"], change["external_id"])].id for change in changes}
    if changed_links != allowed_links:
        raise ValueError("Обнаружены незапланированные изменения связей.")
    return {"moved_source_records": changes, "publication_dates": dict(date_stats)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true",
                        help="Сохранить изменения. Без флага строки откатываются, ID могут сдвинуться.")
    args = parser.parse_args()
    engine = create_database_engine()
    try:
        with Session(engine) as session:
            report = repair(session)
            if args.apply:
                session.commit()
            else:
                session.rollback()
    finally:
        engine.dispose()
    output = json.dumps(report, ensure_ascii=False, indent=2)
    if args.apply and (report["moved_source_records"] or any(
        name.startswith(("filled", "corrected", "cleared")) for name in report["publication_dates"]
    )):
        (REPORTS_DIR / "restored_data_repair.json").write_text(output + "\n", encoding="utf-8")
    print(output)


if __name__ == "__main__":
    main()
