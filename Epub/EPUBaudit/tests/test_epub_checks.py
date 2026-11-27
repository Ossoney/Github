import tempfile
import unittest
import zipfile
from pathlib import Path

from audit_modules.epub_checks import audit_single_epub
from audit_modules.utils import DEFAULT_CONFIG
from tests.epub_factory import (
    ENGLISH_TEXT_BLOCK,
    build_valid_epub,
    make_jpeg_bytes,
    make_png_bytes,
)


def _codes(res):
    return {i["code"] for i in res["issues"]}


class TestEpubChecks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.cfg = dict(DEFAULT_CONFIG)

    def tearDown(self):
        self.tmp.cleanup()

    def test_valid_clean_epub_has_zero_issues(self):
        p = build_valid_epub(self.dir / "Asimov, Isaac - Fundación [100] (r1.0).epub")
        res = audit_single_epub(str(p), self.cfg)
        self.assertEqual(res["issues"], [], f"Un EPUB limpio no debe tener fallos: {res['issues']}")
        self.assertTrue(res["meta"]["has_cover"])
        self.assertEqual(res["meta"]["epl_id"], "100")
        self.assertEqual(res["meta"]["epl_rev"], "r1.0")
        self.assertEqual(res["meta"]["detected_language"], "es")

    def test_corrupt_and_disguised_files(self):
        empty = self.dir / "vacio.epub"
        empty.write_bytes(b"")
        self.assertIn("ZIP-001", _codes(audit_single_epub(str(empty), self.cfg)))

        fake_pdf = self.dir / "falso.epub"
        fake_pdf.write_bytes(b"%PDF-1.7\nesto es un pdf disfrazado")
        self.assertIn("ZIP-002", _codes(audit_single_epub(str(fake_pdf), self.cfg)))

    def test_mimetype_and_junk_detection(self):
        p = build_valid_epub(
            self.dir / "Asimov, Isaac - Fundación.epub",
            compress_mimetype=True,
            mimetype_first=False,
            extra_files={"__MACOSX/._cover.jpg": b"junk"},
        )
        codes = _codes(audit_single_epub(str(p), self.cfg))
        self.assertIn("ZIP-004", codes)
        self.assertIn("ZIP-009", codes)

    def test_drm_vs_font_obfuscation(self):
        drm_xml = b"""<?xml version="1.0"?>
        <encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"
                    xmlns:enc="http://www.w3.org/2001/04/xmlenc#">
          <enc:EncryptedData>
            <enc:EncryptionMethod Algorithm="http://www.w3.org/2001/04/xmlenc#aes128-cbc"/>
            <enc:CipherData><enc:CipherReference URI="OEBPS/Text/chap1.xhtml"/></enc:CipherData>
          </enc:EncryptedData>
        </encryption>"""
        p_drm = build_valid_epub(
            self.dir / "Asimov, Isaac - DRM.epub",
            extra_files={"META-INF/encryption.xml": drm_xml},
        )
        self.assertIn("ZIP-006", _codes(audit_single_epub(str(p_drm), self.cfg)))

        obf_xml = b"""<?xml version="1.0"?>
        <encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"
                    xmlns:enc="http://www.w3.org/2001/04/xmlenc#">
          <enc:EncryptedData>
            <enc:EncryptionMethod Algorithm="http://www.idpf.org/2008/embedding"/>
            <enc:CipherData><enc:CipherReference URI="OEBPS/Fonts/book.ttf"/></enc:CipherData>
          </enc:EncryptedData>
        </encryption>"""
        p_obf = build_valid_epub(
            self.dir / "Asimov, Isaac - Obfuscated.epub",
            extra_files={"META-INF/encryption.xml": obf_xml, "OEBPS/Fonts/book.ttf": b"\x00\x01\x00\x00"},
            extra_manifest_xml='<item id="f1" href="Fonts/book.ttf" media-type="font/ttf"/>',
            custom_css='@font-face { font-family: Book; src: url("../Fonts/book.ttf"); }',
        )
        codes_obf = _codes(audit_single_epub(str(p_obf), self.cfg))
        self.assertNotIn("ZIP-006", codes_obf)
        self.assertNotIn("CSS-006", codes_obf)

    def test_metadata_epl_and_language_contradiction(self):
        p = build_valid_epub(
            self.dir / "AA. VV. - [Saga 01] Antologia.epub",
            title="[Saga 01] Antología",
            author="AA. VV.",
            file_as="",
            language="es",
            body_text=ENGLISH_TEXT_BLOCK,
            subjects=["Fiction, Science Fiction"],
            date_str="0101-01-01",
            isbn="978-84-9759-924-0",  # checksum inválido
            ncx_uid="urn:uuid:otro-uid-distinto",
        )
        codes = _codes(audit_single_epub(str(p), self.cfg))
        self.assertIn("META-003", codes)  # AA. VV. sin unificar
        self.assertIn("META-005", codes)  # falta file-as
        self.assertIn("META-007", codes)  # dc:language=es pero texto en inglés
        self.assertIn("META-008", codes)  # saga sin calibre:series
        self.assertIn("META-010", codes)  # subjects concatenados / inglés
        self.assertIn("META-011", codes)  # fecha 0101-01-01
        self.assertIn("META-012", codes)  # ISBN checksum malo
        self.assertIn("TOC-002", codes)   # dtb:uid distinto

    def test_images_cmyk_wrong_ext_and_corrupt(self):
        p = build_valid_epub(
            self.dir / "Asimov, Isaac - Imágenes.epub",
            cover_bytes=make_jpeg_bytes(400, 600, mode="CMYK"),
            extra_files={
                "OEBPS/Images/fake.jpg": make_png_bytes(),
                "OEBPS/Images/broken.jpg": b"not-a-valid-jpeg-stream",
            },
            extra_manifest_xml=(
                '<item id="img2" href="Images/fake.jpg" media-type="image/jpeg"/>'
                '<item id="img3" href="Images/broken.jpg" media-type="image/jpeg"/>'
            ),
        )
        codes = _codes(audit_single_epub(str(p), self.cfg))
        self.assertIn("IMG-005", codes)  # CMYK
        self.assertIn("IMG-006", codes)  # corrupta
        self.assertIn("IMG-007", codes)  # PNG disfrazado de JPG

    def test_xhtml_mojibake_entities_script_broken_links_and_css(self):
        bad_chap = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
<head>
  <title>Cap 1</title>
  <link rel="stylesheet" type="text/css" href="../Styles/no_existe.css"/>
</head>
<body>
  <h1 id="c1">Cap&iacute;tulo 1</h1>
  <script>alert(1)</script>
  <p>Esto tiene mojibake: camiÃ³n y Â¿QuÃ© pasÃ³? &nbsp; Visita lectulandia para más.</p>
  <p><a href="chap2.xhtml#nota_inexistente">Nota 1</a></p>
  <p><img src="../Images/no_existe.jpg" alt="x"/></p>
</body>
</html>"""
        p = build_valid_epub(
            self.dir / "Asimov, Isaac - Texto Roto.epub",
            epub_version="3.0",
            custom_chap1_xhtml=bad_chap,
            custom_css='body { color: #000000; background-color: #ffffff; } @font-face { src: url("../Fonts/missing.ttf"); }',
            extra_files={"OEBPS/Fonts/unused.otf": b"OTTOdummy"},
            extra_manifest_xml='<item id="u1" href="Fonts/unused.otf" media-type="font/otf"/>',
        )
        codes = _codes(audit_single_epub(str(p), self.cfg))
        self.assertIn("TXT-002", codes)  # entidades HTML4 en EPUB 3
        self.assertIn("TXT-003", codes)  # mojibake
        self.assertIn("TXT-008", codes)  # ancla interna rota
        self.assertIn("TXT-009", codes)  # <script>
        self.assertIn("TXT-010", codes)  # spam lectulandia
        self.assertIn("IMG-009", codes)  # imagen rota
        self.assertIn("CSS-001", codes)  # CSS referenciado inexistente
        self.assertIn("CSS-002", codes)  # color/background fijo modo oscuro
        self.assertIn("CSS-004", codes)  # @font-face faltante
        self.assertIn("CSS-005", codes)  # fuente huérfana

    def test_oversized_chapter_and_empty_page(self):
        big_text = "Hola mundo en español con palabras largas para superar el umbral. " * 6000
        empty_page = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Vacía</title></head><body><p>&#160;</p></body></html>"""
        p = build_valid_epub(
            self.dir / "Asimov, Isaac - Grande.epub",
            body_text=big_text,
            extra_files={"OEBPS/Text/blank.xhtml": empty_page.encode("utf-8")},
            extra_manifest_xml='<item id="blank" href="Text/blank.xhtml" media-type="application/xhtml+xml"/>',
            extra_spine_xml='<itemref idref="blank"/>',
        )
        codes = _codes(audit_single_epub(str(p), self.cfg))
        self.assertIn("TXT-004", codes)
        self.assertIn("TXT-005", codes)


if __name__ == "__main__":
    unittest.main()
