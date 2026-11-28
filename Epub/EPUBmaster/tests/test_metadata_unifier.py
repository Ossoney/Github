import tempfile
import unittest
import zipfile
from pathlib import Path

from epub_modules.catalog import CatalogModule
from epub_modules.metadata_unifier import MetadataUnifierModule, _patch_opf_bytes


def _make_epub(path: Path, title: str, author: str, subjects, series: str = "", date_str: str = "", lang: str = "es", with_file_as: bool = False) -> None:
    container = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>'
        '</container>'
    )
    fa = ' opf:file-as="Asimov, Isaac"' if with_file_as else ""
    subj_xml = "".join(f"<dc:subject>{s}</dc:subject>" for s in subjects)
    ser_xml = f'<meta name="calibre:series" content="{series}"/>' if series else ""
    date_xml = f"<dc:date>{date_str}</dc:date>" if date_str else ""
    opf = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">'
        f'<dc:title>{title}</dc:title>'
        f'<dc:creator{fa}>{author}</dc:creator>'
        f'<dc:language>{lang}</dc:language>'
        f'{subj_xml}{ser_xml}{date_xml}'
        '</metadata><manifest><item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/></manifest>'
        '<spine><itemref idref="c1"/></spine></package>'
    )
    ch1 = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>'
        + (
            "En aquel tiempo los habitantes de la ciudad sabían que el destino del imperio dependía "
            "de las decisiones que tomaran con valentía para proteger a sus familias y preservar el "
            "conocimiento de los antiguos libros por generaciones enteras. " * 12
        )
        + '</p></body></html>'
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("OEBPS/content.opf", opf)
        zf.writestr("OEBPS/ch1.xhtml", ch1)


class TestMetadataUnifier(unittest.TestCase):
    def test_patch_opf_unifies_genres_series_file_as_date_and_lang(self):
        opf = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">'
            '<dc:title>Fundación</dc:title>'
            '<dc:creator>Isaac Asimov</dc:creator>'
            '<dc:language>en</dc:language>'
            '<dc:date>0101-01-01</dc:date>'
            '<dc:subject>Ciencia-Ficción</dc:subject>'
            '<dc:subject>Sci-Fi</dc:subject>'
            '<dc:subject>spanish</dc:subject>'
            '<dc:subject>Thriller</dc:subject>'
            '<meta name="calibre:series" content="Bolsilibros: Servicio Secreto"/>'
            '</metadata><manifest/><spine/></package>'
        ).encode("utf-8")

        new_opf, changes = _patch_opf_bytes(
            opf,
            filename="Asimov, Isaac - Fundación.epub",
            subject_map={},
            series_map={"bolsilibrosserviciosecreto": "Bolsilibros - Servicio Secreto"},
            fix_file_as=True,
            fix_bad_dates=True,
            forced_lang="es",
        )
        txt = new_opf.decode("utf-8")
        self.assertIn("<dc:subject>Ciencia ficción</dc:subject>", txt)
        self.assertEqual(txt.count("<dc:subject>Ciencia ficción</dc:subject>"), 1)
        self.assertIn("<dc:subject>Intriga</dc:subject>", txt)
        self.assertNotIn("spanish", txt)
        self.assertIn('content="Bolsilibros - Servicio Secreto"', txt)
        self.assertIn('opf:file-as="Asimov, Isaac"', txt)
        self.assertNotIn("0101-01-01", txt)
        self.assertIn("<dc:language>es</dc:language>", txt)
        self.assertGreaterEqual(len(changes), 4)

    def test_end_to_end_with_catalog(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_epub(root / "Asimov, Isaac - Libro 1.epub", "Libro 1", "Isaac Asimov", ["Ciencia ficción"], series="Bolsilibros - Servicio Secreto", with_file_as=True)
            _make_epub(root / "Asimov, Isaac - Libro 2.epub", "Libro 2", "Isaac Asimov", ["Ciencia ficción"], series="Bolsilibros - Servicio Secreto", with_file_as=True)
            _make_epub(root / "Asimov, Isaac - Libro 3.epub", "Libro 3", "Isaac Asimov", ["Ciencia Ficción", "Ci-Fi"], series="Bolsilibros: Servicio Secreto", date_str="0101-01-01", lang="en", with_file_as=False)

            CatalogModule().sync(root, recursive=False, show_progress=False)
            res = MetadataUnifierModule().run(root, dry_run=False, recursive=False, backup_originals=False)
            self.assertEqual(res["ok"], 1)
            self.assertEqual(res["err"], 0)

            CatalogModule().sync(root, recursive=False, show_progress=False)
            hits, _ = CatalogModule().search(root, "libro 3")
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["subjects"], "Ciencia ficción")
            self.assertEqual(hits[0]["series"], "Bolsilibros - Servicio Secreto")
            self.assertEqual(hits[0]["language"], "es")


if __name__ == "__main__":
    unittest.main()
