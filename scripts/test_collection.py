"""Проверки сохранности JSONL во временной папке."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from collect_data import append_jsonl, existing_ids, write_jsonl_line


class CollectionTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "books.jsonl"
        self.original = b'{"external_id":"original"}'
        self.path.write_bytes(self.original)

    def test_append_preserves_original_and_adds_missing_newline(self):
        seen = existing_ids(self.path)
        with append_jsonl(self.path, seen, 2) as output:
            write_jsonl_line(output, {"external_id": "extra"})
            seen.add("extra")
        self.assertEqual(self.path.read_bytes().splitlines()[0], self.original)
        self.assertEqual(len(self.path.read_bytes().splitlines()), 2)
        self.assertEqual(existing_ids(self.path), {"original", "extra"})

    def test_unreached_target_preserves_original(self):
        seen = existing_ids(self.path)
        with append_jsonl(self.path, seen, 3) as output:
            write_jsonl_line(output, {"external_id": "extra"})
            seen.add("extra")
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_parser_error_preserves_original(self):
        seen = existing_ids(self.path)
        with self.assertRaises(RuntimeError):
            with append_jsonl(self.path, seen, 2) as output:
                write_jsonl_line(output, {"external_id": "extra"})
                seen.add("extra")
                raise RuntimeError("Каталог недоступен")
        self.assertEqual(self.path.read_bytes(), self.original)


if __name__ == "__main__":
    unittest.main()
