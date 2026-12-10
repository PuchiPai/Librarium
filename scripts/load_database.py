
import argparse
import json
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation
import re
import sys
from pathlib import Path

from sqlalchemy import (
    select,
    func,
    String,
    Text,
    Integer,
    ForeignKey,
    JSON,
    DateTime,
    CheckConstraint,
    Numeric,
    text,
    UniqueConstraint,
    Index
)

from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    mapped_column,
    Session
)


# ============================================================
# ПУТИ И НАСТРОЙКИ
# ============================================================

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.database import create_database_engine

PROCESSED_DIR = ROOT_DIR / "data" / "processed"

BOOKS_FILE = PROCESSED_DIR / "unique_books.jsonl"
RECORDS_FILE = PROCESSED_DIR / "cleaned_records.jsonl"


# Названия источников для базы данных.
SOURCE_NAMES = {
    "google_books": "Google Books",
    "internet_archive": "Internet Archive",
    "gutenberg": "Project Gutenberg"
}


# ============================================================
# ОПИСАНИЕ ТАБЛИЦ
# ============================================================

class Base(DeclarativeBase):
    pass


class Source(Base):
    """Источники, из которых были получены книги."""

    __tablename__ = "sources"

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True
    )

    code: Mapped[str] = mapped_column(
        String(50),
        unique=True,
        nullable=False
    )

    name: Mapped[str] = mapped_column(
        String(150),
        nullable=False
    )


class Book(Base):
    """Основная таблица уникальных книг."""

    __tablename__ = "books"

    image_url: Mapped[str | None] = mapped_column(Text)
    catalog_issue: Mapped[str | None] = mapped_column(String(32))

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True
    )

    dedup_key: Mapped[str] = mapped_column(
        String(700),
        unique=True,
        nullable=False
    )

    title: Mapped[str] = mapped_column(
        Text,
        nullable=False
    )

    normalized_title: Mapped[str] = mapped_column(
        Text,
        nullable=False
    )

    publisher: Mapped[str | None] = mapped_column(
        Text,
        nullable=True
    )

    published_date: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True
    )

    published_year: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True
    )

    description: Mapped[str | None] = mapped_column(
        Text,
        nullable=True
    )

    page_count: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True
    )

    language: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True
    )

    isbns: Mapped[list] = mapped_column(
        JSON,
        nullable=False,
        default=list
    )

    categories: Mapped[list] = mapped_column(
        JSON,
        nullable=False,
        default=list
    )

    url: Mapped[str | None] = mapped_column(
        Text,
        nullable=True
    )

    __table_args__ = (
        Index(
            "ix_books_normalized_title",
            "normalized_title"
        ),
        CheckConstraint("catalog_issue IN ('unknown_title', 'not_a_book')"),
    )


class Author(Base):
    """Справочник авторов."""

    __tablename__ = "authors"

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True
    )

    name: Mapped[str] = mapped_column(
        String(500),
        nullable=False
    )

    normalized_name: Mapped[str] = mapped_column(
        String(700),
        unique=True,
        nullable=False
    )


class BookAuthor(Base):
    """Связь книг и авторов."""

    __tablename__ = "book_authors"
    __table_args__ = (Index("ix_book_authors_author_id", "author_id"),)

    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"),
        primary_key=True
    )

    author_id: Mapped[int] = mapped_column(
        ForeignKey("authors.id", ondelete="CASCADE"),
        primary_key=True
    )

    position: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1
    )


class SourceRecord(Base):
    """Исходные записи от отдельных источников."""

    __tablename__ = "source_records"

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True
    )

    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"),
        nullable=False
    )

    source_id: Mapped[int] = mapped_column(
        ForeignKey("sources.id", ondelete="CASCADE"),
        nullable=False
    )

    external_id: Mapped[str] = mapped_column(
        String(300),
        nullable=False
    )

    source_url: Mapped[str | None] = mapped_column(
        Text,
        nullable=True
    )

    raw_data: Mapped[dict] = mapped_column(
        JSON,
        nullable=False
    )

    price: Mapped[Decimal | None] = mapped_column(Numeric)
    price_currency: Mapped[str | None] = mapped_column(String(3))
    collected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("price >= 0"),
        CheckConstraint("price_currency ~ '^[A-Z]{3}$'"),
        UniqueConstraint(
            "source_id",
            "external_id",
            name="uq_source_external_id"
        ),
        Index(
            "ix_source_records_book_id",
            "book_id"
        ),
    )


# ============================================================
# ЧТЕНИЕ JSONL
# ============================================================

def read_jsonl(file_path):

    if not file_path.exists():
        raise FileNotFoundError(
            f"Не найден файл: {file_path}"
        )

    records = []

    with file_path.open("r", encoding="utf-8") as file:
        for line_number, line in enumerate(file, start=1):

            if not line.strip():
                continue

            try:
                record = json.loads(line)

                if isinstance(record, dict):
                    records.append(record)

            except json.JSONDecodeError as error:
                raise ValueError(
                    f"Ошибка JSON в {file_path}, "
                    f"строка {line_number}: {error}"
                )

    return records


# ============================================================
# НОРМАЛИЗАЦИЯ ИМЕНИ АВТОРА
# ============================================================

def normalize_author_name(name):

    text = str(name).casefold().strip()
    text = re.sub(r"\s+", " ", text)

    return text


# ============================================================
# СОЗДАНИЕ И ЗАПОЛНЕНИЕ ТАБЛИЦ
# ============================================================

def get_or_create_source(session, code):

    source = session.scalar(
        select(Source).where(
            Source.code == code
        )
    )

    if source is None:
        source = Source(
            code=code,
            name=SOURCE_NAMES.get(code, code)
        )

        session.add(source)
        session.flush()

    return source


def get_or_create_author(session, name):

    normalized_name = normalize_author_name(name)

    if not normalized_name:
        return None

    author = session.scalar(
        select(Author).where(
            Author.normalized_name == normalized_name
        )
    )

    if author is None:
        author = Author(
            name=name,
            normalized_name=normalized_name
        )

        session.add(author)
        session.flush()

    return author


def insert_book(session, data):
    fields = (
        "dedup_key", "title", "normalized_title", "publisher", "published_date",
        "published_year", "description", "page_count", "language", "isbns", "categories", "url",
        "image_url", "catalog_issue",
    )
    book = Book(**{field: data[field] for field in fields})
    session.add(book)
    session.flush()

    author_ids = set()
    for position, name in enumerate(data["authors"], start=1):
        author = get_or_create_author(session, name)
        if author is not None and author.id not in author_ids:
            session.add(BookAuthor(book_id=book.id, author_id=author.id, position=position))
            author_ids.add(author.id)
    return book


def offer_fields(raw_data):
    price = raw_data.get("price")
    currency = raw_data.get("price_currency")
    try:
        price = Decimal(str(price)) if price is not None else None
    except InvalidOperation:
        price = None
    if (price is None or not price.is_finite() or price < 0
            or not re.fullmatch(r"[A-Z]{3}", currency or "")):
        price, currency = None, None
    collected_at = raw_data.get("collected_at")
    return {
        "price": price,
        "price_currency": currency,
        "collected_at": datetime.fromisoformat(collected_at) if collected_at else None,
    }


def load_new_records(session, books, records):
    """Добавляет новые записи и сохраняет связи уже импортированных записей."""
    books_by_key = {book["dedup_key"]: book for book in books}
    by_group = defaultdict(list)
    identities = set()
    for record in records:
        identity = record["source"], record["external_id"]
        if identity in identities:
            raise ValueError(f"Повторный ID источника: {identity}")
        identities.add(identity)
        by_group[record["book_key"]].append(record)
    if len(books_by_key) != len(books) or books_by_key.keys() != by_group.keys():
        raise ValueError("Ключи книг и исходных записей не согласованы. Запустите clean_data.py.")
    if any(len(by_group[key]) != book["source_record_count"] for key, book in books_by_key.items()):
        raise ValueError("Размеры групп не согласованы. Запустите clean_data.py.")

    # Сериализует одновременный запуск этого загрузчика.
    session.execute(text("SELECT pg_advisory_xact_lock(735834012)"))
    existing = {
        (code, external_id): book_id
        for code, external_id, book_id in session.execute(
            select(Source.code, SourceRecord.external_id, SourceRecord.book_id)
            .join(SourceRecord, SourceRecord.source_id == Source.id)
        )
    }

    legacy_groups = defaultdict(set)
    existing_by_group = defaultdict(set)
    legacy_counts = Counter(existing.values())
    covered_counts = Counter()
    for key, group in by_group.items():
        for record in group:
            book_id = existing.get((record["source"], record["external_id"]))
            if book_id is not None:
                legacy_groups[book_id].add(key)
                existing_by_group[key].add(book_id)
                covered_counts[book_id] += 1

    if any(len(keys) > 1 for keys in legacy_groups.values()) or any(
        len(ids) > 1 for ids in existing_by_group.values()
    ):
        raise ValueError("Группы расходятся с рабочей базой. Нужна библиографическая сверка.")

    for key, book_ids in existing_by_group.items():
        book_id = next(iter(book_ids))
        if covered_counts[book_id] != legacy_counts[book_id] and len(by_group[key]) > covered_counts[book_id]:
            raise ValueError(f"В файлах представлена только часть существующего издания {book_id}.")

    source_ids = {}
    stats = Counter()
    for key, group in by_group.items():
        new = [record for record in group
               if (record["source"], record["external_id"]) not in existing]
        stats["existing_records"] += len(group) - len(new)
        if not new:
            continue

        book_id = next(iter(existing_by_group[key]), None)
        if book_id is None:
            book_id = insert_book(session, books_by_key[key]).id
            stats["new_books"] += 1
        for record in new:
            code = record["source"]
            if code not in source_ids:
                source_ids[code] = get_or_create_source(session, code).id
            raw_data = record["raw_data"]
            session.add(SourceRecord(
                book_id=book_id,
                source_id=source_ids[code],
                external_id=record["external_id"],
                source_url=record["url"],
                raw_data=raw_data,
                **offer_fields(raw_data),
            ))
            stats["new_records"] += 1
    return stats


# ============================================================
# ПРОВЕРКА РЕЗУЛЬТАТА
# ============================================================

def print_database_statistics(session):

    books_count = session.scalar(
        select(func.count()).select_from(Book)
    )

    authors_count = session.scalar(
        select(func.count()).select_from(Author)
    )

    sources_count = session.scalar(
        select(func.count()).select_from(Source)
    )

    source_records_count = session.scalar(
        select(func.count()).select_from(SourceRecord)
    )

    relations_count = session.scalar(
        select(func.count()).select_from(BookAuthor)
    )

    print()
    print("=" * 60)
    print("СТАТИСТИКА БАЗЫ ДАННЫХ")
    print("=" * 60)

    print(f"Канонических записей книг: {books_count}")
    print(f"Авторов: {authors_count}")
    print(f"Источников: {sources_count}")
    print(f"Исходных записей: {source_records_count}")
    print(f"Связей книг с авторами: {relations_count}")

    print()
    print("Примеры книг:")

    examples = session.scalars(
        select(Book).limit(5)
    ).all()

    for book in examples:
        print(f"- {book.title}")


# ============================================================
# ГЛАВНАЯ ФУНКЦИЯ
# ============================================================

def main():
    parser = argparse.ArgumentParser(description="Добавление книг и исходных записей в PostgreSQL.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Проверить вставки в транзакции с откатом строк. Последовательности могут сдвинуться.")
    args = parser.parse_args()
    books = read_jsonl(BOOKS_FILE)
    records = read_jsonl(RECORDS_FILE)
    engine = create_database_engine()
    try:
        with Session(engine) as session:
            stats = load_new_records(session, books, records)
            session.flush()
            print(dict(stats))
            if args.dry_run:
                session.rollback()
                print("Транзакция отменена.")
            else:
                session.commit()
                print("Транзакция сохранена.")
            print_database_statistics(session)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
