"""Массовая выгрузка книжных метаданных из трёх источников.

Дополняет JSONL до заданного числа уникальных идентификаторов на источник.
Исходные тестовые файлы не изменяются.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import csv
import gzip
import json
import os
import shutil
import time
from tempfile import NamedTemporaryFile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
RAW_DIR = ROOT / "data" / "raw"
REPORT_DIR = ROOT / "data" / "reports"
RAW_DIR.mkdir(parents=True, exist_ok=True)
REPORT_DIR.mkdir(parents=True, exist_ok=True)
load_dotenv(ROOT / ".env")

USER_AGENT = "BooksDatabaseStudentProject/1.0 (educational metadata research)"
TIMEOUT = 45
GOOGLE_URL = "https://www.googleapis.com/books/v1/volumes"
IA_URL = "https://archive.org/advancedsearch.php"
GUTENBERG_URL = "https://www.gutenberg.org/cache/epub/feeds/pg_catalog.csv.gz"

# Несколько тематических запросов нужны, потому что Google Books ограничивает
# одну страницу 40 результатами, а разные темы дают более широкую выборку.
GOOGLE_QUERIES = [
    "subject:fiction",
    "subject:history",
    "subject:science",
    "subject:computers",
    "subject:education",
    "subject:poetry",
    "subject:biography",
    "subject:philosophy",
    "subject:psychology",
    "subject:business",
    "subject:juvenile fiction",
    "subject:travel",
    "subject:art",
    "subject:literary criticism",
    "subject:religion",
    "subject:technology",
    "subject:medicine",
    "subject:mathematics",
]


def make_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/csv, */*",
    })
    return session


def get_response(
        session: requests.Session,
        url: str,
        *,
        params: Any = None,
        stream: bool = False,
        attempts: int = 5,
) -> requests.Response:
    """GET с несколькими повторами при временных ошибках сервера/лимита."""
    retry_statuses = {429, 500, 502, 503, 504}
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            response = session.get(url, params=params, timeout=TIMEOUT, stream=stream)
            if response.status_code in retry_statuses:
                if attempt < attempts - 1:
                    wait_seconds = min(2 ** attempt, 20)
                    print(f"    Временный HTTP {response.status_code}; повтор через {wait_seconds} сек.")
                    time.sleep(wait_seconds)
                    continue
            response.raise_for_status()
            return response
        except requests.HTTPError as exc:
            raise RuntimeError(f"HTTP {exc.response.status_code} от {url}") from None
        except requests.RequestException as exc:
            last_error = RuntimeError(f"{type(exc).__name__} при обращении к {url}")
            if attempt >= attempts - 1:
                raise last_error from None
            wait_seconds = min(2 ** attempt, 20)
            print(f"    {last_error}; повтор через {wait_seconds} сек.")
            time.sleep(wait_seconds)
    if last_error:
        raise last_error
    raise RuntimeError("Не удалось выполнить HTTP-запрос.")


def write_jsonl_line(file, item: dict[str, Any]) -> None:
    item.setdefault("collected_at", datetime.now(timezone.utc).isoformat())
    file.write(json.dumps(item, ensure_ascii=False) + "\n")


def existing_ids(path: Path) -> set[str]:
    if not path.exists():
        return set()
    seen = set()
    with path.open(encoding="utf-8") as file:
        for line in file:
            if not line.strip():
                continue
            value = json.loads(line).get("external_id")
            identifier = str(value).strip() if value is not None else ""
            if not identifier or identifier in seen:
                raise ValueError(f"Некорректный или повторяющийся ID в {path.name}")
            seen.add(identifier)
    return seen


@contextmanager
def append_jsonl(path: Path, seen: set[str], target: int):
    """Заменяет файл только после достижения цели, сохраняя исходные строки."""
    with NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
        temporary_path = Path(temporary.name)
    try:
        needs_newline = False
        if path.exists():
            shutil.copyfile(path, temporary_path)
            if temporary_path.stat().st_size:
                with temporary_path.open("rb") as copy:
                    copy.seek(-1, os.SEEK_END)
                    needs_newline = copy.read(1) != b"\n"
        with temporary_path.open("a", encoding="utf-8") as output:
            if needs_newline:
                output.write("\n")
            yield output
        if len(seen) >= target:
            temporary_path.replace(path)
    finally:
        temporary_path.unlink(missing_ok=True)


def as_list(value: Any) -> list[Any]:
    if value is None or value == "":
        return []
    return value if isinstance(value, list) else [value]


def split_semicolon(value: Any) -> list[str]:
    if not value:
        return []
    return [part.strip() for part in str(value).split(";") if part.strip()]


def google_to_record(item: dict[str, Any]) -> dict[str, Any] | None:
    info = item.get("volumeInfo") or {}
    external_id = item.get("id")
    title = (info.get("title") or "").strip()
    if not external_id or not title:
        return None

    identifiers = info.get("industryIdentifiers") or []
    isbn10 = next((x.get("identifier") for x in identifiers if x.get("type") == "ISBN_10"), None)
    isbn13 = next((x.get("identifier") for x in identifiers if x.get("type") == "ISBN_13"), None)
    sale_info = item.get("saleInfo") or {}
    retail_price = sale_info.get("retailPrice") or {}
    image_links = info.get("imageLinks") or {}

    return {
        "source": "Google Books",
        "external_id": external_id,
        "title": title,
        "authors": info.get("authors") or [],
        "publisher": info.get("publisher"),
        "published_date": info.get("publishedDate"),
        "description": info.get("description"),
        "isbn10": isbn10,
        "isbn13": isbn13,
        "language": info.get("language"),
        "subjects": info.get("categories") or [],
        "page_count": info.get("pageCount"),
        "image_url": image_links.get("thumbnail") or image_links.get("smallThumbnail"),
        "source_url": info.get("infoLink") or f"https://books.google.com/books?id={external_id}",
        "price": retail_price.get("amount") if retail_price else None,
        "price_currency": retail_price.get("currencyCode") if retail_price else None,
    }

def collect_google_books(session: requests.Session, target: int) -> dict[str, Any]:
    print("\n[1/3] Сбор Google Books API...")

    api_key = os.getenv("GOOGLE_BOOKS_API_KEY", "").strip()

    if not api_key or api_key == "PASTE_YOUR_GOOGLE_BOOKS_API_KEY_HERE":
        raise RuntimeError(
            "Не найден настоящий GOOGLE_BOOKS_API_KEY в файле .env."
        )

    output_path = RAW_DIR / "google_books.jsonl"
    seen = existing_ids(output_path)
    query_stats: list[dict[str, Any]] = []

    # Дополнительные темы нужны, если основных запросов не хватит.
    extra_queries = [
        "subject:literature",
        "subject:novels",
        "subject:comics",
        "subject:law",
        "subject:economics",
        "subject:politics",
        "subject:health",
        "subject:language",
        "subject:linguistics",
        "subject:music",
        "subject:drama",
        "subject:architecture",
        "subject:environment",
        "subject:cooking",
        "subject:sports",
        "subject:mythology",
        "subject:folklore",
        "subject:children",
        "subject:engineering",
        "subject:computers",
    ]

    # Объединяем запросы, убирая повторения.
    if seen:
        queries = list(dict.fromkeys(extra_queries + GOOGLE_QUERIES))
    else:
        queries = list(dict.fromkeys(GOOGLE_QUERIES + extra_queries))

    with append_jsonl(output_path, seen, target) as output:

        for query_number, query in enumerate(queries, start=1):

            if len(seen) >= target:
                break

            print(
                f"  Запрос {query_number}/{len(queries)}: {query}"
            )

            start_index = 0
            query_total = 0
            added = 0
            page_number = 0

            # Google Books может возвращать по 20 записей,
            # даже если запрошено 40.
            # Поэтому переходим на следующую страницу
            # на количество фактически полученных записей.

            while start_index < 1000 and len(seen) < target:

                params = {
                    "q": query,
                    "printType": "books",
                    "maxResults": 40,
                    "startIndex": start_index,
                    "key": api_key,
                }

                response = get_response(
                    session,
                    GOOGLE_URL,
                    params=params
                )

                payload = response.json()

                items = payload.get("items") or []
                query_total = int(payload.get("totalItems") or 0)

                if not items:
                    break

                page_number += 1
                page_added = 0

                for raw_item in items:

                    record = google_to_record(raw_item)

                    if not record:
                        continue

                    external_id = record["external_id"]

                    # Не добавляем повторяющиеся книги.
                    if external_id in seen:
                        continue

                    seen.add(external_id)
                    write_jsonl_line(output, record)

                    page_added += 1
                    added += 1

                    if len(seen) >= target:
                        break

                print(
                    f"    Страница {page_number}: "
                    f"позиция {start_index}; "
                    f"получено {len(items)}; "
                    f"новых уникальных {page_added}; "
                    f"всего уникальных {len(seen)}"
                )

                # ВАЖНО:
                # используем фактическое количество полученных записей,
                # а не фиксированный шаг 40.
                next_start_index = start_index + len(items)

                if next_start_index <= start_index:
                    break

                # Не выходим за пределы доступной выдачи
                # и ограничения в 1000 позиций на запрос.
                if query_total > 0:
                    if next_start_index >= min(query_total, 1000):
                        break

                start_index = next_start_index

                time.sleep(0.3)

            query_stats.append({
                "query": query,
                "total_items_reported": query_total,
                "pages_loaded": page_number,
                "new_unique_records": added,
            })

            print(
                f"    По запросу получено новых книг: {added}"
            )

            time.sleep(0.3)

    result = {
        "source": "Google Books",
        "file": str(output_path.relative_to(ROOT)),
        "unique_records": len(seen),
        "target_records": target,
        "target_reached": len(seen) >= target,
        "queries": query_stats,
    }

    return result

def ia_to_record(doc: dict[str, Any]) -> dict[str, Any] | None:
    external_id = doc.get("identifier")
    title = doc.get("title")
    if isinstance(title, list):
        title = title[0] if title else None
    title = str(title).strip() if title else ""
    if not external_id or not title:
        return None

    authors = as_list(doc.get("creator"))
    subjects = as_list(doc.get("subject"))
    isbn = as_list(doc.get("isbn"))
    return {
        "source": "Internet Archive",
        "external_id": str(external_id),
        "title": title,
        "authors": authors,
        "publisher": doc.get("publisher"),
        "published_date": doc.get("date") or doc.get("year"),
        "description": doc.get("description"),
        "isbn": isbn,
        "language": as_list(doc.get("language")),
        "subjects": subjects,
        "source_url": f"https://archive.org/details/{external_id}",
        "price": None,
        "price_currency": None,
    }


def collect_internet_archive(session: requests.Session, target: int) -> dict[str, Any]:
    print("\n[2/3] Сбор Internet Archive Advanced Search API...")
    output_path = RAW_DIR / "internet_archive.jsonl"
    seen = existing_ids(output_path)
    num_found = 0
    rows_per_page = 100
    max_pages = 100  # Advanced Search API поддерживает постраничную выборку до 10 000 результатов.

    query = "mediatype:texts AND collection:internetarchivebooks"
    fields = [
        "identifier", "title", "creator", "date", "year", "description",
        "subject", "language", "isbn", "publisher",
    ]

    with append_jsonl(output_path, seen, target) as output:
        for page in range(1, max_pages + 1):
            if len(seen) >= target:
                break
            params = [("q", query)]
            params.extend(("fl[]", field) for field in fields)
            params.extend([
                ("rows", str(rows_per_page)),
                ("page", str(page)),
                ("sort[]", "identifier asc"),
                ("output", "json"),
            ])
            response = get_response(session, IA_URL, params=params)
            payload = response.json()
            response_block = payload.get("response") or {}
            docs = response_block.get("docs") or []
            num_found = int(response_block.get("numFound") or 0)
            if not docs:
                break

            added = 0
            for doc in docs:
                record = ia_to_record(doc)
                if not record:
                    continue
                external_id = record["external_id"]
                if external_id in seen:
                    continue
                seen.add(external_id)
                write_jsonl_line(output, record)
                added += 1
                if len(seen) >= target:
                    break

            print(
                f"  Страница {page}: получено {len(docs)}, новых уникальных {added}; всего уникальных {len(seen)} из {num_found:,}")
            if len(docs) < rows_per_page or page * rows_per_page >= num_found:
                break
            time.sleep(0.6)

    return {
        "source": "Internet Archive",
        "file": str(output_path.relative_to(ROOT)),
        "unique_records": len(seen),
        "total_items_reported": num_found,
        "target_records": target,
        "target_reached": len(seen) >= target,
        "query": query,
    }


def ensure_gutenberg_catalog(session: requests.Session) -> Path:
    archive_path = RAW_DIR / "pg_catalog.csv.gz"
    if archive_path.exists() and archive_path.stat().st_size > 100_000:
        print(f"  Используем уже загруженный каталог: {archive_path.relative_to(ROOT)}")
        return archive_path

    print("  Загружаем архив каталога Project Gutenberg...")
    response = get_response(session, GUTENBERG_URL, stream=True)
    temporary_path = archive_path.with_suffix(".download")
    try:
        with response, temporary_path.open("wb") as output:
            for chunk in response.iter_content(chunk_size=1024 * 256):
                if chunk:
                    output.write(chunk)
        temporary_path.replace(archive_path)
    finally:
        temporary_path.unlink(missing_ok=True)
    print(f"  Архив загружен: {archive_path.stat().st_size:,} байт")
    return archive_path


def collect_gutenberg(session: requests.Session, target: int) -> dict[str, Any]:
    print("\n[3/3] Сбор Project Gutenberg CSV catalog...")
    archive_path = ensure_gutenberg_catalog(session)
    output_path = RAW_DIR / "gutenberg.jsonl"
    seen = existing_ids(output_path)

    with gzip.open(archive_path, mode="rt", encoding="utf-8-sig", newline="") as compressed:
        reader = csv.DictReader(compressed)
        required = {"Text#", "Type", "Title", "Authors", "Language", "Subjects"}
        actual = set(reader.fieldnames or [])
        missing = sorted(required - actual)
        if missing:
            raise ValueError(f"В CSV отсутствуют столбцы {missing}; найдено: {reader.fieldnames}")

        with append_jsonl(output_path, seen, target) as output:
            for row in reader:
                if len(seen) >= target:
                    break
                if row.get("Type") != "Text":
                    continue
                external_id = (row.get("Text#") or "").strip()
                title = (row.get("Title") or "").strip()
                if not external_id or not title or external_id in seen:
                    continue

                seen.add(external_id)
                record = {
                    "source": "Project Gutenberg",
                    "external_id": external_id,
                    "title": title,
                    "authors": split_semicolon(row.get("Authors")),
                    "authors_raw": (row.get("Authors") or "").strip(),
                    # Issued — дата выпуска электронной книги в Gutenberg,
                    # а не обязательно дата первой печатной публикации.
                    "issued": (row.get("Issued") or "").strip() or None,
                    "language": split_semicolon(row.get("Language")),
                    "subjects": split_semicolon(row.get("Subjects")),
                    "locc": split_semicolon(row.get("LoCC")),
                    "bookshelves": split_semicolon(row.get("Bookshelves")),
                    "source_url": f"https://www.gutenberg.org/ebooks/{external_id}",
                    "price": None,
                    "price_currency": None,
                }
                write_jsonl_line(output, record)
                if len(seen) % 100 == 0:
                    print(f"  Обработано уникальных записей: {len(seen)}")
                if len(seen) >= target:
                    break

    return {
        "source": "Project Gutenberg",
        "file": str(output_path.relative_to(ROOT)),
        "unique_records": len(seen),
        "target_records": target,
        "target_reached": len(seen) >= target,
        "catalog_archive": str(archive_path.relative_to(ROOT)),
        "catalog_note": "Поле Issued отражает дату выпуска электронной книги в Project Gutenberg, а не обязательно дату первой печатной публикации.",
    }


def run_one_source(name: str, function: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    try:
        result = function()
        result["status"] = "OK" if result.get("target_reached") else "WARNING"
        return result
    except Exception as exc:
        print(f"  ОШИБКА при сборе {name}: {exc}")
        return {"source": name, "status": "ERROR", "error": str(exc)}


def main() -> int:
    parser = argparse.ArgumentParser(description="Собрать книжные метаданные из трёх источников.")
    parser.add_argument("--target", type=int, default=1100,
                        help="Итоговое количество ID на источник (по умолчанию 1100).")
    collectors = {
        "google_books": ("Google Books", collect_google_books),
        "internet_archive": ("Internet Archive", collect_internet_archive),
        "gutenberg": ("Project Gutenberg", collect_gutenberg),
    }
    parser.add_argument("--source", choices=collectors, action="append")
    args = parser.parse_args()
    if args.target < 1:
        parser.error("--target должен быть не меньше 1")

    session = make_session()
    print("=" * 64)
    print(f"СБОР ДАННЫХ: цель — {args.target:,} уникальных записей на источник")
    print("Файлы будут сохранены в data/raw/ в формате JSONL.")
    print("=" * 64)

    results = []
    with session:
        for code in dict.fromkeys(args.source or collectors):
            name, collector = collectors[code]
            count = len(existing_ids(RAW_DIR / f"{code}.jsonl"))
            if count >= args.target:
                result = {"source": name, "status": "OK", "target_reached": True,
                          "unique_records": count, "target_records": args.target}
            else:
                result = run_one_source(name, lambda: collector(session, args.target))
            result["saved_records"] = len(existing_ids(RAW_DIR / f"{code}.jsonl"))
            result["added_records"] = result["saved_records"] - count
            results.append(result)

    report = {
        "collected_at_utc": datetime.now(timezone.utc).isoformat(),
        "target_per_source": args.target,
        "format": "JSON Lines (one JSON object per line, UTF-8)",
        "results": results,
    }
    report_path = REPORT_DIR / "collection_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n" + "=" * 64)
    print("ИТОГ СБОРА ДАННЫХ")
    for result in results:
        if result.get("status") == "ERROR":
            print(f"- {result['source']}: ОШИБКА — {result.get('error')}")
        else:
            status = "OK" if result.get("target_reached") else "НЕ ХВАТИЛО ЗАПИСЕЙ"
            print(f"- {result['source']}: {result.get('unique_records', 0):,}/{args.target:,} — {status}")
            if result.get("file"):
                print(f"  Файл: {result['file']}")
    print(f"\nОтчёт: {report_path.relative_to(ROOT)}")
    print("=" * 64)

    return 0 if all(r.get("target_reached") for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
