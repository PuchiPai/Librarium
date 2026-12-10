
import argparse
import json
import re
import html
import unicodedata
from pathlib import Path
from collections import defaultdict


# ============================================================
# ПУТИ К ФАЙЛАМ
# ============================================================

ROOT_DIR = Path(__file__).resolve().parents[1]

RAW_DIR = ROOT_DIR / "data" / "raw"
PROCESSED_DIR = ROOT_DIR / "data" / "processed"
REPORTS_DIR = ROOT_DIR / "data" / "reports"
SUPPLEMENT_FILE = ROOT_DIR / "data" / "supplemental" / "catalog_metadata.jsonl"

PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
REPORTS_DIR.mkdir(parents=True, exist_ok=True)


SOURCES = {
    "google_books": {
        "file": "google_books.jsonl",
        "name": "Google Books"
    },
    "internet_archive": {
        "file": "internet_archive.jsonl",
        "name": "Internet Archive"
    },
    "gutenberg": {
        "file": "gutenberg.jsonl",
        "name": "Project Gutenberg"
    }
}


# ============================================================
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# ============================================================

def normalize_key(value):
    """Приведение названий полей к единому виду."""
    return re.sub(r"[^a-z0-9]", "", str(value).lower())


def get_value(data, *names):
    """
    Получение значения по одному из возможных названий поля.
    Учитывает различия в регистре, пробелах и символах.
    """
    if not isinstance(data, dict):
        return None

    normalized_data = {
        normalize_key(key): value
        for key, value in data.items()
    }

    for name in names:
        key = normalize_key(name)

        if key in normalized_data:
            value = normalized_data[key]

            if value not in (None, "", [], {}):
                return value

    return None


def clean_text(value):
    """Очистка текста от HTML и лишних пробелов."""
    if value is None:
        return ""

    if isinstance(value, dict):
        value = (
            value.get("name")
            or value.get("value")
            or value.get("text")
            or ""
        )

    if isinstance(value, list):
        value = ", ".join(
            clean_text(item)
            for item in value
            if clean_text(item)
        )

    text = html.unescape(str(value))
    text = re.sub(r"<[^>]+>", " ", text)
    text = text.replace("\u00a0", " ")
    text = re.sub(r"\s+", " ", text)

    return text.strip()


def to_list(value):
    """Преобразование значения в список."""
    if value is None or value == "":
        return []

    if isinstance(value, list):
        result = []

        for item in value:
            text = clean_text(item)

            if text:
                result.append(text)

        return result

    if isinstance(value, dict):
        text = clean_text(value)
        return [text] if text else []

    text = clean_text(value)

    if not text:
        return []

    # Некоторые каталоги сохраняют несколько значений
    # в одной строке через точку с запятой.
    if ";" in text:
        return [
            part.strip()
            for part in text.split(";")
            if part.strip()
        ]

    return [text]


def normalize_match_text(value):
    """
    Нормализация текста для поиска совпадений.
    Убираются регистр, диакритика и знаки пунктуации.
    """
    text = clean_text(value).casefold()
    text = unicodedata.normalize("NFKD", text)

    text = "".join(
        char for char in text
        if not unicodedata.combining(char)
    )

    text = "".join(char if char.isalnum() else " " for char in text)
    text = re.sub(r"\s+", " ", text)

    return text.strip()

def normalize_author_tokens(value):
    """
    Приводит имя автора к набору значимых слов.

    Убирает даты жизни и обозначения ролей,
    например Translator или Illustrator.
    """

    text = clean_text(value).casefold()

    # Убираем обозначения ролей:
    # [Translator], [Illustrator] и т. п.
    if re.search(r"\[(?:translator|illustrator|editor|contributor|compiler)[^\]]*\]", text):
        return set()
    text = re.sub(r"\[[^\]]*\]", " ", text)

    # Убираем даты жизни автора.
    text = re.sub(
        r"\b\d{1,4}\??\s*[-–]\s*\d{1,4}\??\b",
        " ",
        text
    )

    # Убираем отдельные числа, включая годы.
    text = re.sub(r"\b\d+\??\b", " ", text)

    tokens = set(normalize_match_text(text).split())

    # Убираем слишком общие обозначения автора.
    placeholders = {
        "various",
        "anonymous",
        "unknown",
        "author",
        "authors",
        "none",
        "na",
        "no"
    }

    tokens -= placeholders

    return tokens


def isbn13_check_digit(body):
    return str(-sum(int(digit) * (1 if index % 2 == 0 else 3)
                    for index, digit in enumerate(body)) % 10)


def normalize_isbn(value):
    """Проверяет контрольную цифру и переводит ISBN-10 в ISBN-13."""
    isbn = re.sub(r"[\s-]+", "", clean_text(value)).upper()
    if re.fullmatch(r"[0-9]{9}[0-9X]", isbn):
        digits = [int(digit) for digit in isbn[:9]]
        digits.append(10 if isbn[-1] == "X" else int(isbn[-1]))
        if sum(digit * (10 - index) for index, digit in enumerate(digits)) % 11 == 0:
            body = "978" + isbn[:9]
            return body + isbn13_check_digit(body)
    if re.fullmatch(r"97[89][0-9]{10}", isbn) and isbn[-1] == isbn13_check_digit(isbn[:-1]):
        return isbn
    return ""

def extract_year(value):
    """Извлечение года из строки с датой."""
    text = clean_text(value)

    match = re.search(r"\b(?:1[4-9]|20)\d{2}\b", text)

    if match:
        return int(match.group(0))

    return None


def to_integer(value):
    """Безопасное преобразование значения в целое число."""
    if value is None:
        return None

    try:
        number = int(float(str(value).strip()))

        if number >= 0:
            return number

    except (ValueError, TypeError, OverflowError):
        pass

    return None


def extract_authors(data, volume_info):
    """Получение списка авторов из разных форматов."""
    value = (
        get_value(volume_info, "authors", "author", "creator")
        or get_value(data, "authors", "author", "creator", "creators")
    )

    authors = to_list(value)

    # Удаляем повторяющиеся имена авторов.
    result = []
    seen = set()

    for author in authors:
        key = normalize_match_text(author)

        if key and key not in seen:
            seen.add(key)
            result.append(author)

    return result


def extract_isbns(data, volume_info):
    """Получение ISBN из разных форматов источников."""
    result = set()

    identifiers = (
        get_value(volume_info, "industryIdentifiers")
        or get_value(data, "industryIdentifiers")
    )

    if isinstance(identifiers, list):
        for item in identifiers:
            if isinstance(item, dict):
                value = get_value(item, "identifier")

                isbn = normalize_isbn(value)

                if isbn:
                    result.add(isbn)

    # Дополнительные поля ISBN.
    for source in (volume_info, data):
        for field in (
            "isbn",
            "isbn10",
            "isbn13",
            "isbn_10",
            "isbn_13"
        ):
            value = get_value(source, field)

            for item in to_list(value):
                isbn = normalize_isbn(item)

                if isbn:
                    result.add(isbn)

    return sorted(result)


# ============================================================
# ПРЕОБРАЗОВАНИЕ ОДНОЙ ЗАПИСИ
# ============================================================

def normalize_record(source_code, raw_record, supplement=None):
    """Приведение записи любого источника к общей структуре."""

    volume_info = get_value(raw_record, "volumeInfo") or {}

    if not isinstance(volume_info, dict):
        volume_info = {}

    title = clean_text(
        get_value(volume_info, "title")
        or get_value(raw_record, "title", "name")
    )

    authors = extract_authors(raw_record, volume_info)

    publisher = clean_text(
        get_value(volume_info, "publisher")
        or get_value(raw_record, "publisher", "publishing company")
    )

    published_date = clean_text(
        get_value(volume_info, "publishedDate")
        or get_value(
            raw_record,
            "published_date",
            "date",
            "publication date",
            "published",
            "year"
        )
    )

    if source_code == "gutenberg":
        # Issued — дата выпуска электронной версии, хранится в raw_data.
        published_date = ""

    description = clean_text(
        get_value(volume_info, "description")
        or get_value(
            raw_record,
            "description",
            "abstract",
            "summary"
        )
    )

    language = clean_text(
        get_value(volume_info, "language")
        or get_value(raw_record, "language", "lang")
    )

    page_count = to_integer(
        get_value(volume_info, "pageCount")
        or get_value(
            raw_record,
            "number_of_pages",
            "page_count",
            "pages"
        )
    )

    categories = to_list(
        get_value(volume_info, "categories")
        or get_value(
            raw_record,
            "subject",
            "subjects",
            "category",
            "categories",
            "bookshelf"
        )
    )

    isbns = extract_isbns(raw_record, volume_info)

    external_id = clean_text(
        get_value(
            raw_record,
            "external_id",
            "id",
            "identifier",
            "ebook-no",
            "ebook_no",
            "gutenberg_id",
            "ebooknumber"
        )
    )

    url = clean_text(
        get_value(
            raw_record,
            "source_url",
            "url",
            "web_url",
            "link",
            "uri"
        )
        or get_value(
            volume_info,
            "infoLink",
            "previewLink"
        )
    )

    # Если у Gutenberg есть номер книги,
    # формируем ссылку на страницу книги.
    if source_code == "gutenberg":
        if external_id.isdigit() and not url:
            url = f"https://www.gutenberg.org/ebooks/{external_id}"

    record = {
        "source": source_code,
        "external_id": external_id,
        "title": title,
        "normalized_title": normalize_match_text(title),
        "authors": authors,
        "publisher": publisher,
        "published_date": published_date,
        "published_year": extract_year(published_date),
        "description": description,
        "page_count": page_count,
        "language": language,
        "isbns": isbns,
        "categories": categories,
        "url": url,
        "image_url": clean_text(raw_record.get("image_url")),
        "catalog_issue": "unknown_title" if normalize_match_text(title) in ("unknown", "untitled") else None,
        "raw_data": raw_record
    }


    if supplement:
        fields = supplement["attributes"]
        if fields.get("catalog_issue") == "not_a_book":
            record["catalog_issue"] = "not_a_book"
        for field in ("description", "image_url", "authors", "language", "publisher", "categories"):
            if not record[field] and fields.get(field):
                record[field] = fields[field]
        if not record["isbns"] and fields.get("isbns"):
            record["isbns"] = sorted({isbn for isbn in map(normalize_isbn, fields["isbns"]) if isbn})
        if source_code != "gutenberg" and not record["published_year"] and fields.get("published_date"):
            record["published_date"] = fields["published_date"]
            record["published_year"] = extract_year(fields["published_date"])
    return record


def read_supplements():
    if not SUPPLEMENT_FILE.exists():
        return {}
    rows, invalid = read_jsonl(SUPPLEMENT_FILE)
    result = {(row["source"], str(row["external_id"])): row for _, row in rows}
    if invalid or len(result) != len(rows):
        raise ValueError(f"Некорректные данные в {SUPPLEMENT_FILE}")
    return result


# ============================================================
# ЧТЕНИЕ JSONL
# ============================================================

def read_jsonl(file_path):
    """Чтение JSONL с подсчётом ошибочных строк."""
    records = []
    invalid_lines = 0

    with file_path.open("r", encoding="utf-8") as file:
        for line_number, line in enumerate(file, start=1):
            line = line.strip()

            if not line:
                continue

            try:
                record = json.loads(line)

                if isinstance(record, dict):
                    records.append((line_number, record))
                else:
                    invalid_lines += 1

            except json.JSONDecodeError:
                invalid_lines += 1

    return records, invalid_lines


def completeness_score(record):
    """Оценка заполненности записи."""
    fields = (
        "title",
        "authors",
        "publisher",
        "published_date",
        "description",
        "page_count",
        "language",
        "isbns",
        "categories",
        "url"
    )

    return sum(
        1 for field in fields
        if record.get(field)
    )


# ============================================================
# ЗАГРУЗКА И ОЧИСТКА ВСЕХ ИСТОЧНИКОВ
# ============================================================

def load_and_clean_sources(database_rows=None):
    all_records = []
    supplements = read_supplements()
    report = {
        "sources": {},
        "total_raw": 0,
        "total_invalid_json_lines": 0,
        "total_without_title": 0,
        "total_without_id": 0,
        "total_duplicate_source_ids": 0
    }

    for source_code, source_info in SOURCES.items():

        file_path = RAW_DIR / source_info["file"]

        print()
        print("=" * 60)
        print(f"Обработка источника: {source_info['name']}")
        print("=" * 60)

        if database_rows is None:
            raw_records, invalid_lines = read_jsonl(file_path)
        else:
            raw_records, invalid_lines = list(enumerate(database_rows[source_code], 1)), 0

        source_records = {}
        without_title = 0
        without_id = 0
        duplicate_ids = 0

        for _, raw_record in raw_records:

            normalized = normalize_record(
                source_code,
                raw_record,
                supplements.get((source_code, str(raw_record.get("external_id"))))
            )

            if not normalized["title"]:
                without_title += 1
                continue

            external_id = normalized["external_id"]
            if not external_id:
                without_id += 1
                continue

            if external_id in source_records:
                duplicate_ids += 1

                old_record = source_records[external_id]

                if completeness_score(normalized) > completeness_score(old_record):
                    source_records[external_id] = normalized
            else:
                source_records[external_id] = normalized

        cleaned = list(source_records.values())
        all_records.extend(cleaned)

        report["sources"][source_code] = {
            "source_name": source_info["name"],
            "raw_records": len(raw_records),
            "invalid_json_lines": invalid_lines,
            "without_title": without_title,
            "without_id": without_id,
            "duplicate_source_ids": duplicate_ids,
            "cleaned_records": len(cleaned)
        }

        report["total_raw"] += len(raw_records)
        report["total_invalid_json_lines"] += invalid_lines
        report["total_without_title"] += without_title
        report["total_without_id"] += without_id
        report["total_duplicate_source_ids"] += duplicate_ids

        print(f"Исходных записей: {len(raw_records)}")
        print(f"Ошибочных строк JSON: {invalid_lines}")
        print(f"Записей без названия: {without_title}")
        print(f"Повторных ID внутри источника: {duplicate_ids}")
        print(f"После очистки: {len(cleaned)}")

    return all_records, report


# ============================================================
# ПОИСК ДУБЛИКАТОВ
# ============================================================

LANGUAGE_ALIASES = {
    "eng": "en", "english": "en", "fre": "fr", "fra": "fr", "french": "fr",
    "spa": "es", "spanish": "es", "ger": "de", "deu": "de", "german": "de",
    "dut": "nl", "nld": "nl", "ita": "it", "por": "pt", "rus": "ru",
    "chi": "zh", "zho": "zh", "lat": "la",
}


def language_codes(value):
    languages = re.split(r"[,;]", value.casefold())
    codes = [language.strip().split("-")[0] for language in languages if language.strip()]
    return {LANGUAGE_ALIASES.get(code, code) for code in codes}


def isbn_metadata_compatible(first, second):
    """Проверяет метаданные двух записей с общим ISBN."""
    # У одной карточки могут быть ISBN нескольких переплётов или форматов.
    # Без выбора ISBN конкретного экземпляра связь с записью из другого каталога неоднозначна.
    if len(first["isbns"]) != 1 or len(second["isbns"]) != 1:
        return False

    years = first["published_year"], second["published_year"]
    if all(years) and years[0] != years[1]:
        return False

    languages_a, languages_b = language_codes(first["language"]), language_codes(second["language"])
    if languages_a and languages_b and languages_a.isdisjoint(languages_b):
        return False

    titles = sorted((first["normalized_title"], second["normalized_title"]), key=len)
    if not titles[0] or titles[0] in ("unknown", "untitled"):
        return False

    author_sets = []
    for record in (first, second):
        names = (normalize_author_tokens(author) for author in record["authors"])
        author_sets.append({frozenset(name) for name in names if name})
    if all(author_sets) and author_sets[0].isdisjoint(author_sets[1]):
        return False

    if titles[0] == titles[1]:
        return True
    # Каталоги могут хранить подзаголовок в разных полях.
    return (len(titles[0].split()) >= 2 and titles[1].startswith(titles[0] + " ")
            and all(years) and bool(author_sets[0] & author_sets[1]))


def find_duplicates(records):
    """Объединяет только компоненты с одним общим ISBN без конфликтов."""
    isbn_index = defaultdict(list)
    for index, record in enumerate(records):
        for isbn in record["isbns"]:
            isbn_index[isbn].append(index)

    candidates = defaultdict(set)
    for indices in isbn_index.values():
        for position, left in enumerate(indices):
            for right in indices[position + 1:]:
                if isbn_metadata_compatible(records[left], records[right]):
                    candidates[left].add(right)
                    candidates[right].add(left)

    groups = []
    visited = set()
    for index in range(len(records)):
        if index in visited:
            continue
        component = {index}
        pending = [index]
        while pending:
            neighbors = candidates[pending.pop()] - component
            component.update(neighbors)
            pending.extend(neighbors)
        visited.update(component)
        shared = set.intersection(*(set(records[item]["isbns"]) for item in component))
        if shared and all(len(candidates[item] & component) == len(component) - 1 for item in component):
            groups.append([records[item] for item in sorted(component)])
        else:
            groups.extend([records[item]] for item in sorted(component))

    return groups, len(records) - len(groups), 0


# ============================================================
# ФОРМИРОВАНИЕ УНИКАЛЬНЫХ КНИГ
# ============================================================

def merge_group(group):
    """Объединение нескольких исходных записей в одну книгу."""

    # Выбираем наиболее полную запись.
    best_record = max(
        group,
        key=completeness_score
    )

    title = best_record["title"]

    # Собираем всех авторов без повторений.
    authors = []
    seen_authors = set()

    for record in [best_record, *(record for record in group if record is not best_record)]:
        for author in record["authors"]:
            key = frozenset(normalize_author_tokens(author))

            if key and key not in seen_authors:
                seen_authors.add(key)
                authors.append(author)

    # Объединяем ISBN.
    isbns = sorted({
        isbn
        for record in group
        for isbn in record["isbns"]
    })

    # Объединяем категории.
    categories = []
    seen_categories = set()

    for record in group:
        for category in record["categories"]:
            key = normalize_match_text(category)

            if key and key not in seen_categories:
                seen_categories.add(key)
                categories.append(category)

    # Для описания выбираем самое подробное.
    description = max(
        (record["description"] for record in group),
        key=len,
        default=""
    )

    # Дополнительные поля берём из наиболее полной записи,
    # если они есть хотя бы в одной исходной записи.
    def first_non_empty(field):
        for record in sorted(
            group,
            key=completeness_score,
            reverse=True
        ):
            value = record.get(field)

            if value not in (None, "", [], {}):
                return value

        return None

    # Ключ связан с реальной записью из группы и уникален даже у одноимённых изданий.
    source, external_id = min((record["source"], record["external_id"]) for record in group)
    dedup_key = f"source:{source}:{external_id}"

    return {
        "dedup_key": dedup_key,
        "title": title,
        "normalized_title": normalize_match_text(title),
        "authors": authors,
        "publisher": first_non_empty("publisher"),
        "published_date": first_non_empty("published_date"),
        "published_year": first_non_empty("published_year"),
        "description": description,
        "page_count": first_non_empty("page_count"),
        "language": first_non_empty("language"),
        "isbns": isbns,
        "categories": categories,
        "url": first_non_empty("url"),
        "image_url": first_non_empty("image_url"),
        "catalog_issue": first_non_empty("catalog_issue"),
        "sources": sorted({
            record["source"]
            for record in group
        }),
        "source_record_count": len(group)
    }


# ============================================================
# СОХРАНЕНИЕ JSONL
# ============================================================

def write_jsonl(file_path, records):
    with file_path.open("w", encoding="utf-8") as file:
        for record in records:
            file.write(
                json.dumps(
                    record,
                    ensure_ascii=False
                ) + "\n"
            )


# ============================================================
# ГЛАВНАЯ ФУНКЦИЯ
# ============================================================

def read_database_rows():
    from load_database import create_database_engine

    rows = defaultdict(list)
    engine = create_database_engine()
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            result = connection.exec_driver_sql("""
                SELECT sources.code, source_records.raw_data
                FROM source_records JOIN sources ON sources.id = source_records.source_id
                ORDER BY sources.code, source_records.id
            """)
            for code, raw_data in result:
                rows[code].append(raw_data)
    finally:
        engine.dispose()
    return rows


def main():

    print("=" * 60)
    print("ОЧИСТКА И ДЕДУПЛИКАЦИЯ ДАННЫХ")
    print("=" * 60)

    parser = argparse.ArgumentParser(description="Очистка и дедупликация книжных метаданных.")
    parser.add_argument("--from-database", action="store_true",
                        help="Прочитать raw_data из PostgreSQL и сохранить результат отдельно.")
    parser.add_argument("--report-only", action="store_true", help="Не записывать обработанные JSONL.")
    args = parser.parse_args()
    database_rows = read_database_rows() if args.from_database else None
    cleaned_records, report = load_and_clean_sources(database_rows)
    suffix = "_from_database" if args.from_database else ""
    report["input"] = "source_records.raw_data" if args.from_database else "data/raw"

    print()
    print("=" * 60)
    print("ПОИСК ДУБЛИКАТОВ")
    print("=" * 60)

    # 2. Ищем совпадения.
    groups, merged_by_isbn, merged_by_title_author = (
        find_duplicates(cleaned_records)
    )

    # 3. Формируем уникальные книги.
    unique_books = [
        merge_group(group)
        for group in groups
    ]

    # 4. Добавляем ключ книги в каждую исходную запись.
    key_by_source_record = {}

    for group, book in zip(groups, unique_books, strict=True):

        for record in group:
            key_by_source_record[
                (record["source"], record["external_id"])
            ] = book["dedup_key"]

    for record in cleaned_records:
        record["book_key"] = key_by_source_record[
            (record["source"], record["external_id"])
        ]

    # 5. Сохраняем очищенные исходные записи.
    cleaned_file = PROCESSED_DIR / f"cleaned_records{suffix}.jsonl"

    if not args.report_only:
        write_jsonl(cleaned_file, cleaned_records)

    # 6. Сохраняем уникальные книги.
    unique_file = PROCESSED_DIR / f"unique_books{suffix}.jsonl"

    if not args.report_only:
        write_jsonl(unique_file, unique_books)

    # 7. Формируем итоговый отчёт.
    report["total_cleaned_records"] = len(cleaned_records)
    report["unique_books"] = len(unique_books)
    report["duplicates_removed"] = (
        len(cleaned_records) - len(unique_books)
    )
    report["merged_by_isbn"] = merged_by_isbn
    report["merged_by_title_author"] = merged_by_title_author

    report["source_record_counts"] = {
        source: sum(
            1
            for record in cleaned_records
            if record["source"] == source
        )
        for source in SOURCES
    }

    if not args.report_only:
        report["processed_files"] = {
            "cleaned_records": cleaned_file.relative_to(ROOT_DIR).as_posix(),
            "unique_books": unique_file.relative_to(ROOT_DIR).as_posix()
        }

    report_file = REPORTS_DIR / f"cleaning_report{suffix}.json"

    with report_file.open("w", encoding="utf-8") as file:
        json.dump(
            report,
            file,
            ensure_ascii=False,
            indent=4
        )

    # 8. Выводим результат.
    print()
    print("=" * 60)
    print("РЕЗУЛЬТАТ ОЧИСТКИ")
    print("=" * 60)

    print(f"Исходных очищенных записей: {len(cleaned_records)}")
    print(f"Уникальных книг: {len(unique_books)}")
    print(
        "Дополнительных записей в объединённых группах: "
        f"{len(cleaned_records) - len(unique_books)}"
    )
    print(f"Совпадений по ISBN: {merged_by_isbn}")
    print(
        "Совпадений по названию и автору: "
        f"{merged_by_title_author}"
    )

    print()
    print("Созданные файлы:")
    if not args.report_only:
        print(cleaned_file)
        print(unique_file)
    print(report_file)

    print()
    print("ОЧИСТКА И ДЕДУПЛИКАЦИЯ ЗАВЕРШЕНЫ")


if __name__ == "__main__":
    main()
