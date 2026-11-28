import tempfile
import unittest
import zipfile
from io import BytesIO
from pathlib import Path
from PIL import Image, ImageDraw
from epub_modules.optimizer import (
    _optimize_image_data,
    _is_solid_color_image,
    _minify_text_data,
    _optimize_single_epub,
    OptimizerModule,
)


def _make_valid_epub(path: Path, extra_files=None, manifest_extra: str = "") -> None:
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
        '<dc:title>Libro de Prueba</dc:title>'
        '<dc:creator>Autor, Prueba</dc:creator>'
        '<dc:language>es</dc:language>'
        '<dc:identifier id="uid">urn:uuid:12345678-1234-1234-1234-1234567890ab</dc:identifier>'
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
        '<head><meta name="dtb:uid" content="urn:uuid:12345678-1234-1234-1234-1234567890ab"/></head>'
        '<docTitle><text>Libro de Prueba</text></docTitle>'
        '<navMap><navPoint id="n1" playOrder="1"><navLabel><text>Cap 1</text></navLabel><content src="Text/ch1.xhtml"/></navPoint></navMap>'
        '</ncx>'
    )
    ch1 = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Cap 1</title></head>'
        '<body><h1>Capítulo 1</h1><p>' + ('Texto de prueba en español para el optimizador. ' * 25) + '</p></body></html>'
    )
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('mimetype', 'application/epub+zip', compress_type=zipfile.ZIP_STORED)
        zf.writestr('META-INF/container.xml', container)
        zf.writestr('OEBPS/content.opf', opf)
        zf.writestr('OEBPS/toc.ncx', ncx)
        zf.writestr('OEBPS/Text/ch1.xhtml', ch1)
        for name, data in (extra_files or {}).items():
            zf.writestr(name, data)


class TestOptimizer(unittest.TestCase):
    def test_palette_image_with_transparency_no_warning(self):
        img = Image.new('RGBA', (50, 50), (255, 0, 0, 0))
        img_p = img.convert('P')
        img_p.info['transparency'] = b'\x00'

        buf = BytesIO()
        img_p.save(buf, format='PNG')
        raw_data = buf.getvalue()

        opt_data, opt_size = _optimize_image_data(raw_data, ext='.png')
        self.assertIsInstance(opt_data, bytes)
        self.assertGreater(opt_size, 0)
        self.assertTrue(opt_data.startswith(b'\x89PNG\r\n\x1a\n'))

    def test_opaque_png_never_becomes_jpeg_img007(self):
        # Regresión crítica IMG-007: un PNG opaco NUNCA debe devolverse con cabecera JPEG
        img = Image.new('RGB', (400, 400))
        draw = ImageDraw.Draw(img)
        for y in range(400):
            draw.line([(0, y), (400, y)], fill=(y % 256, (y * 2) % 256, (y * 3) % 256))
        buf = BytesIO()
        img.save(buf, format='PNG', compress_level=1)
        raw_png = buf.getvalue()

        opt_data, _ = _optimize_image_data(raw_png, ext='.png')
        self.assertTrue(opt_data.startswith(b'\x89PNG\r\n\x1a\n'), "Un .png no debe convertirse a bytes JPEG (IMG-007)")

    def test_rgba_png_quantizes_and_shrinks(self):
        # PNG RGBA texturizado con transparencia real >=50 KB debe cuantizarse manteniendo cabecera PNG
        import random
        rng = random.Random(7)
        img = Image.new('RGBA', (300, 300))
        px = img.load()
        for y in range(300):
            for x in range(300):
                base = (x // 6) * 5
                px[x, y] = (
                    (base + rng.randint(0, 18)) % 256,
                    ((y // 6) * 5 + rng.randint(0, 18)) % 256,
                    ((base + y // 4) + rng.randint(0, 18)) % 256,
                    128 if (x + y) % 5 == 0 else 255,
                )
        buf = BytesIO()
        img.save(buf, format='PNG', compress_level=6)
        raw_rgba = buf.getvalue()
        self.assertGreater(len(raw_rgba), 50 * 1024)

        opt_data, opt_sz = _optimize_image_data(raw_rgba, ext='.png')
        self.assertTrue(opt_data.startswith(b'\x89PNG\r\n\x1a\n'))
        self.assertLess(opt_sz, int(len(raw_rgba) * 0.70))

    def test_animated_gif_preserved(self):
        f1 = Image.new('P', (40, 40), 1)
        f2 = Image.new('P', (40, 40), 2)
        buf = BytesIO()
        f1.save(buf, format='GIF', save_all=True, append_images=[f2], duration=100, loop=0)
        raw_gif = buf.getvalue()
        opt_data, _ = _optimize_image_data(raw_gif, ext='.gif')
        self.assertEqual(opt_data, raw_gif)

    def test_grayscale_jpeg_stays_grayscale(self):
        img = Image.new('L', (1400, 900), 120)
        buf = BytesIO()
        img.save(buf, format='JPEG', quality=95)
        opt_data, _ = _optimize_image_data(buf.getvalue(), ext='.jpg')
        out_img = Image.open(BytesIO(opt_data))
        self.assertEqual(out_img.mode, 'L')
        self.assertEqual(out_img.size[0], 1000)

    def test_is_solid_color_image_with_transparency(self):
        img = Image.new('RGBA', (20, 20), (0, 0, 0, 0))
        img_p = img.convert('P')
        img_p.info['transparency'] = b'\x00'

        buf = BytesIO()
        img_p.save(buf, format='PNG')
        self.assertTrue(_is_solid_color_image(buf.getvalue()))

    def test_minify_html_and_preserve_pre(self):
        html = b"<html>  <!-- comentario --> \n\n <body>   <h1>Hola</h1> </body></html>"
        minified, sz = _minify_text_data(html, ext='.xhtml')
        self.assertNotIn(b"<!-- comentario -->", minified)
        self.assertLess(sz, len(html))

        pre_html = b"<html><body><pre>linea 1\n    indentado   exacto</pre></body></html>"
        pre_out, _ = _minify_text_data(pre_html, ext='.xhtml')
        self.assertIn(b"    indentado   exacto", pre_out)

    def test_min_savings_gate_skips_already_optimal_epub(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "optimo.epub"
            _make_valid_epub(p)
            orig_bytes = p.read_bytes()
            status, _, _, saved, pct, removed, err = _optimize_single_epub(
                str(p), root_dir_str=tmp, backup_originals=False, min_savings_pct=5.0, min_savings_kb=50
            )
            self.assertEqual(status, 'skip')
            self.assertEqual(saved, 0)
            self.assertEqual(removed, 0)
            self.assertIsNone(err)
            self.assertEqual(p.read_bytes(), orig_bytes)

    def test_nested_epub_removed_and_heavy_png_optimized(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "pesado.epub"
            img = Image.new('RGBA', (600, 600))
            px = img.load()
            for y in range(600):
                for x in range(600):
                    px[x, y] = (x % 256, y % 256, (x * 2 + y) % 256, 200 if x % 2 == 0 else 255)
            buf = BytesIO()
            img.save(buf, format='PNG', compress_level=6)
            _make_valid_epub(
                p,
                extra_files={
                    'OEBPS/Images/fig1.png': buf.getvalue(),
                    'OEBPS/Misc/basura.epub': b'PK\x03\x04' + b'x' * (80 * 1024),
                },
                manifest_extra=(
                    '<item id="img1" href="Images/fig1.png" media-type="image/png"/>'
                    '<item id="junk" href="Misc/basura.epub" media-type="application/epub+zip"/>'
                ),
            )
            status, _, orig_sz, saved, pct, removed, err = _optimize_single_epub(
                str(p), root_dir_str=tmp, backup_originals=False, min_savings_pct=5.0, min_savings_kb=50
            )
            self.assertEqual(status, 'ok', f"err={err}")
            self.assertGreater(pct, 25.0)
            self.assertEqual(removed, 1)
            with zipfile.ZipFile(p, 'r') as zf:
                names = set(zf.namelist())
                self.assertNotIn('OEBPS/Misc/basura.epub', names)
                self.assertIn('OEBPS/Images/fig1.png', names)
                self.assertTrue(zf.read('OEBPS/Images/fig1.png').startswith(b'\x89PNG\r\n\x1a\n'))
                self.assertNotIn('Misc/basura.epub', zf.read('OEBPS/content.opf').decode('utf-8'))

    def test_min_size_mb_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "pequeno.epub"
            _make_valid_epub(p)
            res = OptimizerModule().run(tmp, dry_run=False, backup_originals=False, min_size_mb=2.0)
            self.assertEqual(res["ok"], 0)
            self.assertEqual(res["skip"], 0)

    def test_font_subsetting_reduces_large_ttf(self):
        from epub_modules.optimizer import FONTTOOLS_AVAILABLE, _subset_large_font
        if not FONTTOOLS_AVAILABLE:
            self.skipTest("fontTools no instalado")
        win_arial = Path(r"C:\Windows\Fonts\arial.ttf")
        if not win_arial.is_file():
            self.skipTest("arial.ttf no disponible en este sistema")
        raw_font = win_arial.read_bytes()
        used = {ord(c) for c in "Hola mundo español áéíóúñÁÉÍÓÚÑ 0123456789.,;:!?()"}
        sub_font = _subset_large_font(raw_font, used)
        self.assertLess(len(sub_font), int(len(raw_font) * 0.30))


if __name__ == '__main__':
    unittest.main()
