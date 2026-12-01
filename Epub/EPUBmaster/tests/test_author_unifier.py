import tempfile
import unittest
import zipfile
from collections import Counter
from pathlib import Path

from epub_modules.author_unifier import (
    AuthorUnifierModule,
    clean_dirty_tags_in_filename,
    pick_canonical_author,
)
from epub_modules.renamer import RenamerModule


def _make_mini_epub(path: Path, title: str, author: str, file_as: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="BookId">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
    <dc:identifier id="BookId">urn:uuid:11111111-1111-1111-1111-111111111111</dc:identifier>
    <dc:title>{title}</dc:title>
    <dc:creator opf:role="aut" opf:file-as="{file_as}">{author}</dc:creator>
    <dc:language>es</dc:language>
  </metadata>
  <manifest><item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/></manifest>
  <spine><itemref idref="c1"/></spine>
</package>"""
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", '<container><rootfiles><rootfile full-path="content.opf"/></rootfiles></container>')
        zf.writestr("content.opf", opf)
        zf.writestr("c1.xhtml", "<html xmlns='http://www.w3.org/1999/xhtml'><body><p>Hola mundo.</p></body></html>")
    return path


class TestAuthorUnifier(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_pick_canonical_author_rules(self):
        self.assertEqual(pick_canonical_author(Counter({"VV.AA.": 10, "VV., AA.": 20})), "VV.AA.")
        self.assertEqual(pick_canonical_author(Counter({"Dick, Philip K.": 49, "Dick, Philip K": 3})), "Dick, Philip K.")
        self.assertEqual(pick_canonical_author(Counter({"Lovecraft, H. P.": 52, "Lovecraft, H.P.": 1})), "Lovecraft, H. P.")
        self.assertEqual(pick_canonical_author(Counter({"Cortázar, Julio": 1, "Cortazar, Julio": 1})), "Cortázar, Julio")
        self.assertEqual(pick_canonical_author(Counter({"Dumas, Alexandre": 46, "Dumas, Alexandré": 1})), "Dumas, Alexandre")
        self.assertEqual(pick_canonical_author(Counter({"O’Brian, Patrick": 20, "O'Brian, Patrick": 12})), "O'Brian, Patrick")
        self.assertEqual(pick_canonical_author(Counter({"Showalter, Gena": 23, "SHOWALTER, GENA": 1})), "Showalter, Gena")

    def test_clean_dirty_tags(self):
        self.assertEqual(
            clean_dirty_tags_in_filename("Altshuler, José - El fuego (Spanish Edition) [FondoCulturaEconómica].epub"),
            "Altshuler, José - El fuego.epub",
        )
        self.assertEqual(
            clean_dirty_tags_in_filename("Andersen, Hans - La sombra [83925] (r1 (compressed).epub"),
            "Andersen, Hans - La sombra [83925].epub",
        )

    def test_end_to_end_unify_case_only_opf_sync_and_undo(self):
        sub = self.root / "SciFi"
        _make_mini_epub(sub / "Dick, Philip K. - Ubik.epub", "Ubik", "Philip K. Dick", "Dick, Philip K.")
        _make_mini_epub(sub / "Dick, Philip K - Valis.epub", "Valis", "Philip K Dick", "Dick, Philip K")
        _make_mini_epub(sub / "McIntire, Kelltom - Oeste 1.epub", "Oeste 1", "Kelltom McIntire", "McIntire, Kelltom")
        _make_mini_epub(sub / "Mcintire, Kelltom - Oeste 2 (Spanish Edition) [FondoCulturaEconómica].epub", "Oeste 2", "Kelltom Mcintire", "Mcintire, Kelltom")

        mod = AuthorUnifierModule()
        res = mod.run(self.root, dry_run=False, recursive=True, auto_confirm=True, backup_originals=True)
        self.assertEqual(res["renamed"], 2)
        self.assertEqual(res["opf_updated"], 2)
        self.assertEqual(res["errors"], 0)

        p_valis = sub / "Dick, Philip K. - Valis.epub"
        p_o2 = sub / "McIntire, Kelltom - Oeste 2.epub"
        self.assertTrue(p_valis.is_file())
        self.assertTrue(p_o2.is_file())

        # Comprobar OPF sincronizado con display + file-as correctos
        with zipfile.ZipFile(p_valis) as zf:
            opf_txt = zf.read("content.opf").decode("utf-8")
            self.assertIn("Philip K. Dick", opf_txt)
            self.assertIn('file-as="Dick, Philip K."', opf_txt)

        # Comprobar que ORIGINAL/ preservó el árbol de subcarpetas y [7] Deshacer lo revierte limpio
        self.assertTrue((self.root / "ORIGINAL" / "SciFi" / "Dick, Philip K - Valis.epub").is_file())
        RenamerModule().restore_originals(self.root, dry_run=False)
        self.assertTrue((sub / "Dick, Philip K - Valis.epub").is_file())
        self.assertFalse(p_valis.exists())

    def test_normalize_author_structure(self):
        from epub_modules.author_unifier import normalize_author_structure

        self.assertEqual(normalize_author_structure("Galdós, Benito Pérez"), "Pérez Galdós, Benito")
        self.assertEqual(normalize_author_structure("Gaite, Carmen Martín"), "Martín Gaite, Carmen")
        self.assertEqual(normalize_author_structure("Fabra, Jordi Sierra i"), "Sierra i Fabra, Jordi")
        self.assertEqual(normalize_author_structure("de Balzac, Honoré"), "Balzac, Honoré de")
        self.assertEqual(normalize_author_structure("Carré, John le"), "Le Carré, John")
        self.assertEqual(normalize_author_structure("Ramon J Sender"), "Sender, Ramon J")
        self.assertEqual(normalize_author_structure("James Oliver Curwood"), "Curwood, James Oliver")
        self.assertEqual(normalize_author_structure("Lao Tsé"), "Lao Tsé")
        self.assertEqual(normalize_author_structure("A, B; C, D"), "A, B & C, D")


if __name__ == "__main__":
    unittest.main()
