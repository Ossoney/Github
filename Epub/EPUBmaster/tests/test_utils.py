import os
import stat
import unittest
import tempfile
import shutil
from pathlib import Path
from epub_modules.utils import (
    load_config, save_config, find_epub_files,
    MetadataCache, DEFAULT_CONFIG, safe_replace
)

class TestUtils(unittest.TestCase):
    def setUp(self):
        self.test_dir = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_find_epub_files_non_recursive(self):
        (self.test_dir / "libro1.epub").write_text("dummy")
        (self.test_dir / "libro2.epub").write_text("dummy")
        (self.test_dir / "otro.txt").write_text("dummy")
        sub = self.test_dir / "sub"
        sub.mkdir()
        (sub / "libro3.epub").write_text("dummy")

        epubs = find_epub_files(self.test_dir, recursive=False)
        names = [f.name for f in epubs]
        self.assertIn("libro1.epub", names)
        self.assertIn("libro2.epub", names)
        self.assertNotIn("libro3.epub", names)
        self.assertNotIn("otro.txt", names)

    def test_find_epub_files_recursive(self):
        (self.test_dir / "libro1.epub").write_text("dummy")
        sub = self.test_dir / "sub"
        sub.mkdir()
        (sub / "libro3.epub").write_text("dummy")

        # Carpeta excluida
        excluded = self.test_dir / "ORIGINAL"
        excluded.mkdir()
        (excluded / "backup.epub").write_text("dummy")

        epubs = find_epub_files(self.test_dir, recursive=True)
        names = [f.name for f in epubs]
        self.assertIn("libro1.epub", names)
        self.assertIn("libro3.epub", names)
        self.assertNotIn("backup.epub", names)

    def test_metadata_cache(self):
        cache = MetadataCache()
        dummy_file = self.test_dir / "prueba.epub"
        dummy_file.write_text("contenido")

        cache.set(dummy_file, "Mi Titulo", "Mi Autor")
        title, author = cache.get(dummy_file)
        self.assertEqual(title, "Mi Titulo")
        self.assertEqual(author, "Mi Autor")

    def test_safe_replace_readonly_target(self):
        dst = self.test_dir / "readonly_target.epub"
        dst.write_text("original content")
        # Establecer atributo readonly como ocurre en colecciones descargadas
        os.chmod(dst, stat.S_IREAD)

        src = self.test_dir / "temp_source.opt"
        src.write_text("optimized content")

        safe_replace(src, dst)
        self.assertEqual(dst.read_text(), "optimized content")
        self.assertFalse(src.exists())

if __name__ == '__main__':
    unittest.main()
