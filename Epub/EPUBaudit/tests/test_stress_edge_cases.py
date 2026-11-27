import hashlib
import tempfile
import unittest
import zipfile
from pathlib import Path

from audit_modules.epub_checks import audit_single_epub
from audit_modules.runner import run_audit
from audit_modules.utils import load_config
from norm_modules.fix_library import build_normalized_filename
from norm_modules.runner import run_normalization
from norm_modules.safe_io import restore_from_original_folder
from norm_modules.verifier import verify_normalized_epub
from tests.epub_factory import SPANISH_TEXT_BLOCK, build_valid_epub


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


class TestStressAndEdgeCases(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.lib = self.root / "lib"
        self.lib.mkdir()
        self.cfg = load_config()
        self.cfg["workers"] = 1

    def tearDown(self):
        self.tmp.cleanup()

    def test_corrupt_files_and_mixed_garbage_never_crash_batch(self):
        # Mezcla de archivos corruptos/disfrazados + libros válidos
        p_empty = self.lib / "00_vacio.epub"
        p_empty.write_bytes(b"")

        p_pdf = self.lib / "01_disfrazado_pdf.epub"
        p_pdf.write_bytes(b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n")

        p_rar = self.lib / "02_disfrazado_rar.epub"
        p_rar.write_bytes(b"Rar!\x1a\x07\x00" + b"\x00" * 64)

        p_trunc = self.lib / "03_zip_truncado.epub"
        p_trunc.write_bytes(b"PK\x03\x04\x14\x00\x00\x00\x08\x00truncated_garbage")

        p_valid = build_valid_epub(
            self.lib / "Asimov, Isaac - Fundacion [100] (r1.0).epub",
            title="Fundación",
            author="Isaac Asimov",
            file_as="Asimov, Isaac",
            subjects=["Science Fiction, Fiction"],
            extra_files={"Thumbs.db": b"junk"},
        )

        # 1. Auditoría completa sin caer
        cfg_nocache = dict(self.cfg)
        cfg_nocache["enable_cache"] = False
        audit_res = run_audit(
            str(self.lib),
            cfg_nocache,
            show_progress=False,
        )
        self.assertEqual(audit_res["meta"]["total_files"], 5)

        # 2. Normalización completa sin caer; los corruptos intactos, el válido reparado
        norm_res = run_normalization(
            str(self.lib),
            self.cfg,
            levels=[1, 2, 3, 4],
            dry_run=False,
            show_progress=False,
        )
        statuses = {Path(e["original_path"]).name: e["status"] for e in norm_res["entries"]}
        self.assertEqual(statuses["00_vacio.epub"], "ERROR_CORRUPT")
        self.assertEqual(statuses["01_disfrazado_pdf.epub"], "ERROR_CORRUPT")
        self.assertEqual(statuses["02_disfrazado_rar.epub"], "ERROR_CORRUPT")
        self.assertEqual(statuses["03_zip_truncado.epub"], "ERROR_CORRUPT")
        self.assertEqual(statuses["Asimov, Isaac - Fundacion [100] (r1.0).epub"], "NORMALIZED")

        # Ningún corrupto fue borrado y el válido fue renombrado con tilde desde OPF
        self.assertTrue(p_empty.exists())
        self.assertTrue(p_pdf.exists())
        self.assertTrue((self.lib / "Asimov, Isaac - Fundación [100] (r1.0).epub").exists())

    def test_obfuscated_fonts_lock_unique_identifier(self):
        orig_uid = "urn:uuid:12345678-1234-1234-1234-1234567890ab"
        enc_xml = """<?xml version="1.0" encoding="UTF-8"?>
<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"
            xmlns:enc="http://www.w3.org/2001/04/xmlenc#">
  <enc:EncryptedData>
    <enc:EncryptionMethod Algorithm="http://www.idpf.org/2008/embedding"/>
    <enc:CipherData><enc:CipherReference URI="OEBPS/Fonts/test.ttf"/></enc:CipherData>
  </enc:EncryptedData>
</encryption>"""
        p = build_valid_epub(
            self.lib / "Autor, Prueba - Libro Con Fuente Ofuscada.epub",
            language="",  # provocar cambio en L2
            subjects=["Science Fiction, Fantasy"],
            extra_files={
                "META-INF/encryption.xml": enc_xml.encode("utf-8"),
                "OEBPS/Fonts/test.ttf": b"\x00\x01\x00\x00" + b"A" * 1024,
                "Thumbs.db": b"junk",
            },
            extra_manifest_xml='<item id="f1" href="Fonts/test.ttf" media-type="font/ttf"/>',
        )

        res = run_normalization(str(self.lib), self.cfg, levels=[1, 2, 3], dry_run=False, show_progress=False)
        self.assertEqual(res["entries"][0]["status"], "NORMALIZED")

        with zipfile.ZipFile(p, "r") as zf:
            names = set(zf.namelist())
            self.assertIn("META-INF/encryption.xml", names)
            self.assertNotIn("Thumbs.db", names)
            opf_txt = zf.read("OEBPS/content.opf").decode("utf-8")
            self.assertIn(orig_uid, opf_txt)

    def test_real_drm_epub_is_strictly_skipped(self):
        drm_xml = """<?xml version="1.0" encoding="UTF-8"?>
<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"
            xmlns:enc="http://www.w3.org/2001/04/xmlenc#">
  <enc:EncryptedData>
    <enc:EncryptionMethod Algorithm="http://www.w3.org/2001/04/xmlenc#aes128-cbc"/>
    <enc:CipherData><enc:CipherReference URI="OEBPS/Text/chap1.xhtml"/></enc:CipherData>
  </enc:EncryptedData>
</encryption>"""
        p = build_valid_epub(
            self.lib / "drm_libro_sin_formato.epub",
            extra_files={
                "META-INF/encryption.xml": drm_xml.encode("utf-8"),
                "META-INF/rights.xml": b"<rights/>",
            },
        )
        orig_hash = _sha256(p)
        res = run_normalization(str(self.lib), self.cfg, levels=[1, 2, 3, 4], dry_run=False, show_progress=False)
        self.assertEqual(res["entries"][0]["status"], "SKIPPED_DRM")
        self.assertTrue(p.exists())
        self.assertEqual(_sha256(p), orig_hash)

    def test_anti_regression_verifier_blocks_regressions(self):
        p_good = build_valid_epub(
            self.lib / "Asimov, Isaac - Bueno.epub",
            custom_chap1_xhtml=(
                '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml">'
                f"<body><h1>Cap 1</h1><p>{SPANISH_TEXT_BLOCK}</p><p>{SPANISH_TEXT_BLOCK}</p>"
                f"<p>{SPANISH_TEXT_BLOCK}</p></body></html>"
            ),
        )
        pre_audit = audit_single_epub(str(p_good), self.cfg)

        # 1. Candidato corrupto (CRÍTICO nuevo) -> rechazado
        p_corrupt = self.root / "corrupt.epub"
        p_corrupt.write_bytes(b"not a zip")
        ok1, reason1, _ = verify_normalized_epub(pre_audit, p_corrupt, self.cfg)
        self.assertFalse(ok1)
        self.assertIn("CRÍTICA", reason1)

        # 2. Candidato que pierde >50% del texto sin resolver TXT-011 -> rechazado
        p_short = build_valid_epub(
            self.root / "short.epub",
            custom_chap1_xhtml=(
                '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml">'
                "<body><p>Texto muy corto truncado.</p></body></html>"
            ),
        )
        ok2, reason2, _ = verify_normalized_epub(pre_audit, p_short, self.cfg)
        self.assertFalse(ok2)
        self.assertIn("Pérdida inesperada de texto", reason2)

        # 3. Candidato donde sí se eliminó TXT-011 -> aceptado
        pre_with_dup = dict(pre_audit)
        pre_with_dup["issues"] = list(pre_audit["issues"]) + [{"code": "TXT-011", "detail": "cap dup"}]
        ok3, _, _ = verify_normalized_epub(pre_with_dup, p_short, self.cfg)
        self.assertTrue(ok3)

    def test_cumulative_multi_run_journal_and_restore(self):
        p1 = build_valid_epub(
            self.lib / "1. Isaac Asimov - Fundacion.epub",
            title="Fundación",
            author="Isaac Asimov",
            file_as="Asimov, Isaac",
            subjects=["Science Fiction, Fiction"],
            extra_files={"Thumbs.db": b"junk"},
        )
        p2 = build_valid_epub(
            self.lib / "Herbert, Frank - Dune.epub",
            title="Dune",
            author="Frank Herbert",
            file_as="Herbert, Frank",
            custom_chap1_xhtml=(
                '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml">'
                "<body><h1>Arrakis</h1><p>En el planeta desértico Arrakis la especia melange "
                "permite a los navegantes de la Cofradía doblar el espacio interestelar con precisión.</p></body></html>"
            ),
        )
        snap_before = {p.name: _sha256(p) for p in self.lib.glob("*.epub")}

        # Ejecución 1: solo L1-L3 (modifica p1 in-place, guarda original en ORIGINAL/)
        run_normalization(str(self.lib), self.cfg, levels=[1, 2, 3], dry_run=False, show_progress=False)
        self.assertTrue((self.lib / "ORIGINAL" / "norm_journal.json").is_file())

        # Ejecución 2: solo L4 (renombra p1 -> 'Asimov, Isaac - Fundación.epub')
        run_normalization(str(self.lib), self.cfg, levels=[4], dry_run=False, show_progress=False)
        self.assertTrue((self.lib / "Asimov, Isaac - Fundación.epub").exists())
        self.assertFalse(p1.exists())

        # Ejecución 3: dry-run (NO debe corromper ORIGINAL/norm_journal.json)
        run_normalization(str(self.lib), self.cfg, levels=[1, 2, 3, 4], dry_run=True, show_progress=False)

        # Restaurar SIN pasar journal_path -> debe auto-leer ORIGINAL/norm_journal.json acumulativo!
        r_res = restore_from_original_folder(self.lib)
        self.assertEqual(len(r_res["errors"]), 0)
        self.assertFalse((self.lib / "ORIGINAL").exists())
        snap_after = {p.name: _sha256(p) for p in self.lib.glob("*.epub")}
        self.assertEqual(snap_after, snap_before)

    def test_mirror_mode_preserves_source_readonly(self):
        sub = self.lib / "SciFi"
        sub.mkdir()
        p = build_valid_epub(
            sub / "Isaac Asimov - Fundacion.epub",
            title="Fundación",
            author="Isaac Asimov",
            file_as="Asimov, Isaac",
            subjects=["Science Fiction, Classic"],
        )
        orig_hash = _sha256(p)
        mirror_dir = self.root / "mirror_out"

        res = run_normalization(
            str(self.lib),
            self.cfg,
            levels=[1, 2, 3, 4],
            mode="mirror",
            out_dir=str(mirror_dir),
            dry_run=False,
            show_progress=False,
        )
        # Origen 100% intacto, sin ORIGINAL/
        self.assertFalse((self.lib / "ORIGINAL").exists())
        self.assertTrue(p.exists())
        self.assertEqual(_sha256(p), orig_hash)

        # Espejo normalizado respetando subcarpeta
        mirrored_file = mirror_dir / "SciFi" / "Asimov, Isaac - Fundación.epub"
        self.assertTrue(mirrored_file.exists())
        self.assertEqual(res["delta"]["renamed_count"], 1)

    def test_windows_long_path_special_chars_and_initial_dots(self):
        # 1. Iniciales de autor con punto preservadas
        fn1 = build_normalized_filename(
            self.lib / "Simak, Clifford D. - Estación de tránsito_X4p.epub",
            {"authors": ["Clifford D. Simak"], "file_as": "Simak, Clifford D.", "title": "Estación de tránsito"},
            self.cfg,
        )
        self.assertEqual(fn1, "Simak, Clifford D. - Estación de tránsito_X4p.epub")

        fn2 = build_normalized_filename(
            self.lib / "Tolkien, J. R. R. - El Hobbit.epub",
            {"authors": ["J. R. R. Tolkien"], "file_as": "Tolkien, J. R. R.", "title": "El Hobbit"},
            self.cfg,
        )
        self.assertEqual(fn2, "Tolkien, J. R. R. - El Hobbit.epub")

        fn3 = build_normalized_filename(
            self.lib / "O'Donnell, Kevin Jr. - Relato.epub",
            {"authors": ["Kevin O'Donnell Jr."], "file_as": "O'Donnell, Kevin Jr.", "title": "Relato"},
            self.cfg,
        )
        self.assertEqual(fn3, "O'Donnell, Kevin Jr. - Relato.epub")

        # 2. Caracteres ilegales Windows, ¿ huérfano y etiquetas duplicadas
        fn4 = build_normalized_filename(
            self.lib / "Dick, Philip K. - Sueñan.epub",
            {
                "authors": ["Philip K. Dick"],
                "file_as": "Dick, Philip K.",
                "title": '¿Sueñan los androides: con "ovejas" eléctricas? (trad. X) (trad. X)',
            },
            self.cfg,
        )
        self.assertNotIn("¿", fn4)
        self.assertNotIn("?", fn4)
        self.assertNotIn(":", fn4)
        self.assertEqual(fn4.count("(trad. X)"), 1)
        self.assertTrue(fn4.startswith("Dick, Philip K. - "))

        # 3. Ruta Windows > 255 caracteres truncada manteniendo [ID] y _X4p
        deep_dir = self.lib / ("subcarpeta_larga_" * 4)
        deep_dir.mkdir(parents=True, exist_ok=True)
        very_long_title = "Una historia extraordinariamente larga sobre civilizaciones galácticas " * 4
        fn_long = build_normalized_filename(
            deep_dir / "Asimov, Isaac - Largo [98765] (r1.2)_X4p.epub",
            {"authors": ["Isaac Asimov"], "file_as": "Asimov, Isaac", "title": very_long_title},
            self.cfg,
        )
        full_len = len(str(deep_dir / fn_long))
        self.assertLessEqual(full_len, 255)
        self.assertIn("[98765]", fn_long)
        self.assertTrue(fn_long.endswith("_X4p.epub"))

    def test_deduplication_safety_preserves_translations_and_volumes(self):
        # 1. Duplicado exacto SHA-256
        p_orig = build_valid_epub(self.lib / "Asimov, Isaac - Fundación [100] (r1.0).epub")
        p_copy = self.lib / "Asimov, Isaac - Fundación copia [100] (r1.0).epub"
        p_copy.write_bytes(p_orig.read_bytes())

        # 2. Mismo ID ePubLibre con revisión más nueva (r1.4 jugaor > r1.0)
        p_old = build_valid_epub(
            self.lib / "Herbert, Frank - Dune [200] (r1.0).epub",
            title="Dune",
            author="Frank Herbert",
            file_as="Herbert, Frank",
            custom_chap1_xhtml=(
                '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml">'
                "<body><p>Capítulo primero en Caladan antes del viaje hacia Arrakis.</p></body></html>"
            ),
        )
        p_new = build_valid_epub(
            self.lib / "Herbert, Frank - Dune [200] (r1.4 jugaor).epub",
            title="Dune",
            author="Frank Herbert",
            file_as="Herbert, Frank",
            custom_chap1_xhtml=(
                '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml">'
                "<body><p>Capítulo primero revisado en Caladan antes del viaje hacia Arrakis.</p></body></html>"
            ),
        )

        # 3. Distintas traducciones y distintos volúmenes -> JAMÁS mover
        p_t1 = build_valid_epub(
            self.lib / "Tolkien, J. R. R. - El Hobbit (trad. Manuel Figueroa).epub",
            title="El Hobbit (trad. Manuel Figueroa)",
            author="J. R. R. Tolkien",
            file_as="Tolkien, J. R. R.",
            custom_chap1_xhtml=(
                '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml">'
                "<body><p>En un agujero en el suelo vivía un hobbit llamado Bilbo Bolsón.</p></body></html>"
            ),
        )
        p_t2 = build_valid_epub(
            self.lib / "Tolkien, J. R. R. - El Hobbit (trad. Luis Domènech).epub",
            title="El Hobbit (trad. Luis Domènech)",
            author="J. R. R. Tolkien",
            file_as="Tolkien, J. R. R.",
            custom_chap1_xhtml=(
                '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml">'
                "<body><p>Dentro de una madriguera subterránea habitaba un hobbit acomodado.</p></body></html>"
            ),
        )
        p_v1 = build_valid_epub(
            self.lib / "Asimov, Isaac - Cuentos Vol. 1.epub",
            title="Cuentos Vol. 1",
            author="Isaac Asimov",
            file_as="Asimov, Isaac",
            custom_chap1_xhtml=(
                '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml">'
                "<body><p>Primer volumen de relatos robóticos clásicos del maestro.</p></body></html>"
            ),
        )
        p_v2 = build_valid_epub(
            self.lib / "Asimov, Isaac - Cuentos Vol. 2.epub",
            title="Cuentos Vol. 2",
            author="Isaac Asimov",
            file_as="Asimov, Isaac",
            custom_chap1_xhtml=(
                '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml">'
                "<body><p>Segundo volumen de relatos robóticos con historias inéditas.</p></body></html>"
            ),
        )

        res = run_normalization(str(self.lib), self.cfg, levels=[4], dry_run=False, show_progress=False)
        dupes_dir = self.lib / "POSIBLES_DUPLICADOS"
        self.assertTrue(dupes_dir.exists())
        # La revisión vieja [200] (r1.0) fue movida y la nueva (r1.4 jugaor) se conserva
        self.assertTrue(p_new.exists())
        self.assertFalse(p_old.exists())
        self.assertTrue((dupes_dir / p_old.name).exists())
        # Traducciones y volúmenes intactos en raíz
        self.assertTrue(p_t1.exists())
        self.assertTrue(p_t2.exists())
        self.assertTrue(p_v1.exists())
        self.assertTrue(p_v2.exists())
        self.assertGreaterEqual(res["delta"]["duplicates_moved_count"], 2)

    def test_fixed_layout_guard_skips_split_and_darkmode_css(self):
        big_p = "<p>Párrafo ilustrado de maquetación fija con contenido abundante para superar el umbral.</p>\n" * 4500
        big_xhtml = f'<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml"><body>{big_p}</body></html>'
        dark_css = "body { color: #000000; background-color: #ffffff; }"
        p = build_valid_epub(
            self.lib / "Autor, Comic - Album Fijo.epub",
            title="Álbum Fijo",
            author="Comic Autor",
            file_as="Autor, Comic",
            epub_version="3.0",
            extra_meta_xml='<meta property="rendition:layout">pre-paginated</meta>',
            custom_chap1_xhtml=big_xhtml,
            custom_css=dark_css,
        )

        run_normalization(str(self.lib), self.cfg, levels=[1, 2, 3], dry_run=False, show_progress=False)
        with zipfile.ZipFile(p, "r") as zf:
            names = zf.namelist()
            # No se dividió chap1.xhtml en chap1_part2.xhtml
            self.assertFalse(any("_part" in n for n in names))
            # CSS de maquetación fija intacto
            self.assertEqual(zf.read("OEBPS/Styles/style.css").decode("utf-8"), dark_css)

    def test_parallel_batch_and_sqlite_cache_hit(self):
        for i in range(24):
            build_valid_epub(
                self.lib / f"Autor{i:02d}, Nombre - Obra Numero {i:02d}.epub",
                title=f"Obra Número {i:02d}",
                author=f"Nombre Autor{i:02d}",
                file_as=f"Autor{i:02d}, Nombre",
                custom_chap1_xhtml=(
                    '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml">'
                    f"<body><h1>Obra {i}</h1><p>Texto único exclusivo del libro número {i} para pruebas "
                    f"de paralelismo y caché incremental SQLite sin falsos duplicados.</p></body></html>"
                ),
            )
        cache_db = self.root / "bench_cache.sqlite"
        cfg_par = dict(self.cfg)
        cfg_par["workers"] = 4
        cfg_par["enable_cache"] = True

        r_cold = run_audit(str(self.lib), cfg_par, cache_db_path=cache_db, show_progress=False)
        self.assertEqual(r_cold["meta"]["total_files"], 24)
        self.assertEqual(r_cold["meta"]["cached_hits"], 0)

        r_warm = run_audit(str(self.lib), cfg_par, cache_db_path=cache_db, show_progress=False)
        self.assertEqual(r_warm["meta"]["total_files"], 24)
        self.assertEqual(r_warm["meta"]["cached_hits"], 24)

    def test_reversed_filename_with_correct_opf_is_never_corrupted_and_is_idempotent(self):
        # Regresión real: archivo 'Título - Nombre Apellido' (sin coma) con OPF ya correcto
        # + género 'Humor' en español -> jamás invertir OPF y 2ª pasada = 0 cambios (100% idempotente)
        p = build_valid_epub(
            self.lib / "[ 67] La Autopista de la Eternidad - Clifford D. Simak_X4p.epub",
            title="La Autopista de la Eternidad",
            author="Clifford D. Simak",
            file_as="Simak, Clifford D.",
            subjects=["Ciencia ficción", "Humor"],
        )
        res1 = run_normalization(str(self.lib), self.cfg, levels=[1, 2, 3, 4], dry_run=False, show_progress=False)
        expected = self.lib / "Simak, Clifford D. - La Autopista de la Eternidad_X4p.epub"
        self.assertTrue(expected.exists(), f"Esperado {expected.name}, archivos={list(self.lib.glob('*.epub'))}")
        post = audit_single_epub(str(expected), self.cfg)
        self.assertEqual(post["meta"]["title"], "La Autopista de la Eternidad")
        self.assertEqual(post["meta"]["authors"], ["Clifford D. Simak"])

        # 2ª pasada: 100% idempotente (0 normalizaciones, 0 renombrados)
        res2 = run_normalization(str(self.lib), self.cfg, levels=[1, 2, 3, 4], dry_run=True, show_progress=False)
        self.assertEqual(res2["delta"]["normalized_count"], 0)
        self.assertEqual(res2["delta"]["renamed_count"], 0)


if __name__ == "__main__":
    unittest.main()
