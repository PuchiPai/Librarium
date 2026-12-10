"""Проверка содержимого PostgreSQL и соответствия локальным выгрузкам."""

import json
from collections import Counter, defaultdict
from datetime import datetime, timezone

from sqlalchemy import inspect

from clean_data import RAW_DIR, REPORTS_DIR, SOURCES, normalize_record, read_supplements
from load_database import BOOKS_FILE, RECORDS_FILE, create_database_engine, read_jsonl


def main():
    raw = {
        (code, str(row["external_id"])): row
        for code, source in SOURCES.items()
        for row in read_jsonl(RAW_DIR / source["file"])
    }
    cleaned = {
        (row["source"], row["external_id"]): row["book_key"]
        for row in read_jsonl(RECORDS_FILE)
    }
    groups = {row["dedup_key"] for row in read_jsonl(BOOKS_FILE)}
    supplements = read_supplements()
    fields = ("title", "url", "authors", "description", "publisher", "published_year",
              "isbns", "categories", "language", "image_url")
    quality = defaultdict(Counter)
    database_groups = defaultdict(set)
    cleaned_groups = defaultdict(set)
    source_books = defaultdict(set)
    eligible_books = defaultdict(set)
    editions = defaultdict(list)
    missing_or_different = 0
    valid_urls = 0
    priced = 0
    dated = 0
    engine = create_database_engine()
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            rows = connection.exec_driver_sql("""
                SELECT s.code, sr.external_id, sr.book_id, sr.source_url, sr.raw_data,
                       sr.price, sr.collected_at, b.catalog_issue
                FROM source_records sr JOIN sources s ON sr.source_id = s.id
                JOIN books b ON b.id = sr.book_id
            """).all()
            counts = {table: connection.exec_driver_sql(f"SELECT count(*) FROM {table}").scalar()
                      for table in ("books", "authors", "book_authors", "source_records", "sources")}
            schema = inspect(connection)
            catalog_books = connection.exec_driver_sql("SELECT count(*) FROM catalog_books").scalar()
            catalog_images = connection.exec_driver_sql(
                "SELECT count(*) FROM catalog_books WHERE image_url IS NOT NULL"
            ).scalar()
            issue_counts = dict(connection.exec_driver_sql(
                "SELECT catalog_issue, count(*) FROM books WHERE catalog_issue IS NOT NULL GROUP BY catalog_issue"
            ).all())
            indexes = {table: [index["name"] for index in schema.get_indexes(table)] for table in counts}
            valid_constraints = connection.exec_driver_sql("""
                SELECT contype, count(*) FROM pg_constraint
                WHERE connamespace = current_schema()::regnamespace
                    AND convalidated AND contype IN ('p', 'f', 'u', 'c')
                GROUP BY contype
            """).all()
    finally:
        engine.dispose()

    for code, external_id, book_id, url, payload, price, collected_at, issue in rows:
        identity = code, external_id
        missing_or_different += raw.get(identity) != payload
        valid_urls += bool(url and url.startswith(("https://", "http://")))
        priced += price is not None
        dated += collected_at is not None
        original = normalize_record(code, payload)
        record = normalize_record(code, payload, supplements.get(identity))
        coverage = quality[code]
        coverage["records"] += 1
        coverage["placeholder_titles"] += record["normalized_title"] in ("unknown", "untitled")
        for field in fields:
            coverage[field] += bool(record[field])
            if not original[field] and record[field]:
                coverage[f"{field}_from_additional_metadata"] += 1
        coverage["price"] += price is not None
        source_books[code].add(book_id)
        if issue is None:
            eligible_books[code].add(book_id)
            coverage["catalog_records"] += 1
        editions[book_id].append({
            "source": code, "external_id": external_id, "title": record["title"], "url": url,
            "published_year": record["published_year"], "isbn13": record["isbns"],
            "publisher": record["publisher"], "language": record["language"], "authors": record["authors"],
        })
        key = cleaned.get(identity)
        if key is not None:
            database_groups[book_id].add(key)
            cleaned_groups[key].add(book_id)

    for code, coverage in quality.items():
        coverage["distinct_linked_books"] = len(source_books[code])
        coverage["distinct_catalog_editions"] = len(eligible_books[code])
        coverage["distinct_cleaned_groups"] = len({key for (source, _), key in cleaned.items()
                                                   if source == code})
    shared = {book_id: sorted(items, key=lambda item: item["source"])
              for book_id, items in sorted(editions.items())
              if len({item["source"] for item in items}) > 1}
    combinations = Counter("+".join(sorted({item["source"] for item in items})) for items in shared.values())
    report = {
        "audited_at_utc": datetime.now(timezone.utc).isoformat(),
        "rows": counts,
        "source_quality": dict(quality),
        "https_or_http_links": valid_urls,
        "prices": priced,
        "known_collection_timestamps": dated,
        "database_raw_missing_or_different_from_jsonl": missing_or_different,
        "database_books_without_source": counts["books"] - len({row.book_id for row in rows}),
        "processed_groups": len(groups),
        "catalog_editions": catalog_books,
        "catalog_editions_with_image": catalog_images,
        "catalog_data_issues": issue_counts,
        "editions_in_multiple_sources": len(shared),
        "edition_source_combinations": dict(combinations),
        "multisource_editions": shared,
        "database_books_spanning_multiple_processed_groups":
            sum(len(keys) > 1 for keys in database_groups.values()),
        "processed_groups_spanning_multiple_database_books":
            sum(len(book_ids) > 1 for book_ids in cleaned_groups.values()),
        "indexes_excluding_primary_keys": indexes,
        "validated_constraints": dict(valid_constraints),
    }
    path = REPORTS_DIR / "database_audit.json"
    output = json.dumps(report, ensure_ascii=False, indent=2)
    path.write_text(output + "\n", encoding="utf-8")
    print(output)

    expected = raw.keys() == cleaned.keys() == {(row.code, row.external_id) for row in rows}
    covers = groups == set(cleaned_groups) == set(cleaned.values())
    agrees = (len(groups) == counts["books"] and not report["database_books_without_source"]
              and not report["database_books_spanning_multiple_processed_groups"]
              and not report["processed_groups_spanning_multiple_database_books"])
    return 0 if expected and covers and agrees and missing_or_different == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
