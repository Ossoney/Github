import hashlib
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

from audit_modules.epub_checks import audit_single_epub
from audit_modules.utils import load_config
from norm_modules.fix_library import build_normalized_filename
from norm_modules.runner import run_normalization
from norm_modules.safe_io import restore_from_original_folder
from tests.epub_factory import (
    ENGLISH_TEXT_BLOCK,
    SPANISH_TEXT_BLOCK,
    build_valid_epub,
    make_jpeg_bytes,
    make_png_bytes,
)


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _build_empty_opf_story(dest: Path) -> Path:
    """Replica fielmente el patrón real de los 65 relatos con <metadata/> vacío y sin toc.ncx."""
    opf = """<?xml version='1.0' encoding='UTF-8'?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0">
  <metadata/>
  <manifest>
    <item id="css0001" href="style.css" media-type="text/css"/>
    <item id="content_0" href="content_0.html" media-type="application/xhtml+xml"/>
  </manifest>
  <spine toc="ncx">
    <itemref idref="content_0"/>
  </spine>
</package>"""
    container = """<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/document.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""
    html = f"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>El cobarde vivo</title>
<link rel="stylesheet" type="text/css" href="style.css"/></head>
<body><h1>El cobarde vivo</h1><p>{SPANISH_TEXT_BLOCK}</p></body></html>"""
    css = "body { color: #000000; background-color: #ffffff; }"

    with zipfile.ZipFile(dest, "w") as zf:
        zf.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/document.opf", opf.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/style.css", css.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/content_0.html", html.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
    return dest


class TestNormalizerEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.lib = self.root / "biblioteca"
        self.rep = self.root / "reports"
        self.lib.mkdir()
        self.cfg = load_config()
        self.cfg["workers"] = 1

    def tearDown(self):
        self.tmp.cleanup()

    def test_empty_opf_reconstructed_with_minimalist_cover_and_toc(self):
        p = _build_empty_opf_story(self.lib / "Anderson, Poul - El cobarde vivo_X4p.epub")
        pre_hash = _sha256(p)

        # Dry-run NO debe tocar disco
        res_dry = run_normalization(str(self.lib), self.cfg, levels=[1, 2, 3], dry_run=True, show_progress=False)
        self.assertEqual(_sha256(p), pre_hash)
        self.assertEqual(res_dry["delta"]["covers_generated_count"], 1)
        self.assertGreater(res_dry["delta"]["issues_eliminated"], 6)

        # Ejecución real in_place con respaldo en ORIGINAL/
        res = run_normalization(str(self.lib), self.cfg, levels=[1, 2, 3], dry_run=False, report_dir=self.rep, show_progress=False)
        self.assertEqual(res["delta"]["normalized_count"], 1)
        backup = self.lib / "ORIGINAL" / p.name
        self.assertTrue(backup.exists())
        self.assertEqual(_sha256(backup), pre_hash)

        # Verificar que el libro normalizado tiene metadatos, TOC, portada minimalista y 0 fallos críticos/altos
        post = audit_single_epub(str(p), self.cfg)
        post_codes = {i["code"] for i in post["issues"]}
        self.assertEqual(post["meta"]["title"], "El cobarde vivo")
        self.assertEqual(post["meta"]["authors"], ["Poul Anderson"])
        self.assertEqual(post["meta"]["file_as"], "Anderson, Poul")
        self.assertEqual(post["meta"]["language"], "es")
        self.assertTrue(post["meta"]["has_cover"])
        for fixed_code in ("OPF-008", "META-001", "META-002", "META-006", "TOC-001", "IMG-001", "CSS-002"):
            self.assertNotIn(fixed_code, post_codes)

        # Verificar --restore devuelve el archivo original exacto
        rest = restore_from_original_folder(self.lib, journal_path=self.rep / "norm_journal.json", dry_run=False)
        self.assertEqual(rest["restored"], 1)
        self.assertEqual(_sha256(p), pre_hash)

    def test_l1_l2_l3_complex_repairs(self):
        solid_black = make_jpeg_bytes(200, 150, solid=True)
        bad_chap = f"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
<head><title>Cap 1</title><link rel="stylesheet" type="text/css" href="../Styles/missing.css"/></head>
<body>
  <h1 id="c1">Cap&iacute;tulo 1</h1>
  <script>alert(1)</script>
  <p>Texto con mojibake: camiÃ³n y Â¿QuÃ© tal? {SPANISH_TEXT_BLOCK}</p>
  <p><img src="../Images/EPL_logo.jpg" alt="logo"/></p>
</body>
</html>"""
        p = build_valid_epub(
            self.lib / "AA. VV. - [Saga 01] Antologia [5555] (r1.2).epub",
            title="[Saga 01] Antología",
            author="AA. VV.",
            file_as="",
            language="UND",
            subjects=["Fiction, Science Fiction, epublibre"],
            date_str="0101-01-01T00:00:00+00:00",
            epub_version="3.0",
            compress_mimetype=True,
            mimetype_first=False,
            cover_bytes=make_jpeg_bytes(400, 600, mode="CMYK"),
            ncx_uid="urn:uuid:desincronizado",
            custom_chap1_xhtml=bad_chap,
            custom_css='body { color: #000000; background-color: #fff; } @font-face { src: url("../Fonts/deleted.ttf"); }',
            extra_files={
                "META-INF/calibre_bookmarks.txt": b"junk",
                "OEBPS/Images/EPL_logo.jpg": solid_black,
                "OEBPS/Images/fake.jpg": make_png_bytes(),
                "OEBPS/Fonts/unused.otf": b"OTTOdummy",
            },
            extra_manifest_xml=(
                '<item id="1068" href="Images/EPL_logo.jpg" media-type="image/jpeg"/>'
                '<item id="f_del" href="Fonts/deleted.ttf" media-type="font/ttf"/>'
                '<item id="f_un" href="Fonts/unused.otf" media-type="font/otf"/>'
                '<item id="img_fake" href="Images/fake.jpg" media-type="image/jpeg"/>'
            ),
        )

        res = run_normalization(str(self.lib), self.cfg, levels=[1, 2, 3, 4], dry_run=False, report_dir=self.rep, show_progress=False)
        self.assertEqual(res["delta"]["normalized_count"], 1)
        final_p = Path(res["entries"][0]["final_path"])
        self.assertTrue(final_p.exists())
        # Nombre ePubLibre completo normalizado: VV.AA. - [Saga 01] Antología [5555] (r1.2).epub
        self.assertEqual(final_p.name, "VV.AA. - [Saga 01] Antología [5555] (r1.2).epub")

        post = audit_single_epub(str(final_p), self.cfg)
        post_codes = {i["code"] for i in post["issues"]}
        for cleared in ("ZIP-004", "ZIP-009", "OPF-003", "OPF-009", "TOC-002", "META-003", "META-006", "META-008", "META-010", "META-011", "IMG-005", "IMG-007", "IMG-008", "TXT-002", "TXT-003", "TXT-009", "CSS-001", "CSS-002", "CSS-004", "CSS-005"):
            self.assertNotIn(cleared, post_codes, f"Regla {cleared} debía quedar reparada; restantes: {post['issues']}")

    def test_drm_skipped_and_obfuscated_fonts_uuid_protected(self):
        drm_xml = b"""<?xml version="1.0"?>
        <encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"
                    xmlns:enc="http://www.w3.org/2001/04/xmlenc#">
          <enc:EncryptedData>
            <enc:EncryptionMethod Algorithm="http://www.w3.org/2001/04/xmlenc#aes128-cbc"/>
            <enc:CipherData><enc:CipherReference URI="OEBPS/Text/chap1.xhtml"/></enc:CipherData>
          </enc:EncryptedData>
        </encryption>"""
        p_drm = build_valid_epub(
            self.lib / "Autor - Libro DRM.epub",
            extra_files={"META-INF/encryption.xml": drm_xml},
        )
        h_before = _sha256(p_drm)
        res = run_normalization(str(self.lib), self.cfg, levels=[1, 2, 3, 4], dry_run=False, show_progress=False)
        self.assertEqual(res["delta"]["skipped_drm_count"], 1)
        self.assertEqual(_sha256(p_drm), h_before)

    def test_level4_spanish_surnames_coauthors_orphan_punctuation_and_dedupe(self):
        # 1. Dos apellidos hispanos preservados
        n1 = build_normalized_filename(
            self.lib / "Calvo Poyato, Jose - El hechizo del rey [51836] (r1.2).epub",
            {"title": "El hechizo del rey", "authors": ["José Calvo Poyato"], "file_as": "", "epl_id": "51836", "epl_rev": "r1.2"},
            self.cfg,
        )
        self.assertEqual(n1, "Calvo Poyato, José - El hechizo del rey [51836] (r1.2).epub")

        # 2. Coautores + guion en apellido + signo ¿ huérfano eliminado + duplicado (trad. X)
        n2 = build_normalized_filename(
            self.lib / "Barker, J. D. & Patterson, James - ¿Esta vivo (trad. X) (trad. X) [78899] (r1.0 jugaor).epub",
            {"title": "¿Está vivo? (trad. X) (trad. X)", "authors": ["J. D. Barker", "James Patterson"], "file_as": "", "epl_id": "78899", "epl_rev": "r1.0 jugaor"},
            self.cfg,
        )
        self.assertEqual(n2, "Barker, J. D. & Patterson, James - Está vivo (trad. X) [78899] (r1.0 jugaor).epub")

        # 3. Deduplicación por ID EPL (r1.0 movido a POSIBLES_DUPLICADOS, r1.4 conservado)
        f_old = build_valid_epub(self.lib / "Asimov, Isaac - Fundación [4234] (r1.0).epub")
        f_new = build_valid_epub(
            self.lib / "Asimov, Isaac - Fundación [4234] (r1.4).epub",
            description="Edición revisada 1.4 de Fundación.",
        )
        res = run_normalization(str(self.lib), self.cfg, levels=[4], dry_run=False, show_progress=False)
        self.assertEqual(res["delta"]["duplicates_moved_count"], 1)
        self.assertTrue(f_new.exists())
        self.assertFalse(f_old.exists())
        self.assertTrue((self.lib / "POSIBLES_DUPLICADOS" / f_old.name).exists())

    def test_regression_coauthors_underscores_swapped_opf_and_relinking(self):
        # 1. Coautores con coma y '&' + O_Leary en OPF vacío
        p_co = _build_empty_opf_story(self.lib / "Ward, Charles & O_Leary, Timothy J. - Investigación_X4p.epub")

        # 2. Guion bajo en autor OPF + serie float '1.0'
        p_und = build_valid_epub(
            self.lib / "Premio Nebula - Haldeman, Joe - La guerra interminable_X4p.epub",
            title="La guerra interminable",
            author="Joe_Haldeman",
            file_as="Joe_Haldeman",
            extra_meta_xml='<meta name="calibre:series" content="La guerra interminable"/><meta name="calibre:series_index" content="1.0"/>',
        )

        # 3. Título y autor intercambiados en OPF Y archivo (Clifford D. Simak)
        p_swap1 = build_valid_epub(
            self.lib / "[ 67] La Autopista de la Eternidad - Clifford D. Simak_X4p.epub",
            title="Clifford D. Simak",
            author="La Autopista de la Eternidad",
            file_as="de la Eternidad, La Autopista",
        )

        # 4. Coautor con primer creator siendo el título + enlace interno roto re-enlazable a chap2
        chap1_link = f"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
<head><title>Cap 1</title><link rel="stylesheet" type="text/css" href="../Styles/style.css"/></head>
<body>
  <h1 id="c1">Capítulo 1</h1>
  <p><a href="chap1.xhtml#c2">Ir al capítulo 2</a> {SPANISH_TEXT_BLOCK}</p>
  <p><img src="../Images/COVER.JPG" alt="case-mismatch"/></p>
</body>
</html>"""
        p_swap2 = build_valid_epub(
            self.lib / "[ 68] Mundos en el Abismo - Juan Miguel Aguilera_X4p.epub",
            title="Juan Miguel Aguilera",
            author="Mundos en el Abismo",
            file_as="el Abismo, Mundos en",
            extra_meta_xml='<dc:creator xmlns:dc="http://purl.org/dc/elements/1.1/">Javier Redal</dc:creator>',
            custom_chap1_xhtml=chap1_link,
        )

        res = run_normalization(str(self.lib), self.cfg, levels=[1, 2, 3, 4], dry_run=False, show_progress=False)
        final_names = {Path(e["original_path"]).name: Path(e["final_path"]).name for e in res["entries"]}

        self.assertEqual(
            final_names[p_co.name],
            "Ward, Charles & O'Leary, Timothy J. - Investigación_X4p.epub",
        )
        self.assertEqual(
            final_names[p_und.name],
            "Haldeman, Joe - [La guerra interminable 01] La guerra interminable_X4p.epub",
        )
        self.assertEqual(
            final_names[p_swap1.name],
            "Simak, Clifford D. - La Autopista de la Eternidad_X4p.epub",
        )
        self.assertEqual(
            final_names[p_swap2.name],
            "Aguilera, Juan Miguel & Redal, Javier - Mundos en el Abismo_X4p.epub",
        )

        # Comprobar que el ancla movida (#c2) y el case-mismatch de imagen (COVER.JPG) quedaron reparados
        p_swap2_final = self.lib / final_names[p_swap2.name]
        post2 = audit_single_epub(str(p_swap2_final), self.cfg)
        codes2 = {i["code"] for i in post2["issues"]}
        self.assertNotIn("TXT-008", codes2)
        self.assertNotIn("IMG-009", codes2)


if __name__ == "__main__":
    unittest.main()
