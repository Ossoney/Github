import tempfile
import unittest
import zipfile
from pathlib import Path

from epub_modules.audit_bridge import (
    AUDIT_AVAILABLE,
    AuditNormModule,
    detect_real_epub_language,
    export_dupes_html_reviewer,
    is_protected_drm_or_fixed_layout,
)
from epub_modules.renamer import RenamerModule


class TestAuditBridgeIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_audit_bridge_available(self):
        self.assertTrue(AUDIT_AVAILABLE)
        mod = AuditNormModule()
        self.assertTrue(mod.is_available())

    def test_is_protected_drm_and_fixed_layout(self):
        p_fix = self.root / "fixed.epub"
        with zipfile.ZipFile(p_fix, "w") as zf:
            zf.writestr("OEBPS/content.opf", '<package><metadata><meta property="rendition:layout">pre-paginated</meta></metadata></package>')
        has_drm, is_fixed = is_protected_drm_or_fixed_layout(p_fix)
        self.assertFalse(has_drm)
        self.assertTrue(is_fixed)

        p_drm = self.root / "drm.epub"
        with zipfile.ZipFile(p_drm, "w") as zf:
            zf.writestr("META-INF/rights.xml", "<rights/>")
        has_drm2, is_fixed2 = is_protected_drm_or_fixed_layout(p_drm)
        self.assertTrue(has_drm2)
        self.assertFalse(is_fixed2)

    def test_export_dupes_html_reviewer(self):
        f1 = self.root / "Asimov, Isaac - Fundación (r1.0).epub"
        f2 = self.root / "Asimov, Isaac - Fundación (r1.2).epub"
        f1.write_bytes(b"a" * 2048)
        f2.write_bytes(b"b" * 3072)
        groups = [[
            {"file": f1, "author_display": "Asimov, Isaac", "precheck": True},
            {"file": f2, "author_display": "Asimov, Isaac", "is_keeper": True},
        ]]
        out_html = export_dupes_html_reviewer(groups, self.root)
        self.assertTrue(out_html.is_file())
        txt = out_html.read_text(encoding="utf-8")
        self.assertIn("Fundación (r1.0).epub", txt)
        self.assertIn("mover_duplicados_seleccionados.ps1", txt)

    def test_renamer_orphan_punctuation_and_long_path(self):
        r = RenamerModule()
        name = r._construct_new_name("Philip K. Dick", "¿Sueñan los androides con ovejas eléctricas?", "")
        self.assertNotIn("¿", name)
        long_title = "Una historia extraordinariamente larga sobre civilizaciones galácticas " * 6
        long_name = r._construct_new_name("Isaac Asimov", long_title, "")
        self.assertLessEqual(len(long_name), 212)

    def test_run_audit_bridge_end_to_end(self):
        p_ok = self.root / "Asimov, Isaac - Prueba.epub"
        with zipfile.ZipFile(p_ok, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
            zf.writestr(
                "META-INF/container.xml",
                '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
            )
            zf.writestr(
                "OEBPS/content.opf",
                '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
                '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Prueba</dc:title>'
                '<dc:creator>Isaac Asimov</dc:creator><dc:language>es</dc:language></metadata>'
                '<manifest/><spine/></package>',
            )
        mod = AuditNormModule()
        out = mod.run_audit(str(self.root), profile="fast", recursive=False)
        self.assertIsNotNone(out)
        self.assertEqual(out["summary"]["total_books"], 1)


if __name__ == "__main__":
    unittest.main()
