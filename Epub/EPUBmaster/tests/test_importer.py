import random
import shutil
import tempfile
import unittest
import zipfile
from io import BytesIO
from pathlib import Path
from PIL import Image

from epub_modules.catalog import CatalogModule
from epub_modules.importer import BatchImporterModule


def _build_epub(path: Path, title: str, author: str, lang: str = "es", extra_files=None, manifest_extra: str = "") -> None:
    container = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>'
        '</container>'
    )
    opf = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="uid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f'<dc:title>{title}</dc:title>'
        f'<dc:creator>{author}</dc:creator>'
        f'<dc:language>{lang}</dc:language>'
        '<dc:identifier id="uid">urn:uuid:11111111-2222-3333-4444-555555555555</dc:identifier>'
        '</metadata>'
        '<manifest>'
        '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
        '<item id="ch1" href="Text/ch1.xhtml" media-type="application/xhtml+xml"/>'
        f'{manifest_extra}'
        '</manifest>'
        '<spine toc="ncx"><itemref idref="ch1"/></spine>'
        '</package>'
    )
    ncx = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
        '<head><meta name="dtb:uid" content="urn:uuid:11111111-2222-3333-4444-555555555555"/></head>'
        f'<docTitle><text>{title}</text></docTitle>'
        '<navMap><navPoint id="n1" playOrder="1"><navLabel><text>Cap 1</text></navLabel><content src="Text/ch1.xhtml"/></navPoint></navMap>'
        '</ncx>'
    )
    body_txt = (
        "El libro narra una historia fascinante en español sobre el universo y la memoria. " * 20
        if lang == "es"
        else "This book tells an English story about the universe and memory across the stars. " * 20
    )
    ch1 = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Cap 1</title></head>'
        f'<body><h1>Capítulo 1</h1><p>{body_txt}</p></body></html>'
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("OEBPS/content.opf", opf)
        zf.writestr("OEBPS/toc.ncx", ncx)
        zf.writestr("OEBPS/Text/ch1.xhtml", ch1)
        for k, v in (extra_files or {}).items():
            zf.writestr(k, v)


class TestBatchImporter(unittest.TestCase):
    def test_rejects_same_or_nested_folders(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub = root / "sub"
            sub.mkdir()
            imp = BatchImporterModule()
            self.assertFalse(imp.run(root, root)["ok"])
            self.assertFalse(imp.run(sub, root)["ok"])
            self.assertFalse(imp.run(root, sub)["ok"])

    def test_full_end_to_end_import_pipeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target = base / "Biblioteca"
            source = base / "Nuevos"
            target.mkdir()
            source.mkdir()

            # 1. Libros existentes en biblioteca principal
            _build_epub(target / "Asimov, Isaac - Fundación (r1.0).epub", "Fundación", "Isaac Asimov")
            _build_epub(target / "Asimov, Isaac - Yo, robot.epub", "Yo, robot", "Isaac Asimov")
            CatalogModule().sync(target, recursive=False, show_progress=False)

            # 2. Lote nuevo en source:
            #    a) Revisión más nueva (r1.2) de Fundación -> debe entrar y mover (r1.0) a POSIBLES_DUPLICADOS/
            _build_epub(source / "Asimov, Isaac - Fundación (r1.2).epub", "Fundación", "Isaac Asimov")
            #    b) Libro nuevo con PNG RGBA pesado -> debe optimizarse e incorporarse al catálogo
            rng = random.Random(11)
            img = Image.new("RGBA", (320, 320))
            px = img.load()
            for y in range(320):
                for x in range(320):
                    px[x, y] = ((x * 3 + rng.randint(0, 20)) % 256, (y * 2 + rng.randint(0, 20)) % 256, 120, 180 if (x + y) % 4 == 0 else 255)
            buf = BytesIO()
            img.save(buf, format="PNG", compress_level=6)
            _build_epub(
                source / "Cortázar, Julio - Bestiario.epub",
                "Bestiario",
                "Julio Cortázar",
                extra_files={"OEBPS/Images/fig.png": buf.getvalue()},
                manifest_extra='<item id="img1" href="Images/fig.png" media-type="image/png"/>',
            )
            #    c) Duplicado exacto de Yo, robot -> debe apartarse a source/YA_EXISTENTES/ sin sobrescribir
            shutil.copy2(target / "Asimov, Isaac - Yo, robot.epub", source / "Asimov, Isaac - Yo, robot.epub")

            res = BatchImporterModule().run(
                source,
                target,
                dry_run=False,
                recursive_source=True,
                recursive_target=False,
                no_backup=True,
                enrich_online=False,
                open_reviewer=False,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["imported"], 2)
            self.assertEqual(res["exact_dupes"], 1)
            self.assertEqual(res["auto_resolved_dupes"], 1)
            self.assertTrue((target / "Cortázar, Julio - Bestiario.epub").is_file())
            self.assertTrue((target / "Asimov, Isaac - Fundación (r1.2).epub").is_file())
            self.assertTrue((source / "2_REVISIONES_ANTERIORES" / "Asimov, Isaac - Fundación (r1.0).epub").is_file())
            self.assertTrue((source / "1_YA_EXISTENTES" / "Asimov, Isaac - Yo, robot.epub").is_file())
            self.assertFalse((target / "POSIBLES_DUPLICADOS").exists())

            # Verificar que el catálogo SQLite se actualizó incrementalmente
            hits, _ = CatalogModule().search(target, "cortazar bestiario")
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["title"], "Bestiario")


if __name__ == "__main__":
    unittest.main()
