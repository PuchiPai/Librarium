"""Автономные проверки дедупликации. Тестовые записи не сохраняются."""

import unittest

from clean_data import find_duplicates, merge_group, normalize_isbn, normalize_record


def record(source, external_id, title, author, isbn=None, date=None, language=None):
    return normalize_record(source, {
        "external_id": external_id,
        "title": title,
        "authors": [author],
        "isbn": isbn,
        "published_date": date,
        "language": language,
        "issued": "2004-01-01",
    })


class DeduplicationTests(unittest.TestCase):
    def test_isbn_checksum_and_conversion(self):
        self.assertEqual(normalize_isbn("0-306-40615-2"), "9780306406157")
        self.assertEqual(normalize_isbn("0-8044-2957-X"), "9780804429573")
        for invalid in ("9780306406158", "0306406153", "1234567890128", "foo 0306406152"):
            self.assertEqual(normalize_isbn(invalid), "")

    def test_equal_isbns_are_combined(self):
        first = record("google_books", "a", "Physics", "A Name", "0306406152")
        second = record("google_books", "b", "Physics", "A Name", "9780306406157")
        groups, exact, fallback = find_duplicates([first, second])
        self.assertEqual((len(groups), exact, fallback), (1, 1, 0))

    def test_isbn_bridge_does_not_merge_conflicting_groups(self):
        first = record("google_books", "a", "Physics", "A Name", "0306406152")
        second = record("internet_archive", "b", "Physics", "A Name",
                        ["0306406152", "080442957X"])
        third = record("google_books", "c", "Physics", "A Name", "080442957X")
        groups, exact, fallback = find_duplicates([first, second, third])
        self.assertEqual((len(groups), exact, fallback), (3, 0, 0))

    def test_known_conflicting_years_leave_distinct_books(self):
        first = record("google_books", "a", "Book", "Ada Name", date="1972")
        second = record("internet_archive", "b", "Book", "Name, Ada", date="1973-01-01")
        groups, exact, fallback = find_duplicates([first, second])
        self.assertEqual((len(groups), exact, fallback), (2, 0, 0))

    def test_title_and_author_without_isbn_do_not_identify_edition(self):
        first = record("google_books", "a", "Bleak House", "Charles Dickens", date="2004")
        second = record("gutenberg", "b", "Bleak House", "Dickens, Charles, 1812-1870")
        self.assertIsNone(second["published_year"])
        groups, exact, fallback = find_duplicates([first, second])
        self.assertEqual((len(groups), exact, fallback), (2, 0, 0))
        self.assertEqual(merge_group(groups[0])["authors"], ["Charles Dickens"])

    def test_edition_with_cross_catalog_isbn_and_subtitle(self):
        first = record("google_books", "a", "Mathematical physics", "Ada Name",
                       "9780306406157", "1972", "en")
        second = record("internet_archive", "b", "Mathematical Physics: A Guide", "Name, Ada",
                        "0306406152", "1972", "eng")
        groups, exact, fallback = find_duplicates([first, second])
        self.assertEqual((len(groups), exact, fallback), (1, 1, 0))

    def test_same_isbn_with_conflicting_year_language_or_author(self):
        first = record("google_books", "a", "Physics", "Ada Name", "9780306406157", "1972", "en")
        for date, language, author in (("1973", "eng", "Ada Name"), ("1972", "fr", "Ada Name"),
                                       ("1972", "eng", "Bob Author")):
            with self.subTest(date=date, language=language, author=author):
                second = record("internet_archive", "b", "Physics", author,
                                "0306406152", date, language)
                self.assertEqual(len(find_duplicates([first, second])[0]), 2)

    def test_isbn_of_one_format_is_not_enough_for_multiple_formats(self):
        first = record("google_books", "a", "Physics", "Ada Name", "9780306406157", "1972", "en")
        second = record("internet_archive", "b", "Physics", "Ada Name",
                        ["0306406152", "080442957X"], "1972", "eng")
        self.assertEqual(len(find_duplicates([first, second])[0]), 2)

    def test_supplement_does_not_change_raw_payload_or_existing_values(self):
        raw = {"external_id": "abc", "title": "Book", "language": "en"}
        attributes = {"description": "Catalog description", "language": "ru",
                      "isbns": ["0306406152", "9780306406158"]}
        cleaned = normalize_record("google_books", raw, {"attributes": attributes})
        self.assertEqual(raw, {"external_id": "abc", "title": "Book", "language": "en"})
        self.assertEqual(cleaned["language"], "en")
        self.assertEqual(cleaned["description"], "Catalog description")
        self.assertEqual(cleaned["isbns"], ["9780306406157"])

    def test_ambiguous_candidates_keep_unique_book_keys(self):
        first = record("google_books", "a", "Book", "Ada Name")
        second = record("google_books", "b", "Book", "Ada Name")
        third = record("gutenberg", "c", "Book", "Name, Ada")
        groups, exact, fallback = find_duplicates([first, second, third])
        self.assertEqual((len(groups), exact, fallback), (3, 0, 0))
        self.assertEqual(len({merge_group(group)["dedup_key"] for group in groups}), 3)

    def test_unicode_titles_and_incomplete_author_names(self):
        first = record("google_books", "a", "吾輩は猫である", "John Smith")
        second = record("gutenberg", "b", "坊っちゃん", "John Smith")
        third = record("internet_archive", "c", "吾輩は猫である", "Smith")
        self.assertNotEqual(first["normalized_title"], second["normalized_title"])
        self.assertEqual(len(find_duplicates([first, second, third])[0]), 3)


if __name__ == "__main__":
    unittest.main()
