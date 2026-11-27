import shutil
import tempfile
import unittest
from pathlib import Path

from audit_modules.epub_checks import audit_single_epub
from audit_modules.library_checks import run_library_checks
from audit_modules.utils import DEFAULT_CONFIG
from tests.epub_factory import build_valid_epub


class TestLibraryChecks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.cfg = dict(DEFAULT_CONFIG)

    def tearDown(self):
        self.tmp.cleanup()

    def test_filename_issues_and_duplicates(self):
        # 1. Obra con dos revisiones EPL [4234]
        f1 = build_valid_epub(
            self.dir / "Asimov, Isaac - Fundacion [4234] (r1.0).epub",
            title="Fundación",
            author="Isaac Asimov",
        )
        f2 = build_valid_epub(
            self.dir / "Asimov, Isaac - Fundación [4234] (r1.4 jugaor).epub",
            title="Fundación",
            author="Isaac Asimov",
            description="Revisión corregida 1.4 de Fundación con cambios de maquetación.",
        )
        # 2. Duplicado binario exacto de f1
        f1_copy = self.dir / "sub" / "Asimov, Isaac - Fundacion [4234] (r1.0).epub"
        f1_copy.parent.mkdir(exist_ok=True)
        shutil.copy2(f1, f1_copy)

        # 3. Nombre invertido + signo ¿ huérfano + etiqueta duplicada + [EN]
        f_bad = build_valid_epub(
            self.dir / "¿Está vivo Elvis (trad. X) (trad. X) [EN] - Brewer, Gail.epub",
            title="¿Está vivo Elvis?",
            author="Gail Brewer",
            file_as="Brewer, Gail",
        )

        # 4. Volúmenes distintos (NO deben marcarse como duplicados)
        v1 = build_valid_epub(
            self.dir / "Tolkien, J. R. R. - El Señor de los Anillos Vol. 1.epub",
            title="El Señor de los Anillos Vol. 1",
            author="J. R. R. Tolkien",
            file_as="Tolkien, J. R. R.",
        )
        v2 = build_valid_epub(
            self.dir / "Tolkien, J. R. R. - El Señor de los Anillos Vol. 2.epub",
            title="El Señor de los Anillos Vol. 2",
            author="J. R. R. Tolkien",
            file_as="Tolkien, J. R. R.",
        )

        books = [audit_single_epub(str(p), self.cfg) for p in (f1, f2, f1_copy, f_bad, v1, v2)]
        dupes = run_library_checks(books, self.cfg)

        by_name = {b["file_path"]: {i["code"] for i in b["issues"]} for b in books}

        self.assertIn("LIB-004", by_name[str(f1)])   # ASCII vs OPF con tilde
        self.assertIn("LIB-007", by_name[str(f1)])   # Duplicado binario exacto
        self.assertIn("LIB-007", by_name[str(f1_copy)])
        self.assertIn("LIB-008", by_name[str(f2)])   # Mismo ID EPL [4234]

        self.assertIn("LIB-002", by_name[str(f_bad)])  # Invertido
        self.assertIn("LIB-003", by_name[str(f_bad)])  # ¿ huérfano / etiqueta duplicada
        self.assertIn("LIB-006", by_name[str(f_bad)])  # [EN]

        self.assertNotIn("LIB-008", by_name[str(v1)])  # Vol. 1 != Vol. 2
        self.assertNotIn("LIB-008", by_name[str(v2)])

        self.assertEqual(len(dupes["exact_duplicate_groups"]), 1)
        epl_groups = [g for g in dupes["work_duplicate_groups"] if g["type"] == "EPUBLIBRE_ID"]
        self.assertEqual(len(epl_groups), 1)
        self.assertEqual(epl_groups[0]["suggested_keep"], f2.name)

    def test_collection_prefix_and_three_part_name_no_false_positives(self):
        # [02] al inicio es número de colección, NO ID de ePubLibre
        c1 = build_valid_epub(
            self.dir / "[02] Asimov, Isaac - Fundación.epub",
            title="Fundación",
            author="Isaac Asimov",
            date_str="2011-01-05T10:10:16.774000+00:00",
            body_text="Texto único del libro Fundación sobre Hari Seldon y el Imperio Galáctico en Trántor. " * 25,
        )
        c2 = build_valid_epub(
            self.dir / "[02] Effinger, George Alec - Un fuego en el sol.epub",
            title="Un fuego en el sol",
            author="George Alec Effinger",
            file_as="Effinger, George Alec",
            body_text="Texto distinto de la novela ciberpunk Un fuego en el sol ambientada en el Budayeen. " * 25,
        )
        # Formato 3 partes: Prefijo - Apellido, Nombre - Título (no es invertido)
        p3 = build_valid_epub(
            self.dir / "Premio Hugo 1953 - Bester, Alfred - El hombre demolido_X4p.epub",
            title="El hombre demolido",
            author="Alfred Bester",
            file_as="Bester, Alfred",
            body_text="Texto independiente de El hombre demolido con Ben Reich y la sociedad telepática. " * 25,
        )
        books = [audit_single_epub(str(p), self.cfg) for p in (c1, c2, p3)]
        dupes = run_library_checks(books, self.cfg)
        by_path = {b["file_path"]: {i["code"] for i in b["issues"]} for b in books}

        self.assertNotIn("META-011", by_path[str(c1)])
        self.assertNotIn("LIB-008", by_path[str(c1)])
        self.assertNotIn("LIB-008", by_path[str(c2)])
        self.assertNotIn("LIB-002", by_path[str(p3)])
        self.assertEqual(dupes["work_duplicate_groups"], [])


if __name__ == "__main__":
    unittest.main()
