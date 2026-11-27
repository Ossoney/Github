import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from audit_modules.reporter import build_summary, export_reports
from audit_modules.runner import run_audit
from audit_modules.utils import DEFAULT_CONFIG
from tests.epub_factory import build_valid_epub


def _fingerprint(path: Path):
    st = path.stat()
    h = hashlib.sha256(path.read_bytes()).hexdigest()
    return (st.st_mtime_ns, st.st_size, h)


class TestRunnerReporterAndReadOnly(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.lib = self.root / "biblioteca"
        self.out = self.root / "reports"
        self.cache_db = self.root / "cache.sqlite"
        self.lib.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_end_to_end_readonly_cache_and_reports(self):
        b1 = build_valid_epub(self.lib / "Asimov, Isaac - Fundación [10] (r1.0).epub")
        b2 = build_valid_epub(
            self.lib / "Autor Malo - Libro Mojibake.epub",
            author="Unknown",
            description="Texto con camiÃ³n roto",
            body_text="Este segundo libro tiene una historia totalmente distinta sobre expediciones marítimas y mapas antiguos. " * 22,
        )
        before = {p: _fingerprint(p) for p in (b1, b2)}

        cfg = dict(DEFAULT_CONFIG)
        cfg["workers"] = 1

        # 1ª ejecución: analiza 2 libros y guarda caché SQLite
        res1 = run_audit(str(self.lib), cfg, cache_db_path=self.cache_db, show_progress=False)
        self.assertEqual(res1["meta"]["total_files"], 2)
        self.assertEqual(res1["meta"]["newly_audited"], 2)
        self.assertEqual(res1["meta"]["cached_hits"], 0)

        # 2ª ejecución: 100% aciertos en caché
        res2 = run_audit(str(self.lib), cfg, cache_db_path=self.cache_db, show_progress=False)
        self.assertEqual(res2["meta"]["cached_hits"], 2)
        self.assertEqual(res2["meta"]["newly_audited"], 0)

        # Exportar todos los formatos
        summary = build_summary(res2)
        generated = export_reports(res2, summary, self.out, formats=["html", "csv", "json"])
        for key in ("html", "json", "csv_rules", "csv_books", "csv_detail", "csv_dupes"):
            self.assertIn(key, generated)
            self.assertTrue(generated[key].exists() and generated[key].stat().st_size > 0)

        # Validar JSON parseable
        parsed = json.loads(generated["json"].read_text(encoding="utf-8"))
        self.assertEqual(parsed["summary"]["total_books"], 2)
        self.assertEqual(parsed["summary"]["books_clean"], 1)
        self.assertEqual(parsed["summary"]["books_with_issues"], 1)

        # GARANTÍA CRÍTICA: originales 100% intactos (mismo mtime, tamaño y SHA-256)
        after = {p: _fingerprint(p) for p in (b1, b2)}
        self.assertEqual(before, after, "¡Los archivos EPUB originales nunca deben modificarse!")


if __name__ == "__main__":
    unittest.main()
