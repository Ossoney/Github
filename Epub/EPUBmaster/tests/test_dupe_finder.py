import unittest
from pathlib import Path
from epub_modules.dupe_finder import (
    _canonical_key, _normalize_clean_title, _parse_version_tag,
    _strip_version_tag, _check_version_only_difference,
    _symmetric_fingerprint, _detect_orientation_and_suggest_fix, DupeFinderModule
)

class TestDupeFinder(unittest.TestCase):
    def test_canonical_key_accents_and_case(self):
        self.assertEqual(_canonical_key("Fundación"), "fundacion")
        self.assertEqual(_canonical_key("DÚNE"), "dune")
        self.assertEqual(_canonical_key("Hijos de Dune (Edición Especial)"), "hijosdedune")
        self.assertEqual(_canonical_key("El señor de los anillos [v2]"), "elsenordelosanillos")

    def test_parse_version_tag(self):
        self.assertEqual(_parse_version_tag("Libro (r1.0).epub"), (1, 0))
        self.assertEqual(_parse_version_tag("Libro [v2.1.3].epub"), (2, 1, 3))
        self.assertEqual(_parse_version_tag("Libro (rev 2).epub"), (2,))
        self.assertIsNone(_parse_version_tag("Libro normal.epub"))

    def test_strip_version_tag(self):
        cleaned1 = _strip_version_tag("Terra Nova (r1.0).epub")
        cleaned2 = _strip_version_tag("Terra Nova [v2].epub")
        cleaned3 = _strip_version_tag("Terra Nova.epub")
        self.assertEqual(cleaned1, "terra nova")
        self.assertEqual(cleaned2, "terra nova")
        self.assertEqual(cleaned3, "terra nova")

    def test_check_version_only_difference(self):
        class DummyFile:
            def __init__(self, name):
                self.name = name

        item1 = {'file': DummyFile("Asimov, Isaac - Fundacion (r1.0).epub")}
        item2 = {'file': DummyFile("Asimov, Isaac - Fundacion [v2.0].epub")}
        item3 = {'file': DummyFile("Asimov, Isaac - Fundacion.epub")}

        winner, losers = _check_version_only_difference([item1, item2, item3])
        self.assertIsNotNone(winner)
        self.assertEqual(winner['file'].name, "Asimov, Isaac - Fundacion [v2.0].epub")
        self.assertEqual(len(losers), 2)

    def test_check_version_only_difference_different_titles(self):
        class DummyFile:
            def __init__(self, name):
                self.name = name

        item1 = {'file': DummyFile("Asimov, Isaac - Fundacion (r1.0).epub")}
        item2 = {'file': DummyFile("Asimov, Isaac - Fundacion e Imperio [v2.0].epub")}

        winner, losers = _check_version_only_difference([item1, item2])
        self.assertIsNone(winner)
        self.assertIsNone(losers)

    def test_symmetric_fingerprint_identical_across_order(self):
        fp1 = _symmetric_fingerprint("Isaac Asimov", "Fundación")
        fp2 = _symmetric_fingerprint("Fundación", "Asimov, Isaac")
        fp3 = _symmetric_fingerprint("Fundación [v2]", "Isaac Asimov")
        self.assertEqual(fp1, fp2)
        self.assertEqual(fp1, fp3)

    def test_detect_orientation_inverted_by_comma(self):
        is_inv, fix = _detect_orientation_and_suggest_fix(Path("dummy.epub"), "Fundación", "Asimov, Isaac")
        self.assertTrue(is_inv)
        self.assertEqual(fix, "Asimov, Isaac - Fundación.epub")

    def test_detect_orientation_regular(self):
        is_inv, fix = _detect_orientation_and_suggest_fix(Path("dummy.epub"), "Asimov, Isaac", "Fundación")
        self.assertFalse(is_inv)
        self.assertIsNone(fix)

    def test_find_duplicate_groups_inverted(self):
        files = [
            Path("Asimov, Isaac - Fundacion.epub"),
            Path("Fundacion - Isaac Asimov.epub")
        ]
        finder = DupeFinderModule()
        groups = finder._find_duplicate_groups(files)
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]), 2)


if __name__ == '__main__':
    unittest.main()
