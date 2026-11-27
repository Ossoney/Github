import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict

from audit_modules.epub_checks import audit_single_epub
from audit_modules.library_checks import run_library_checks
from audit_modules.utils import load_config
from norm_modules.online_enricher import OnlineEnricher
from norm_modules.runner import run_normalization
from tests.epub_factory import SPANISH_TEXT_BLOCK, build_valid_epub, make_jpeg_bytes


class _FakeResp:
    def __init__(self, status_code: int = 200, json_data: Any = None, content: bytes = b""):
        self.status_code = status_code
        self._json = json_data if json_data is not None else {}
        self.content = content

    def json(self) -> Any:
        return self._json


class TestBlock1OfflineRulesAndRepairs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.lib = self.root / "lib"
        self.lib.mkdir()
        self.cfg = load_config()
        self.cfg["workers"] = 1

    def tearDown(self):
        self.tmp.cleanup()

    def test_block1_audit_rules_caps_dup_chapters_fixed_layout_cover_aspect_and_fingerprint(self):
        # 1. Libro con título/autor TODO MAYÚSCULAS, capítulo duplicado idéntico y portada apaisada
        dup_chap = f"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Cap</title></head>
<body><h1>Mismo Capítulo</h1><p>{SPANISH_TEXT_BLOCK}</p></body></html>"""
        p1 = build_valid_epub(
            self.lib / "ASIMOV, ISAAC - EL FIN DE LA ETERNIDAD.epub",
            title="EL FIN DE LA ETERNIDAD II",
            author="ISAAC ASIMOV",
            file_as="ASIMOV, ISAAC",
            description="",
            subjects=[],
            date_str="",
            cover_bytes=make_jpeg_bytes(600, 400),  # apaisada -> IMG-010
            custom_chap1_xhtml=dup_chap,
            extra_files={
                "OEBPS/Text/chap1_dup.xhtml": dup_chap.encode("utf-8"),
                "OEBPS/Text/sinopsis.xhtml": (
                    '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml">'
                    "<body><h1>Sinopsis</h1><p>Esta es la sinopsis completa rescatada directamente desde "
                    "la página interna sinopsis.xhtml de ePubLibre sin necesidad de internet.</p></body></html>"
                ).encode("utf-8"),
                "OEBPS/Text/info.xhtml": (
                    '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml">'
                    "<body><p>Año de publicación: 1955</p><p>Género: Ciencia ficción, Novela</p></body></html>"
                ).encode("utf-8"),
            },
            extra_manifest_xml=(
                '<item id="chap1dup" href="Text/chap1_dup.xhtml" media-type="application/xhtml+xml"/>'
                '<item id="sinop" href="Text/sinopsis.xhtml" media-type="application/xhtml+xml"/>'
                '<item id="info" href="Text/info.xhtml" media-type="application/xhtml+xml"/>'
            ),
            extra_spine_xml='<itemref idref="chap1dup"/><itemref idref="sinop"/><itemref idref="info"/>',
        )

        # 2. Segundo libro con DISTINTO nombre y OPF pero EXACTO mismo texto interior -> LIB-009
        p2 = build_valid_epub(
            self.lib / "Otro, Autor - Titulo Distinto.epub",
            title="Título Distinto",
            author="Autor Otro",
            file_as="Otro, Autor",
            custom_chap1_xhtml=dup_chap,
        )

        # 3. Libro fixed-layout (OPF-011)
        p_fix = build_valid_epub(
            self.lib / "Autor, Fijo - Album Ilustrado.epub",
            title="Álbum Ilustrado",
            author="Fijo Autor",
            file_as="Autor, Fijo",
            epub_version="3.0",
            extra_meta_xml='<meta property="rendition:layout">pre-paginated</meta>',
        )

        a1 = audit_single_epub(str(p1), self.cfg)
        a2 = audit_single_epub(str(p2), self.cfg)
        a_fix = audit_single_epub(str(p_fix), self.cfg)
        codes1 = {i["code"] for i in a1["issues"]}

        self.assertIn("META-015", codes1)
        self.assertIn("TXT-011", codes1)
        self.assertIn("IMG-010", codes1)
        self.assertIn("OPF-011", {i["code"] for i in a_fix["issues"]})

        # Verificar LIB-009 (duplicado por huella de texto real)
        run_library_checks([a1, a2], self.cfg)
        self.assertIn("LIB-009", {i["code"] for i in a1["issues"]})
        self.assertIn("LIB-009", {i["code"] for i in a2["issues"]})

        # Normalizar p1: debe rescatar sinopsis/año/géneros de sinopsis.xhtml+info.xhtml,
        # normalizar MAYÚSCULAS respetando número romano II, y eliminar capítulo duplicado TXT-011
        res = run_normalization(str(self.lib), self.cfg, levels=[1, 2, 3], dry_run=False, show_progress=False)
        post1 = audit_single_epub(str(p1), self.cfg)
        post1_codes = {i["code"] for i in post1["issues"]}

        self.assertEqual(post1["meta"]["title"], "El fin de la eternidad II")
        self.assertEqual(post1["meta"]["authors"], ["Isaac Asimov"])
        self.assertNotIn("META-015", post1_codes)
        self.assertNotIn("META-009", post1_codes)  # rescatada de sinopsis.xhtml!
        self.assertNotIn("META-010", post1_codes)  # rescatados de info.xhtml!
        self.assertNotIn("TXT-011", post1_codes)   # capítulo duplicado eliminado!


class TestBlock3OnlineEnricher(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cache_db = self.root / "online_cache.sqlite"
        self.lib = self.root / "lib"
        self.lib.mkdir()
        self.cfg = load_config()
        self.cfg["workers"] = 1

    def tearDown(self):
        self.tmp.cleanup()

    def test_online_cascade_openlibrary_to_google_and_sqlite_cache(self):
        fake_cover = make_jpeg_bytes(400, 600)
        calls = []

        def fake_get(url: str, params: Dict[str, Any] = None, timeout: float = 8.0):
            calls.append(url)
            if "openlibrary.org/search.json" in url:
                return _FakeResp(
                    200,
                    {
                        "docs": [
                            {
                                "title": "Fundación",
                                "author_name": ["Isaac Asimov"],
                                "first_publish_year": 1951,
                                "isbn": ["9788497599245"],
                                "subject": ["Science Fiction", "Fiction"],
                                "key": "/works/OL46125W",
                                "cover_i": 123456,
                            }
                        ]
                    },
                )
            if "openlibrary.org/works/OL46125W.json" in url:
                # Sin descripción en OL -> debe caer a Google Books para sinopsis en español!
                return _FakeResp(200, {"title": "Fundación"})
            if "covers.openlibrary.org/b/id/123456-L.jpg" in url:
                return _FakeResp(200, content=fake_cover)
            if "googleapis.com/books/v1/volumes" in url:
                return _FakeResp(
                    200,
                    {
                        "items": [
                            {
                                "volumeInfo": {
                                    "title": "Fundación",
                                    "authors": ["Isaac Asimov"],
                                    "description": "El hombre más importante de la galaxia es Hari Seldon, creador de la psicohistoria.",
                                    "categories": ["Science Fiction"],
                                    "publishedDate": "1951",
                                }
                            }
                        ]
                    },
                )
            return _FakeResp(404)

        enricher = OnlineEnricher(
            cache_db_path=self.cache_db,
            ol_min_interval=0.0,
            gb_min_interval=0.0,
            http_get=fake_get,
        )
        try:
            # 1ª llamada: consulta OL (portada, ISBN, año, géneros) + Google Books (sinopsis)
            d1 = enricher.lookup(
                title="Fundación",
                author="Isaac Asimov",
                need_cover=True,
                need_description=True,
                need_subjects=True,
            )
            self.assertIsNotNone(d1)
            self.assertIn("psicohistoria", d1["description"])
            self.assertEqual(d1["isbn"], "9788497599245")
            self.assertEqual(d1["year"], "1951")
            self.assertIn("Ciencia ficción", d1["subjects"])
            self.assertTrue(d1.get("cover_bytes"))
            calls_after_first = len(calls)
            self.assertGreaterEqual(calls_after_first, 3)

            # 2ª llamada idéntica: 100% desde caché SQLite (0 nuevas peticiones HTTP!)
            d2 = enricher.lookup(
                title="Fundación",
                author="Isaac Asimov",
                need_cover=True,
                need_description=True,
                need_subjects=True,
            )
            self.assertEqual(len(calls), calls_after_first)
            self.assertEqual(d2["description"], d1["description"])
            self.assertEqual(d2["cover_bytes"], d1["cover_bytes"])
            self.assertEqual(enricher.stats["cache_hits"], 1)
        finally:
            enricher.close()

        # Integración end-to-end: EPUB sin portada ni sinopsis ni géneros recibe portada real online (no minimalista)
        p = build_valid_epub(
            self.lib / "Asimov, Isaac - Fundación.epub",
            description="",
            subjects=[],
            isbn="",
            cover_bytes=None,
        )
        # Quitar portada del EPUB sintético para simular libro sin portada
        import zipfile
        no_cov_p = self.lib / "Asimov, Isaac - Fundación Sin Portada.epub"
        with zipfile.ZipFile(p, "r") as zin, zipfile.ZipFile(no_cov_p, "w") as zout:
            for info in zin.infolist():
                if "cover" in info.filename.lower():
                    continue
                data = zin.read(info)
                if info.filename.endswith(".opf"):
                    txt = data.decode("utf-8")
                    import re
                    txt = re.sub(r"<[^>]*cover[^>]*/>", "", txt)
                    data = txt.encode("utf-8")
                zout.writestr(info, data)
        p.unlink()

        res = run_normalization(
            str(self.lib),
            self.cfg,
            levels=[1, 2, 3],
            dry_run=False,
            show_progress=False,
            enrich_online=True,
            preloaded_online_map={str(no_cov_p): d1},
        )
        changes = " | ".join(res["entries"][0]["changes"])
        self.assertIn("ONLINE", changes)
        self.assertIn("portada real descargada", changes)
        self.assertNotIn("portada tipográfica minimalista", changes)

        post = audit_single_epub(str(no_cov_p), self.cfg)
        self.assertTrue(post["meta"]["has_cover"])
        self.assertEqual(post["meta"]["isbn"], "9788497599245")
        self.assertNotIn("META-009", {i["code"] for i in post["issues"]})
        self.assertNotIn("META-010", {i["code"] for i in post["issues"]})


if __name__ == "__main__":
    unittest.main()
