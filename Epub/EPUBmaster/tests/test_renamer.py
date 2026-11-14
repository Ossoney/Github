import unittest
import re
from pathlib import Path
from epub_modules.renamer import RenamerModule

class TestRenamerModule(unittest.TestCase):
    def setUp(self):
        self.renamer = RenamerModule()

    def test_invert_name_single(self):
        self.assertEqual(self.renamer._invert_name("Platón"), "Platón")

    def test_invert_name_regular(self):
        self.assertEqual(self.renamer._invert_name("Isaac Asimov"), "Asimov, Isaac")
        self.assertEqual(self.renamer._invert_name("Arthur Conan Doyle"), "Doyle, Arthur Conan")

    def test_invert_name_already_inverted(self):
        self.assertEqual(self.renamer._invert_name("Asimov, Isaac"), "Asimov, Isaac")

    def test_is_various_authors(self):
        various_examples = [
            "VV.AA.", "vv.aa.", "Varios Autores", "Autores Varios",
            "Varios", "Colectivo", "Antología", "Various Authors",
            "V.V. A.A.", "VVAA"
        ]
        for name in various_examples:
            self.assertTrue(self.renamer._is_various_authors(name), f"Fallo al detectar varios autores: {name}")

        regular_authors = ["Gabriel García Márquez", "Stephen King", "Homero"]
        for name in regular_authors:
            self.assertFalse(self.renamer._is_various_authors(name), f"Falso positivo en varios autores: {name}")

    def test_invert_name_various(self):
        self.assertEqual(self.renamer._invert_name("Varios Autores"), "VV.AA.")
        self.assertEqual(self.renamer._invert_name("Antología"), "VV.AA.")
        self.assertEqual(self.renamer._invert_name("VV.AA."), "VV.AA.")

    def test_clean_filename(self):
        self.assertEqual(self.renamer._clean_filename("Dune: Parte 1 / Edición especial"), "Dune Parte 1 Edición especial")
        self.assertEqual(self.renamer._clean_filename("Texto  con   muchos     espacios"), "Texto con muchos espacios")

    def test_extract_and_deduplicate_extras(self):
        stem = "[v2] Dune (r1.0)"
        base, izq, der = self.renamer._extract_extras(stem)
        self.assertEqual(base, "Dune")
        self.assertIn("[v2]", izq)
        self.assertIn("(r1.0)", der)

    def test_construct_new_name_regular(self):
        new_name = self.renamer._construct_new_name("Isaac Asimov", "Fundación", "Fundacion")
        self.assertEqual(new_name, "Asimov, Isaac - Fundación.epub")

    def test_construct_new_name_various(self):
        new_name = self.renamer._construct_new_name("VV.AA.", "Terra Nova Vol. 1", "Terra Nova Vol. 1")
        self.assertEqual(new_name, "VV.AA. - Terra Nova Vol. 1.epub")

    def test_analyze_pattern_vvaa_and_regular(self):
        pattern = re.compile(r"(?:.+, .+|VV\.AA\.) - .+\.epub", re.IGNORECASE)
        self.assertTrue(pattern.match("Asimov, Isaac - Fundacion.epub"))
        self.assertTrue(pattern.match("VV.AA. - Terra Nova Vol. 1.epub"))
        self.assertTrue(pattern.match("Garcia Marquez, Gabriel - Cien anos de soledad.epub"))
        # Incorrectos
        self.assertFalse(pattern.match("Isaac Asimov - Fundacion.epub"))
        self.assertFalse(pattern.match("Fundacion.epub"))
        self.assertFalse(pattern.match("Varios Autores - Antologia.epub"))

    def test_fallback_inverted_detection(self):
        # Simular el fallback cuando no hay metadatos OPF
        base = "El nombre del viento - Rothfuss, Patrick"
        parts = base.split(" - ", 1)
        part_a, part_b = parts[0].strip(), parts[1].strip()
        if (',' in part_b and ',' not in part_a) or self.renamer._is_various_authors(part_b):
            name_author = part_b
            name_title = part_a
        else:
            name_author = part_a
            name_title = part_b

        new_name = self.renamer._construct_new_name(name_author, name_title, base)
        self.assertEqual(new_name, "Rothfuss, Patrick - El nombre del viento.epub")


if __name__ == '__main__':
    unittest.main()
