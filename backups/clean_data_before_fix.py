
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

    text = re.sub(r"[^0-9a-zа-яё]+", " ", text)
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
    text = re.sub(r"\[[^\]]*\]", " ", text)

    # Убираем даты жизни автора.
    text = re.sub(
        r"\b\d{1,4}\??\s*[-–]\s*\d{1,4}\??\b",
        " ",
        text
    )

    # Убираем отдельные числа, включая годы.
    text = re.sub(r"\b\d+\??\b", " ", text)

    # Приводим пунктуацию к пробелам.
    text = re.sub(
        r"[^0-9a-zа-яё]+",
        " ",
        text
    )

    tokens = set(text.split())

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


def authors_compatible(record_a, record_b):
    """
    Проверяет, относятся ли авторы двух записей
    к одному и тому же человеку.

    Учитывает различия:
    Charles Dickens
    Dickens, Charles, 1812-1870

    Также допускает расширенную запись имени,
    если все слова более короткого имени
    содержатся в расширенном.
    """

    authors_a = record_a.get("authors") or []
    authors_b = record_b.get("authors") or []

    tokens_a = [
        normalize_author_tokens(author)
        for author in authors_a
    ]

    tokens_b = [
        normalize_author_tokens(author)
        for author in authors_b
    ]

    for author_a in tokens_a:
        if not author_a:
            continue

        for author_b in tokens_b:
            if not author_b:
                continue

            if author_a == author_b:
                return True

            if author_a.issubset(author_b):
                return True

            if author_b.issubset(author_a):
                return True

    return False

def normalize_isbn(value):
    """Приведение ISBN к формату из цифр и возможной X."""
    if value is None:
        return ""

    isbn = re.sub(
        r"[^0-9xX]",
        "",
        str(value)
    ).upper()

    if len(isbn) in (10, 13):
        return isbn

    return ""


def extract_year(value):
    """Извлечение года из строки с датой."""
    text = clean_text(value)

    match = re.search(r"(?:18|19|20)\d{2}", text)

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

    except (ValueError, TypeError):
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

def normalize_record(source_code, raw_record, line_number):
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
            "date",
            "issued",
            "publication date",
            "published",
            "year"
        )
    )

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

    if not external_id:
        external_id = f"row-{line_number}"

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

    return {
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
        "raw_data": raw_record
    }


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

def load_and_clean_sources():
    all_records = []
    report = {
        "sources": {},
        "total_raw": 0,
        "total_invalid_json_lines": 0,
        "total_without_title": 0,
        "total_duplicate_source_ids": 0
    }

    for source_code, source_info in SOURCES.items():

        file_path = RAW_DIR / source_info["file"]

        if not file_path.exists():
            raise FileNotFoundError(
                f"Не найден исходный файл: {file_path}"
            )

        print()
        print("=" * 60)
        print(f"Обработка источника: {source_info['name']}")
        print("=" * 60)

        raw_records, invalid_lines = read_jsonl(file_path)

        source_records = {}
        without_title = 0
        duplicate_ids = 0

        for line_number, raw_record in raw_records:

            normalized = normalize_record(
                source_code,
                raw_record,
                line_number
            )

            if not normalized["title"]:
                without_title += 1
                continue

            external_id = normalized["external_id"]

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
            "duplicate_source_ids": duplicate_ids,
            "cleaned_records": len(cleaned)
        }

        report["total_raw"] += len(raw_records)
        report["total_invalid_json_lines"] += invalid_lines
        report["total_without_title"] += without_title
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

class UnionFind:
    """Объединение записей в группы."""

    def __init__(self, records):

        self.parent = list(range(len(records)))

        self.component_isbns = [
            set(record["isbns"])
            for record in records
        ]

        self.component_sources = [
            {record["source"]}
            for record in records
        ]

    def find(self, item):

        if self.parent[item] != item:
            self.parent[item] = self.find(
                self.parent[item]
            )

        return self.parent[item]

    def union(self, first, second, allow_same_source=False):

        root_a = self.find(first)
        root_b = self.find(second)

        if root_a == root_b:
            return False

        isbns_a = self.component_isbns[root_a]
        isbns_b = self.component_isbns[root_b]

        sources_a = self.component_sources[root_a]
        sources_b = self.component_sources[root_b]

        # Не объединяем записи с разными ISBN,
        # если оба набора ISBN известны.
        if (
            isbns_a
            and isbns_b
            and isbns_a.isdisjoint(isbns_b)
        ):
            return False

        # По совпадению названия и автора
        # не объединяем две группы, если в них
        # уже есть записи одного источника.
        if (
            not allow_same_source
            and not sources_a.isdisjoint(sources_b)
        ):
            return False

        self.parent[root_b] = root_a

        self.component_isbns[root_a] = (
            isbns_a | isbns_b
        )

        self.component_sources[root_a] = (
            sources_a | sources_b
        )

        return True


def find_duplicates(records):
    """
    Поиск совпадений:

    1. По одинаковому ISBN.
    2. По названию и совместимому автору
       между разными источниками.

    Не объединяем разные ISBN и неоднозначные
    группы с несколькими записями одного источника.
    """

    union_find = UnionFind(records)

    # --------------------------------------------------------
    # ШАГ 1. Поиск по ISBN
    # --------------------------------------------------------

    isbn_index = defaultdict(list)

    for index, record in enumerate(records):

        for isbn in record["isbns"]:
            isbn_index[isbn].append(index)

    merged_by_isbn = 0

    for indices in isbn_index.values():

        if len(indices) < 2:
            continue

        first = indices[0]

        for other in indices[1:]:

            if union_find.union(
                first,
                other,
                allow_same_source=True
            ):
                merged_by_isbn += 1

    # --------------------------------------------------------
    # ШАГ 2. Группировка по нормализованному названию
    # --------------------------------------------------------

    title_index = defaultdict(list)

    for index, record in enumerate(records):

        title_key = record["normalized_title"]

        if title_key:
            title_index[title_key].append(index)

    merged_by_title_author = 0

    for title_key, indices in title_index.items():

        if len(indices) < 2:
            continue

        # Считаем, сколько записей с таким названием
        # поступило от каждого источника.
        source_counts = defaultdict(int)

        for index in indices:
            source_code = records[index]["source"]
            source_counts[source_code] += 1

        # Если один источник содержит несколько записей
        # с одинаковым названием, сопоставление неоднозначно.
        # Такие группы оставляем для отдельной проверки.
        if any(
            count > 1
            for count in source_counts.values()
        ):
            continue

        # Сопоставляем записи попарно.
        for position, first in enumerate(indices):

            for other in indices[position + 1:]:

                record_a = records[first]
                record_b = records[other]

                # Не пытаемся объединять внутри одного источника.
                if record_a["source"] == record_b["source"]:
                    continue

                # Проверяем совместимость авторов.
                if not authors_compatible(
                    record_a,
                    record_b
                ):
                    continue

                if union_find.union(first, other):
                    merged_by_title_author += 1

    # --------------------------------------------------------
    # ШАГ 3. Формирование окончательных групп
    # --------------------------------------------------------

    groups = defaultdict(list)

    for index, record in enumerate(records):

        root = union_find.find(index)

        groups[root].append(record)

    return (
        list(groups.values()),
        merged_by_isbn,
        merged_by_title_author
    )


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

    for record in group:
        for author in record["authors"]:
            key = normalize_match_text(author)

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

    # Формируем ключ книги.
    # Он используется для связи исходных записей
    # с единой записью в базе данных.
    if isbns:
        dedup_key = "isbn:" + isbns[0]

    elif authors:
        dedup_key = (
            "title_author:"
            + normalize_match_text(title)
            + "|"
            + normalize_match_text(authors[0])
        )

    else:
        first = group[0]

        dedup_key = (
            "source:"
            + first["source"]
            + ":"
            + first["external_id"]
        )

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

def main():

    print("=" * 60)
    print("ОЧИСТКА И ДЕДУПЛИКАЦИЯ ДАННЫХ")
    print("=" * 60)

    # 1. Читаем и очищаем источники.
    cleaned_records, report = load_and_clean_sources()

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

    for group in groups:
        book = merge_group(group)

        for record in group:
            key_by_source_record[
                (record["source"], record["external_id"])
            ] = book["dedup_key"]

    for record in cleaned_records:
        record["book_key"] = key_by_source_record[
            (record["source"], record["external_id"])
        ]

    # 5. Сохраняем очищенные исходные записи.
    cleaned_file = PROCESSED_DIR / "cleaned_records.jsonl"

    write_jsonl(cleaned_file, cleaned_records)

    # 6. Сохраняем уникальные книги.
    unique_file = PROCESSED_DIR / "unique_books.jsonl"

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

    report["processed_files"] = {
        "cleaned_records": str(cleaned_file),
        "unique_books": str(unique_file)
    }

    report_file = REPORTS_DIR / "cleaning_report.json"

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
        "Удалено повторных записей: "
        f"{len(cleaned_records) - len(unique_books)}"
    )
    print(f"Совпадений по ISBN: {merged_by_isbn}")
    print(
        "Совпадений по названию и автору: "
        f"{merged_by_title_author}"
    )

    print()
    print("Созданные файлы:")
    print(cleaned_file)
    print(unique_file)
    print(report_file)

    print()
    print("ОЧИСТКА И ДЕДУПЛИКАЦИЯ ЗАВЕРШЕНЫ")


if __name__ == "__main__":
    main()
