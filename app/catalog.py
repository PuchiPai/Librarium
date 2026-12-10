"""Запросы к витрине каталога. Здесь нет операций записи."""

import re
from math import ceil

from sqlalchemy import text
from sqlalchemy.engine import Connection

from scripts.clean_data import LANGUAGE_ALIASES, normalize_isbn

from .schemas import BookFilters


BOOK_COLUMNS = """
    b.id, b.title, NULLIF(btrim(b.description), '') AS description, b.isbns, b.categories,
    NULLIF(btrim(b.publisher), '') AS publisher, NULLIF(btrim(b.published_date), '') AS published_date,
    b.published_year,
    CASE WHEN lower(btrim(b.language)) NOT IN ('', 'n/a', 'unknown') THEN b.language END AS language,
    b.page_count, NULLIF(btrim(b.image_url), '') AS image_url, NULLIF(btrim(b.url), '') AS url,
    p.min_price, p.price_currency, COALESCE(p.prices_by_currency, '{}'::jsonb) AS prices_by_currency
"""

PRICE_SUMMARY = """
    WITH currency_minima AS (
        SELECT book_id, price_currency, min(price) AS price
        FROM public.source_records
        WHERE price IS NOT NULL AND price_currency IS NOT NULL
        GROUP BY book_id, price_currency
    ), prices AS (
        SELECT book_id,
               CASE WHEN CAST(:currency AS text) IS NULL AND count(*) = 1 THEN min(price)
                    ELSE min(price) FILTER (WHERE price_currency = :currency) END AS min_price,
               CASE WHEN CAST(:currency AS text) IS NULL AND count(*) = 1 THEN min(price_currency)
                    ELSE min(price_currency) FILTER (WHERE price_currency = :currency) END AS price_currency,
               jsonb_object_agg(price_currency, price::text) AS prices_by_currency
        FROM currency_minima
        GROUP BY book_id
    )
"""

SORT_ORDER = {
    "title": "lower(b.title) {direction}",
    "year": "b.published_year {direction} NULLS LAST",
    "price": "p.price_currency ASC NULLS LAST, p.min_price {direction} NULLS LAST",
}
CATALOG_LANGUAGE_ALIASES = LANGUAGE_ALIASES | {
    "jpn": "ja", "kor": "ko", "pol": "pl", "swe": "sv", "dan": "da", "fin": "fi",
    "nor": "no", "hun": "hu", "cze": "cs", "ces": "cs", "gre": "el", "ell": "el",
}


def build_filters(filters: BookFilters) -> tuple[str, dict]:
    clauses = []
    params = {}
    if filters.q:
        clauses.append("""
            (b.title ILIKE :term ESCAPE '!' OR b.description ILIKE :term ESCAPE '!'
             OR EXISTS (
                 SELECT 1 FROM public.book_authors ba JOIN public.authors a ON a.id = ba.author_id
                 WHERE ba.book_id = b.id AND (
                     a.name ILIKE :term ESCAPE '!'
                     OR (cardinality(CAST(:author_words AS text[])) > 1
                         AND regexp_split_to_array(lower(a.name), '[^[:alnum:]]+')
                             @> CAST(:author_words AS text[]))
                 )
             )
             OR EXISTS (SELECT 1 FROM json_array_elements_text(b.isbns) i(isbn) WHERE i.isbn = :isbn))
        """)
        query = filters.q
        isbn_input = re.sub(r"^ISBN(?:[\s-]*(?:10|13))?(?:\s*:\s*|\s+)", "", query, flags=re.I)
        params.update(
            term="%" + query.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%",
            isbn=normalize_isbn(isbn_input) or None,
            author_words=re.findall(r"[^\W_]+", query.lower()),
        )
    if filters.source:
        clauses.append("""
            EXISTS (
                SELECT 1 FROM public.source_records sr JOIN public.sources s ON s.id = sr.source_id
                WHERE sr.book_id = b.id AND s.code = :source
            )
        """)
        params["source"] = filters.source.lower()
    if filters.language:
        language = filters.language.lower().split("-", 1)[0]
        code = CATALOG_LANGUAGE_ALIASES.get(language, language)
        aliases = {alias for alias, canonical in CATALOG_LANGUAGE_ALIASES.items() if canonical == code}
        clauses.append("""
            EXISTS (
                SELECT 1 FROM regexp_split_to_table(b.language, '[,;]') AS lang(value)
                WHERE split_part(lower(btrim(lang.value)), '-', 1) = ANY(CAST(:languages AS text[]))
            )
        """)
        params["languages"] = sorted({code} | aliases)
    if filters.year is not None:
        clauses.append("b.published_year = :year")
        params["year"] = filters.year
    return (" WHERE " + " AND ".join(clauses) if clauses else ""), params


def add_authors(connection: Connection, books: list[dict]) -> None:
    if not books:
        return
    rows = connection.execute(text("""
        SELECT ba.book_id, array_agg(a.name ORDER BY ba.position, a.id) AS authors
        FROM public.book_authors ba JOIN public.authors a ON a.id = ba.author_id
        WHERE ba.book_id = ANY(CAST(:ids AS integer[]))
        GROUP BY ba.book_id
    """), {"ids": [book["id"] for book in books]})
    authors = {row.book_id: row.authors for row in rows}
    for book in books:
        book["authors"] = authors.get(book["id"], [])


def add_sources(connection: Connection, books: list[dict]) -> None:
    if not books:
        return
    rows = connection.execute(text("""
        SELECT matches.book_id, array_agg(matches.name ORDER BY matches.code) AS names FROM (
            SELECT DISTINCT sr.book_id, s.code, s.name
            FROM public.source_records sr JOIN public.sources s ON s.id = sr.source_id
            WHERE sr.book_id = ANY(CAST(:ids AS integer[]))
        ) matches GROUP BY matches.book_id
    """), {"ids": [book["id"] for book in books]})
    names = {row.book_id: row.names for row in rows}
    for book in books:
        book["source_names"] = names.get(book["id"], [])


def list_books(connection: Connection, filters: BookFilters) -> dict:
    where, params = build_filters(filters)
    total = connection.execute(text("SELECT count(*) FROM public.catalog_books b" + where), params).scalar_one()
    direction = {"asc": "ASC", "desc": "DESC"}[filters.order]
    sort = SORT_ORDER[filters.sort].format(direction=direction)
    params.update(
        currency=filters.currency.upper() if filters.currency else None,
        limit=filters.page_size,
        offset=(filters.page - 1) * filters.page_size,
    )
    rows = connection.execute(text(f"""
        {PRICE_SUMMARY}
        SELECT {BOOK_COLUMNS}
        FROM public.catalog_books b LEFT JOIN prices p ON p.book_id = b.id
        {where}
        ORDER BY {sort}, b.id
        LIMIT :limit OFFSET :offset
    """), params).mappings()
    books = [dict(row) for row in rows]
    add_authors(connection, books)
    add_sources(connection, books)
    return {
        "items": books, "total": total, "page": filters.page,
        "page_size": filters.page_size, "total_pages": ceil(total / filters.page_size),
    }


def get_book(connection: Connection, book_id: int) -> dict | None:
    row = connection.execute(text(f"""
        {PRICE_SUMMARY}
        SELECT {BOOK_COLUMNS}
        FROM public.catalog_books b LEFT JOIN prices p ON p.book_id = b.id
        WHERE b.id = :book_id
    """), {"book_id": book_id, "currency": None}).mappings().one_or_none()
    if row is None:
        return None

    book = dict(row)
    add_authors(connection, [book])
    offers = connection.execute(text("""
        SELECT s.id AS source_id, s.code AS source_code, s.name AS source_name, sr.external_id,
               sr.source_url AS url, sr.price, sr.price_currency AS currency, sr.collected_at,
               COALESCE(NULLIF(btrim(sr.raw_data->>'title'), ''), NULLIF(btrim(sr.raw_data#>>'{volumeInfo,title}'), ''))
                   AS source_title
        FROM public.source_records sr JOIN public.sources s ON sr.source_id = s.id
        WHERE sr.book_id = :book_id
        ORDER BY s.code, sr.external_id
    """), {"book_id": book_id}).mappings()
    book["offers"] = [dict(offer) for offer in offers]
    book["source_names"] = list(dict.fromkeys(offer["source_name"] for offer in book["offers"]))
    return book


def showcase(connection: Connection, shared: bool = False) -> list[dict]:
    if shared:
        selection = """EXISTS (SELECT sr.book_id FROM public.source_records sr
            WHERE sr.book_id = b.id GROUP BY sr.book_id HAVING count(DISTINCT sr.source_id) > 1)"""
        ordering = "CASE WHEN EXISTS (SELECT 1 FROM json_array_elements_text(b.isbns) n(isbn) WHERE n.isbn = '9780715207772') THEN 0 ELSE 1 END, lower(b.title), b.id"
    else:
        selection = """b.id IN (
            SELECT DISTINCT ON (lower(candidate.title)) candidate.id
            FROM public.catalog_books candidate
            WHERE NULLIF(btrim(candidate.image_url), '') IS NOT NULL
            ORDER BY lower(candidate.title),
                CASE WHEN candidate.image_url LIKE '%gutenberg.org%' THEN 0 ELSE 1 END, candidate.id
        )"""
        ordering = """CASE WHEN lower(b.title) = ANY(CAST(:featured AS text[])) THEN 0 ELSE 1 END,
            CASE WHEN b.image_url LIKE '%gutenberg.org%' THEN 0 ELSE 1 END, b.id"""
    rows = connection.execute(text(f"""
        {PRICE_SUMMARY}
        SELECT {BOOK_COLUMNS} FROM public.catalog_books b LEFT JOIN prices p ON p.book_id = b.id
        WHERE {selection} ORDER BY {ordering} LIMIT :limit
    """), {"currency": None, "limit": 4 if shared else 8,
           "featured": ["frankenstein", "pride and prejudice", "the picture of dorian gray", "little women",
                        "the great gatsby", "dracula", "bleak house", "the jungle book", "middlemarch"]}).mappings()
    books = [dict(row) for row in rows]
    add_authors(connection, books)
    add_sources(connection, books)
    return books


def filter_options(connection: Connection) -> dict:
    rows = connection.execute(text("""
        SELECT DISTINCT lower(split_part(btrim(l.value), '-', 1)) AS code
        FROM public.catalog_books b CROSS JOIN LATERAL regexp_split_to_table(b.language, '[,;]') l(value)
        WHERE btrim(l.value) ~ '^[A-Za-z]{2,3}(-[A-Za-z0-9]+)?$'
            OR lower(btrim(l.value)) IN ('english', 'french', 'spanish', 'german')
    """))
    years = connection.execute(text("""
        SELECT DISTINCT published_year FROM public.catalog_books
        WHERE published_year IS NOT NULL ORDER BY published_year DESC
    """)).scalars().all()
    currencies = connection.execute(text("""
        SELECT DISTINCT sr.price_currency FROM public.source_records sr
        JOIN public.catalog_books b ON b.id = sr.book_id
        WHERE sr.price IS NOT NULL AND sr.price_currency IS NOT NULL ORDER BY sr.price_currency
    """)).scalars().all()
    languages = sorted({CATALOG_LANGUAGE_ALIASES.get(row.code, row.code) for row in rows})
    return {"sources": list_sources(connection), "languages": languages, "years": years, "currencies": currencies}


def source_completeness(connection: Connection) -> list[dict]:
    rows = connection.execute(text("""
        WITH editions AS (
            SELECT sr.source_id, sr.book_id, bool_or(sr.price IS NOT NULL AND sr.price_currency IS NOT NULL) AS priced
            FROM public.source_records sr GROUP BY sr.source_id, sr.book_id
        )
        SELECT s.code, count(*) FILTER (WHERE NULLIF(btrim(b.description), '') IS NOT NULL) AS description,
               count(*) FILTER (WHERE NULLIF(btrim(b.image_url), '') IS NOT NULL) AS image_url,
               count(*) FILTER (WHERE json_array_length(b.isbns) > 0) AS isbns,
               count(b.published_year) AS published_year,
               count(*) FILTER (WHERE e.priced) AS price
        FROM public.sources s LEFT JOIN editions e ON e.source_id = s.id
        LEFT JOIN public.catalog_books b ON b.id = e.book_id
        WHERE b.id IS NOT NULL GROUP BY s.code
    """)).mappings()
    return [dict(row) for row in rows]


def list_sources(connection: Connection) -> list[dict]:
    rows = connection.execute(text("""
        SELECT s.id, s.code, s.name, count(sr.id) AS records, count(DISTINCT b.id) AS catalog_editions
        FROM public.sources s
        LEFT JOIN public.source_records sr ON sr.source_id = s.id
        LEFT JOIN public.catalog_books b ON b.id = sr.book_id
        GROUP BY s.id, s.code, s.name
        ORDER BY s.code
    """)).mappings()
    return [dict(row) for row in rows]


def get_stats(connection: Connection) -> dict:
    counts = connection.execute(text("""
        SELECT (SELECT count(*) FROM public.source_records) AS source_records,
               (SELECT count(*) FROM public.books) AS editions,
               (SELECT count(*) FROM public.catalog_books) AS catalog_editions,
               (SELECT count(*) FROM public.authors) AS authors,
               (SELECT count(*) FROM public.book_authors) AS author_links,
               (SELECT count(*) FROM public.sources) AS source_count,
               (
                   SELECT count(*) FROM (
                       SELECT sr.book_id FROM public.source_records sr
                       JOIN public.catalog_books b ON b.id = sr.book_id
                       GROUP BY sr.book_id HAVING count(DISTINCT sr.source_id) > 1
                   ) shared
               ) AS multi_source_editions
    """)).mappings().one()
    completeness = connection.execute(text("""
        SELECT count(*) FILTER (WHERE btrim(b.description) <> '') AS description,
               count(*) FILTER (WHERE json_array_length(b.isbns) > 0) AS isbns,
               count(*) FILTER (WHERE btrim(b.image_url) <> '') AS image_url,
               count(*) FILTER (
                   WHERE EXISTS (SELECT 1 FROM public.book_authors ba WHERE ba.book_id = b.id)
               ) AS authors,
               count(*) FILTER (WHERE json_array_length(b.categories) > 0) AS categories,
               count(*) FILTER (WHERE btrim(b.publisher) <> '') AS publisher,
               count(*) FILTER (WHERE btrim(b.published_date) <> '') AS published_date,
               count(b.published_year) AS published_year,
               count(b.page_count) AS page_count,
               count(*) FILTER (WHERE lower(btrim(b.language)) NOT IN ('', 'n/a', 'unknown')) AS language,
               count(*) FILTER (
                   WHERE EXISTS (
                       SELECT 1 FROM public.source_records sr WHERE sr.book_id = b.id
                           AND sr.price IS NOT NULL AND sr.price_currency IS NOT NULL
                   )
               ) AS price
        FROM public.catalog_books b
    """)).mappings().one()
    return dict(counts) | {"sources": list_sources(connection), "completeness": dict(completeness)}
