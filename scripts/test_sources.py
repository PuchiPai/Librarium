"""Проверка доступности трёх каталогов книг.

Скрипт НЕ собирает 1000 записей. Он делает маленькую контрольную выборку,
проверяет HTTP-ответы и ключевые поля, сохраняет примеры в data/raw/.
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
RAW_DIR = ROOT / "data" / "raw"
REPORT_DIR = ROOT / "data" / "reports"
RAW_DIR.mkdir(parents=True, exist_ok=True)
REPORT_DIR.mkdir(parents=True, exist_ok=True)
load_dotenv(ROOT / ".env")

USER_AGENT = "BooksDatabaseStudentProject/1.0 (educational metadata research)"
TIMEOUT = 30


def save_json(filename: str, data: Any) -> None:
    path = RAW_DIR / filename
    with path.open("w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
    print(f"  Сохранён пример: {path.relative_to(ROOT)}")


def make_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json, text/csv, */*"})
    return session


def check_google_books(session: requests.Session) -> dict[str, Any]:
    print("\n[1/3] Проверяем Google Books API...")
    api_key = os.getenv("GOOGLE_BOOKS_API_KEY", "").strip()
    if not api_key or api_key == "PASTE_YOUR_GOOGLE_BOOKS_API_KEY_HERE":
        message = "Не указан GOOGLE_BOOKS_API_KEY в .env. Остальные источники можно проверять без него."
        print(f"  ПРОПУЩЕНО: {message}")
        return {"source": "Google Books", "status": "SKIPPED", "message": message}

    url = "https://www.googleapis.com/books/v1/volumes"
    params = {
        "q": "subject:fiction",
        "printType": "books",
        "maxResults": 5,
        "startIndex": 0,
        "key": api_key,
    }
    response = session.get(url, params=params, timeout=TIMEOUT)
    response.raise_for_status()
    payload = response.json()
    items = payload.get("items", [])

    sample = []
    for item in items:
        info = item.get("volumeInfo", {})
        identifiers = info.get("industryIdentifiers", []) or []
        isbn13 = next((x.get("identifier") for x in identifiers if x.get("type") == "ISBN_13"), None)
        sample.append({
            "external_id": item.get("id"),
            "title": info.get("title"),
            "authors": info.get("authors", []),
            "publisher": info.get("publisher"),
            "published_date": info.get("publishedDate"),
            "description": info.get("description"),
            "isbn13": isbn13,
            "image_url": (info.get("imageLinks") or {}).get("thumbnail"),
            "source_url": info.get("infoLink") or item.get("selfLink"),
            "price": (item.get("saleInfo") or {}).get("retailPrice"),
        })

    save_json("test_google_books.json", payload)
    title_count = sum(1 for item in sample if item.get("title"))
    result = {
        "source": "Google Books",
        "status": "OK" if items and title_count else "WARNING",
        "http_status": response.status_code,
        "total_items_reported": payload.get("totalItems", 0),
        "returned_items": len(items),
        "items_with_title": title_count,
        "sample": sample,
    }
    print(f"  HTTP {response.status_code}; всего найдено по запросу: {result['total_items_reported']}; получено: {len(items)}")
    print(f"  Записей с названием: {title_count}")
    return result


def check_internet_archive(session: requests.Session) -> dict[str, Any]:
    print("\n[2/3] Проверяем Internet Archive Advanced Search API...")
    url = "https://archive.org/advancedsearch.php"
    params = [
        ("q", "mediatype:texts AND collection:internetarchivebooks"),
        ("fl[]", "identifier"),
        ("fl[]", "title"),
        ("fl[]", "creator"),
        ("fl[]", "date"),
        ("fl[]", "description"),
        ("fl[]", "subject"),
        ("fl[]", "language"),
        ("fl[]", "isbn"),
        ("rows", "10"),
        ("page", "1"),
        ("output", "json"),
    ]
    response = session.get(url, params=params, timeout=TIMEOUT)
    response.raise_for_status()
    payload = response.json()
    response_block = payload.get("response", {})
    docs = response_block.get("docs", [])
    save_json("test_internet_archive.json", payload)

    sample = []
    for doc in docs:
        identifier = doc.get("identifier")
        sample.append({
            "external_id": identifier,
            "title": doc.get("title"),
            "authors": doc.get("creator"),
            "published_date": doc.get("date"),
            "description": doc.get("description"),
            "subjects": doc.get("subject"),
            "language": doc.get("language"),
            "isbn": doc.get("isbn"),
            "source_url": f"https://archive.org/details/{identifier}" if identifier else None,
            "price": None,
        })

    titles = sum(1 for item in sample if item.get("title"))
    num_found = response_block.get("numFound", 0)
    result = {
        "source": "Internet Archive",
        "status": "OK" if docs and titles else "WARNING",
        "http_status": response.status_code,
        "total_items_reported": num_found,
        "returned_items": len(docs),
        "items_with_title": titles,
        "sample": sample,
        "query": "mediatype:texts AND collection:internetarchivebooks",
    }
    print(f"  HTTP {response.status_code}; найдено по фильтру: {num_found}; получено: {len(docs)}")
    print(f"  Записей с названием: {titles}")
    return result


def check_gutenberg(session: requests.Session) -> dict[str, Any]:
    print("\n[3/3] Проверяем каталог Project Gutenberg (CSV.GZ)...")
    url = "https://www.gutenberg.org/cache/epub/feeds/pg_catalog.csv.gz"
    response = session.get(url, timeout=TIMEOUT)
    response.raise_for_status()
    print(f"  Загружен архив каталога ({len(response.content):,} байт)")

    sample = []
    text_rows_seen = 0
    with gzip.GzipFile(fileobj=io.BytesIO(response.content), mode="rb") as gz:
        text_stream = io.TextIOWrapper(gz, encoding="utf-8-sig", newline="")
        reader = csv.DictReader(text_stream)
        required_columns = {"Text#", "Type", "Title", "Authors", "Language", "Subjects"}
        actual_columns = set(reader.fieldnames or [])
        missing_columns = sorted(required_columns - actual_columns)
        if missing_columns:
            raise ValueError(f"В CSV отсутствуют ожидаемые столбцы: {missing_columns}. Получены: {reader.fieldnames}")

        for row in reader:
            if row.get("Type") != "Text":
                continue
            if not (row.get("Title") or "").strip():
                continue
            text_rows_seen += 1
            if len(sample) < 10:
                book_id = (row.get("Text#") or "").strip()
                sample.append({
                    "external_id": book_id,
                    "title": (row.get("Title") or "").strip(),
                    "authors": (row.get("Authors") or "").strip(),
                    "issued": (row.get("Issued") or "").strip(),
                    "language": (row.get("Language") or "").strip(),
                    "subjects": (row.get("Subjects") or "").strip(),
                    "source_url": f"https://www.gutenberg.org/ebooks/{book_id}" if book_id else None,
                    "price": None,
                })
            if text_rows_seen >= 10:
                # Для первичной проверки достаточно убедиться, что строки читаются.
                break

    save_json("test_gutenberg.json", sample)
    result = {
        "source": "Project Gutenberg",
        "status": "OK" if len(sample) == 10 else "WARNING",
        "http_status": response.status_code,
        "compressed_bytes": len(response.content),
        "sample_rows": len(sample),
        "columns": ["Text#", "Type", "Issued", "Title", "Language", "Authors", "Subjects", "LoCC", "Bookshelves"],
        "sample": sample,
    }
    print(f"  HTTP {response.status_code}; прочитано записей типа Text с названием: {text_rows_seen}")
    print(f"  Поля примера: {', '.join(result['columns'])}")
    return result


def main() -> int:
    session = make_session()
    results: list[dict[str, Any]] = []
    checks = [check_google_books, check_internet_archive, check_gutenberg]

    for check in checks:
        try:
            results.append(check(session))
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else "неизвестен"
            print(f"  ОШИБКА HTTP {status}")
            results.append({"source": check.__name__, "status": "ERROR", "http_status": status})
        except requests.RequestException as exc:
            print(f"  ОШИБКА СОЕДИНЕНИЯ: {type(exc).__name__}")
            results.append({"source": check.__name__, "status": "ERROR", "message": type(exc).__name__})
        except (ValueError, KeyError, json.JSONDecodeError) as exc:
            print(f"  ОШИБКА ДАННЫХ: {exc}")
            results.append({"source": check.__name__, "status": "ERROR", "message": str(exc)})

    report = {
        "checked_at_utc": datetime.now(timezone.utc).isoformat(),
        "note": "Это контрольная проверка, не финальная выгрузка 1000+ записей.",
        "results": results,
    }
    report_path = REPORT_DIR / "source_check.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n" + "=" * 60)
    print("ИТОГ ПРОВЕРКИ ИСТОЧНИКОВ")
    for result in results:
        print(f"- {result['source']}: {result['status']}")
    print(f"\nПодробный отчёт: {report_path.relative_to(ROOT)}")
    print("Примеры ответов находятся в data/raw/.")
    print("=" * 60)

    errors = sum(1 for result in results if result["status"] == "ERROR")
    skipped = sum(1 for result in results if result["status"] == "SKIPPED")
    return 1 if errors or skipped else 0


if __name__ == "__main__":
    raise SystemExit(main())
