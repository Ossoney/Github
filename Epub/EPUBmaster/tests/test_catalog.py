import tempfile
import unittest
import zipfile
from pathlib import Path
from epub_modules.catalog import CatalogModule


def _create_epub(path: Path, title: str, author: str, series: str = "", subjects: str = "Ciencia ficción", desc: str = "") -> None:
    container = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>'
        '</container>'
    )
    ser_xml = f'<meta name="calibre:series" content="{series}"/><meta name="calibre:series_index" content="1"/>' if series else ""
    subj_xml = "".join(f"<dc:subject>{s.strip()}</dc:subject>" for s in subjects.split(",") if s.strip())
    opf = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f'<dc:title>{title}</dc:title>'
        f'<dc:creator>{author}</dc:creator>'
        '<dc:language>es</dc:language>'
        f'{subj_xml}'
        f'<dc:description>{desc}</dc:description>'
        f'{ser_xml}'
        '<meta name="cover" content="cov"/>'
        '</metadata><manifest/><spine/></package>'
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("OEBPS/content.opf", opf)


class TestCatalogModule(unittest.TestCase):
    def test_incremental_sync_and_accent_insensitive_fts_search(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_epub(
                root / "Asimov, Isaac - Fundación.epub",
                title="Fundación",
                author="Isaac Asimov",
                series="Trilogía de la Fundación",
                subjects="Ciencia ficción, Clásico",
                desc="Psicohistoria y el Imperio Galáctico.",
            )
            _create_epub(
                root / "Cortázar, Julio - Rayuela.epub",
                title="Rayuela",
                author="Julio Cortázar",
                subjects="Novela, Literatura latinoamericana",
                desc="París y Buenos Aires en capítulos salteados.",
            )

            cat = CatalogModule()
            r1 = cat.sync(root, recursive=False, show_progress=False)
            self.assertEqual(r1["total"], 2)
            self.assertEqual(r1["added"], 2)
            self.assertEqual(r1["removed"], 0)

            # Segunda sincronización sin cambios: 0 nuevos, 0 actualizados
            r2 = cat.sync(root, recursive=False, show_progress=False)
            self.assertEqual(r2["added"], 0)
            self.assertEqual(r2["updated"], 0)
            self.assertEqual(r2["unchanged"], 2)

            # Búsqueda insensible a tildes sobre título y sinopsis
            hits, ms = cat.search(root, "fundacion psicohistoria")
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["title"], "Fundación")
            self.assertLess(ms, 500.0)

            hits2, _ = cat.search(root, "cortazar paris")
            self.assertEqual(len(hits2), 1)
            self.assertEqual(hits2[0]["title"], "Rayuela")

            # Borrado incremental
            (root / "Cortázar, Julio - Rayuela.epub").unlink()
            r3 = cat.sync(root, recursive=False, show_progress=False)
            self.assertEqual(r3["removed"], 1)
            self.assertEqual(r3["total"], 1)
            hits3, _ = cat.search(root, "rayuela")
            self.assertEqual(len(hits3), 0)


if __name__ == "__main__":
    unittest.main()
