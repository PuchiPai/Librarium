"""Интеграционные тесты в pg_temp с откатом и реальными входными данными."""

import json

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from clean_data import ROOT_DIR
from load_database import BOOKS_FILE, RECORDS_FILE, create_database_engine, load_new_records, read_jsonl
from reconcile_editions import PLAN_FILE, apply_plan, build_plan


TABLES = {
    "sources": "id, code, name",
    "books": "id, dedup_key, title, normalized_title, publisher, published_date, published_year, "
             "description, page_count, language, isbns, categories, url",
    "authors": "id, name, normalized_name",
    "book_authors": "book_id, author_id, position",
    "source_records": "id, book_id, source_id, external_id, source_url, raw_data, price, price_currency, collected_at",
}


def install_temp_schema(connection):
    for sql_file in sorted((ROOT_DIR / "database").glob("*.sql")):
        body = sql_file.read_text(encoding="utf-8").replace("BEGIN;", "", 1).rsplit("COMMIT;", 1)[0]
        connection.exec_driver_sql(body.replace("public.", "pg_temp."))
    connection.exec_driver_sql("SET LOCAL search_path TO pg_temp, public")


def copy_baseline(connection):
    for table, columns in TABLES.items():
        if table == "books" and connection.exec_driver_sql("""
            SELECT EXISTS (SELECT 1 FROM information_schema.columns
                           WHERE table_schema = 'public' AND table_name = 'books' AND column_name = 'image_url')
        """).scalar_one():
            columns += ", image_url, catalog_issue"
        connection.exec_driver_sql(
            f"INSERT INTO pg_temp.{table} ({columns}) SELECT {columns} FROM public.{table}"
        )
        if table != "book_authors":
            connection.exec_driver_sql(
                f"SELECT setval(pg_get_serial_sequence('pg_temp.{table}', 'id'), max(id)) FROM pg_temp.{table}"
            )


def assert_constraint(session, query, expected_code):
    try:
        with session.begin_nested():
            session.execute(text(query))
    except IntegrityError as error:
        assert error.orig.sqlstate == expected_code, str(error.orig)
    else:
        raise AssertionError(f"Ограничение не остановило запрос: {query}")


def test_fresh_load(engine, books, records):
    with engine.connect() as connection:
        install_temp_schema(connection)
        with Session(bind=connection) as session:
            stats = load_new_records(session, books, records)
            session.flush()
            assert stats["new_records"] == len(records) and stats["new_books"] == len(books), stats
            again = load_new_records(session, books, records)
            assert again["new_records"] == again["new_books"] == 0, again
            savepoint = session.begin_nested()
            try:
                session.execute(text("""
                    UPDATE source_records SET book_id = (
                        SELECT max(id) FROM books
                    ) WHERE id = (
                        SELECT min(id) FROM source_records
                        WHERE book_id IN (SELECT book_id FROM source_records GROUP BY book_id HAVING count(*) > 1)
                    )
                """))
                try:
                    load_new_records(session, books, records)
                except ValueError as error:
                    assert "Группы расходятся" in str(error), error
                else:
                    raise AssertionError("Загрузчик принял конфликт существующих связей.")
            finally:
                savepoint.rollback()
            assert_constraint(session, """
                INSERT INTO source_records (book_id, source_id, external_id, raw_data)
                SELECT book_id, source_id, external_id, raw_data FROM source_records LIMIT 1
            """, "23505")
            assert_constraint(session, "INSERT INTO book_authors VALUES (-1, -1, 1)", "23503")
            assert_constraint(session, "UPDATE books SET catalog_issue = 'invalid' WHERE id = 1", "23514")
            view_count = session.execute(text("SELECT count(*) FROM catalog_books")).scalar_one()
            assert view_count == sum(not book["catalog_issue"] for book in books), view_count
        connection.rollback()
    print("Пустая схема: миграции, загрузка, повтор, отклонение конфликта связей, FK, UNIQUE, CHECK и витрина проверены.")


def test_reconciliation_on_copy(engine, books, records, plan_file):
    with engine.connect() as connection:
        install_temp_schema(connection)
        copy_baseline(connection)
        with Session(bind=connection) as session:
            actual_plan = build_plan(session, records, books)
            assert actual_plan == json.loads(plan_file.read_text(encoding="utf-8"))
            result = apply_plan(session, actual_plan, records, books)
            assert len(result["moved_source_records"]) == len(actual_plan["source_record_moves"])
            assert build_plan(session, records, books)["source_record_moves"] == []
        connection.rollback()
    print("Копия рабочей базы: согласованный план отработал, прежние строки и исходный JSON сохранены.")


def main():
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-historical-plan", action="store_true",
                        help="Дополнительно испытать согласованный план на копии базы до его применения.")
    parser.add_argument("--plan-file", type=Path, default=PLAN_FILE)
    args = parser.parse_args()
    books, records = read_jsonl(BOOKS_FILE), read_jsonl(RECORDS_FILE)
    engine = create_database_engine()
    try:
        test_fresh_load(engine, books, records)
        if args.check_historical_plan:
            test_reconciliation_on_copy(engine, books, records, args.plan_file)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
