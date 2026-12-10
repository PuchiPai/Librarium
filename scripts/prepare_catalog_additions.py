"""Подготавливает дополнения, полученные из официальных источников."""

import json

from clean_data import (
    RAW_DIR, REPORTS_DIR, SUPPLEMENT_FILE, isbn_metadata_compatible, normalize_record, read_jsonl,
)
from collect_data import append_jsonl, existing_ids, write_jsonl_line


def report(name):
    return json.loads((REPORTS_DIR / name).read_text(encoding="utf-8"))


def prepare_supplements():
    supplements = [row for row in report("additional_catalog_metadata.json") if row.get("attributes")]
    for row in report("gutenberg_bibliographic_metadata.json"):
        attributes = {}
        if row.get("covers"):
            attributes["image_url"] = row["covers"][0]
        if "Music file" in row.get("metadata", {}).get("description", []):
            attributes["catalog_issue"] = "not_a_book"
        if attributes:
            supplements.append({key: row[key] for key in ("source", "external_id", "evidence_url")}
                               | {"attributes": attributes})

    # Официальная карточка Gutenberg #468 указывает ISBN HTML-версии.
    for row in supplements:
        if (row["source"], row["external_id"]) == ("gutenberg", "468"):
            row["attributes"]["isbns"] = ["9798238004686"]
            row["isbn_evidence_url"] = "https://www.gutenberg.org/ebooks/468"
            break
    SUPPLEMENT_FILE.parent.mkdir(parents=True, exist_ok=True)
    with SUPPLEMENT_FILE.open("w", encoding="utf-8") as file:
        for row in supplements:
            file.write(json.dumps(row, ensure_ascii=False) + "\n")
    return len(supplements)


def append_supported_google_matches():
    raw_path = RAW_DIR / "google_books.jsonl"
    archive_rows, invalid = read_jsonl(RAW_DIR / "internet_archive.jsonl")
    if invalid:
        raise ValueError("Исходный JSONL Internet Archive повреждён.")
    archive = {row["external_id"]: normalize_record("internet_archive", row)
               for _, row in archive_rows}
    seen = existing_ids(raw_path)
    confirmed = []
    for match in report("targeted_google_candidates.json"):
        candidate = match.get("candidate")
        if candidate is None:
            continue
        original = archive[match["internet_archive_id"]]
        normalized = normalize_record("google_books", candidate)
        if (match["isbn"] in original["isbns"] and match["isbn"] in normalized["isbns"]
                and isbn_metadata_compatible(original, normalized)):
            confirmed.append(match)

    new = {match["candidate"]["external_id"]: match["candidate"]
           for match in confirmed if match["candidate"]["external_id"] not in seen}
    if new:
        with append_jsonl(raw_path, seen, len(seen) + len(new)) as file:
            for identity, row in new.items():
                write_jsonl_line(file, row)
                seen.add(identity)
    return len(confirmed), len(new)


if __name__ == "__main__":
    print("Карточек с дополнительными метаданными:", prepare_supplements())
    confirmed, added = append_supported_google_matches()
    print(f"Совместимых пар ISBN: {confirmed}, добавлено карточек Google Books: {added}")
