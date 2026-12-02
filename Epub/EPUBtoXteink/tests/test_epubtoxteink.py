import io
import os
import sys
import tempfile
import unittest
import zipfile
from collections import Counter
from pathlib import Path
from PIL import Image

PROJECT_DIR = Path(__file__).resolve().parent.parent
WEB_DIR = PROJECT_DIR.parent / 'EPUBtoXteinkWeb'
sys.path.insert(0, str(PROJECT_DIR))

import EPUBtoXteink as mod  # noqa: E402


def _make_png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, 'PNG')
    return buf.getvalue()


def _make_jpg_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.convert('RGB').save(buf, 'JPEG', quality=90)
    return buf.getvalue()


def _make_bmp_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.convert('RGB').save(buf, 'BMP')
    return buf.getvalue()


def _write_epub(path: Path, files: dict):
    """Crea un EPUB válido con mimetype primero y sin compresión."""
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('mimetype', 'application/epub+zip', compress_type=zipfile.ZIP_STORED)
        if 'META-INF/container.xml' not in files:
            zf.writestr(
                'META-INF/container.xml',
                '<?xml version="1.0"?>'
                '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                '<rootfiles><rootfile full-path="OEBPS/content.opf" '
                'media-type="application/oebps-package+xml"/></rootfiles></container>'
            )
        for name, data in files.items():
            zf.writestr(name, data)


class TestEPUBtoXteink(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.app = mod.XteinkOptimizerApp(mod.TEXTS['es'])
        self.app.device_name = 'X4p'
        self.app.max_width = 480
        self.app.max_height = 800
        self.app.dry_run = False
        self.app.recursive = True
        self.app.jobs = 1
        self.app.wallpaper_opts = dict(mod.DEFAULT_WALLPAPER_OPTS)

    def tearDown(self):
        self.tmp.cleanup()

    def test_byte_accurate_multi_chunk_split(self):
        """Un capítulo > 700 KB debe dividirse en >=3 partes y TODAS (incluida parte 1) quedar < 300 KB."""
        # ~750 KB de párrafos
        paragraphs = "".join(f"<p>Párrafo {i}: " + ("texto de relleno " * 40) + "<br/>fin</p>\n" for i in range(1100))
        ch1 = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<!DOCTYPE html><html xmlns="http://www.w3.org/1999/xhtml">'
            '<head><title>Cap 1</title></head>'
            f'<body>{paragraphs}</body></html>'
        )
        opf = '''<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Split</dc:title></metadata>
  <manifest>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
    <item id="ch1" href="Text/ch1.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine toc="ncx"><itemref idref="ch1"/></spine>
</package>'''
        ncx = '''<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <navMap>
    <navPoint id="np1" playOrder="1"><navLabel><text>Capítulo 1</text></navLabel><content src="Text/ch1.xhtml"/></navPoint>
  </navMap>
</ncx>'''
        nav = '''<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html><html xmlns="http://www.w3.org/1999/xhtml">
<head><title>TOC</title></head>
<body><nav epub:type="toc"><ol><li><a href="Text/ch1.xhtml">Capítulo 1</a></li></ol></nav></body></html>'''

        epub_path = self.root / 'gigante.epub'
        _write_epub(epub_path, {
            'OEBPS/content.opf': opf,
            'OEBPS/toc.ncx': ncx,
            'OEBPS/nav.xhtml': nav,
            'OEBPS/Text/ch1.xhtml': ch1,
        })

        self.app.folder_path = str(epub_path)
        self.app.run_optimization()

        out_epub = self.root / 'gigante_X4p.epub'
        self.assertTrue(out_epub.exists())

        with zipfile.ZipFile(out_epub, 'r') as zf:
            names = zf.namelist()
            parts = sorted(n for n in names if n.startswith('OEBPS/Text/ch1') and n.endswith('.xhtml'))
            self.assertGreaterEqual(len(parts), 3, f"Esperadas >=3 partes, encontradas: {parts}")

            # TODAS las partes (incluida ch1.xhtml) deben estar por debajo de 300 KB y ser XML válido
            for part in parts:
                raw = zf.read(part)
                self.assertLessEqual(len(raw), self.app.max_html_size, f"{part} excede 300 KB: {len(raw)}")
                text = raw.decode('utf-8')
                self.assertIn('<br/>', text, f"{part} perdió cierre XML <br/>")
                self.assertTrue(mod._is_valid_xml(text), f"{part} no es XML bien formado")

            # OPF tiene todas las partes en manifest y spine
            opf_out = zf.read('OEBPS/content.opf').decode('utf-8')
            self.assertIn('Text/ch1_part2.xhtml', opf_out)
            self.assertIn('Text/ch1_part3.xhtml', opf_out)
            self.assertIn('ch1_part2', opf_out)
            self.assertIn('ch1_part3', opf_out)

            # NCX y NAV actualizados
            ncx_out = zf.read('OEBPS/toc.ncx').decode('utf-8')
            self.assertIn('Text/ch1_part2.xhtml', ncx_out)
            self.assertIn('Text/ch1_part3.xhtml', ncx_out)
            nav_out = zf.read('OEBPS/nav.xhtml').decode('utf-8')
            self.assertIn('Text/ch1_part2.xhtml', nav_out)
            self.assertIn('Text/ch1_part3.xhtml', nav_out)

    def test_uppercase_extensions_exact_casing_in_zip(self):
        """Cover.JPG y Pic.BMP en mayúsculas deben quedar exactamente en minúsculas en el ZIP (Windows)."""
        opf = '''<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0">
  <metadata><meta name="cover" content="c1"/></metadata>
  <manifest>
    <item id="c1" href="Images/Cover.JPG" media-type="image/jpeg"/>
    <item id="p1" href="Images/Pic.BMP" media-type="image/bmp"/>
    <item id="ch1" href="Text/ch1.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine><itemref idref="ch1"/></spine>
</package>'''
        ch1 = '''<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html><html xmlns="http://www.w3.org/1999/xhtml"><head><title>T</title></head>
<body><p>Hola</p><img src="../Images/Cover.JPG"/><img src="../Images/Pic.BMP"/></body></html>'''

        epub_path = self.root / 'mayus.epub'
        _write_epub(epub_path, {
            'OEBPS/content.opf': opf,
            'OEBPS/Text/ch1.xhtml': ch1,
            'OEBPS/Images/Cover.JPG': _make_jpg_bytes(Image.linear_gradient('L').resize((300, 400))),
            'OEBPS/Images/Pic.BMP': _make_bmp_bytes(Image.linear_gradient('L').resize((200, 200))),
        })

        self.app.folder_path = str(epub_path)
        self.app.run_optimization()

        with zipfile.ZipFile(self.root / 'mayus_X4p.epub', 'r') as zf:
            names = set(zf.namelist())
            self.assertIn('OEBPS/Images/Cover.jpg', names)
            self.assertNotIn('OEBPS/Images/Cover.JPG', names)
            self.assertIn('OEBPS/Images/Pic.bmp', names)
            self.assertNotIn('OEBPS/Images/Pic.BMP', names)
            opf_out = zf.read('OEBPS/content.opf').decode('utf-8')
            self.assertIn('Images/Cover.jpg', opf_out)
            self.assertIn('Images/Pic.bmp', opf_out)

    def test_url_encoded_cover_and_svg_viewbox(self):
        """Portada con espacios (%20) en OPF y SVG debe reconocerse como portada y preservar viewBox."""
        opf = '''<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0">
  <metadata><meta name="cover" content="cov"/></metadata>
  <manifest>
    <item id="cov" href="Images/Mi%20Portada.png" media-type="image/png"/>
    <item id="covpage" href="Text/cover.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine><itemref idref="covpage"/></spine>
</package>'''
        cover_xhtml = '''<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html><html xmlns="http://www.w3.org/1999/xhtml"><head><title>Cover</title></head>
<body><svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 1000 2000">
<image width="1000" height="2000" xlink:href="../Images/Mi%20Portada.png"/>
</svg></body></html>'''

        epub_path = self.root / 'portada_url.epub'
        _write_epub(epub_path, {
            'OEBPS/content.opf': opf,
            'OEBPS/Text/cover.xhtml': cover_xhtml,
            'OEBPS/Images/Mi Portada.png': _make_png_bytes(Image.linear_gradient('L').resize((1000, 2000))),
        })

        self.app.folder_path = str(epub_path)
        self.app.run_optimization()

        with zipfile.ZipFile(self.root / 'portada_url_X4p.epub', 'r') as zf:
            names = set(zf.namelist())
            # Debe guardarse como .jpg (portada), NO .bmp
            self.assertIn('OEBPS/Images/Mi Portada.jpg', names)
            self.assertNotIn('OEBPS/Images/Mi Portada.bmp', names)

            cov_html = zf.read('OEBPS/Text/cover.xhtml').decode('utf-8')
            self.assertIn('Mi%20Portada.jpg', cov_html)
            # 1000x2000 redimensionado a max 480x800 -> 400x800, con viewBox camelCase intacto
            self.assertIn('viewBox="0 0 400 800"', cov_html)

    def test_deleted_corrupt_images_css_fonts_and_blank_pages(self):
        """Verifica limpieza de miniaturas, sólidas, CSS, fuentes, mojibake, vacías y respeto a corruptas."""
        opf = '''<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0">
  <manifest>
    <item id="css1" href="Styles/main.css" media-type="text/css"/>
    <item id="fnt1" href="Fonts/book.ttf" media-type="application/x-font-ttf"/>
    <item id="tiny" href="Images/tiny.png" media-type="image/png"/>
    <item id="white" href="Images/white.png" media-type="image/png"/>
    <item id="bad" href="Images/broken.png" media-type="image/png"/>
    <item id="good" href="Images/good.png" media-type="image/png"/>
    <item id="ch1" href="Text/ch1.xhtml" media-type="application/xhtml+xml"/>
    <item id="blank" href="Text/blank.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine><itemref idref="ch1"/><itemref idref="blank"/></spine>
</package>'''
        ch1 = (
            '\ufeff<?xml version="1.0" encoding="utf-8"?>'
            '<!DOCTYPE html><html xmlns="http://www.w3.org/1999/xhtml">'
            '<head><title>T</title><link rel="stylesheet" href="../Styles/main.css"/></head>'
            '<body><p class="x" style="color:red">El camiÃ³n Â¿quÃ© pasa?</p>'
            '<img src="../Images/tiny.png"/>'
            '<img src="../Images/white.png"/>'
            '<img src="../Images/broken.png"/>'
            '<img src="../Images/good.png"/></body></html>'
        )
        blank = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<!DOCTYPE html><html xmlns="http://www.w3.org/1999/xhtml">'
            '<head><title>Empty</title></head><body><p>\xa0</p></body></html>'
        )

        epub_path = self.root / 'limpieza.epub'
        _write_epub(epub_path, {
            'OEBPS/content.opf': opf,
            'OEBPS/Styles/main.css': 'body { font-family: Book; }',
            'OEBPS/Fonts/book.ttf': os.urandom(20000),
            'OEBPS/Images/tiny.png': _make_png_bytes(Image.new('RGB', (10, 10), (120, 120, 120))),
            'OEBPS/Images/white.png': _make_png_bytes(Image.new('RGB', (100, 100), (255, 255, 255))),
            'OEBPS/Images/broken.png': b'NOT_A_VALID_PNG_FILE',
            'OEBPS/Images/good.png': _make_png_bytes(Image.linear_gradient('L').resize((120, 120))),
            'OEBPS/Text/ch1.xhtml': ch1,
            'OEBPS/Text/blank.xhtml': blank,
        })

        self.app.folder_path = str(epub_path)
        self.app.run_optimization()

        with zipfile.ZipFile(self.root / 'limpieza_X4p.epub', 'r') as zf:
            names = set(zf.namelist())
            # Eliminados del ZIP
            self.assertNotIn('OEBPS/Styles/main.css', names)
            self.assertNotIn('OEBPS/Fonts/book.ttf', names)
            self.assertNotIn('OEBPS/Images/tiny.png', names)
            self.assertNotIn('OEBPS/Images/tiny.bmp', names)
            self.assertNotIn('OEBPS/Images/white.png', names)
            self.assertNotIn('OEBPS/Images/white.bmp', names)
            self.assertNotIn('OEBPS/Text/blank.xhtml', names)
            # Corrupta conservada intacta sin cambiar extensión
            self.assertIn('OEBPS/Images/broken.png', names)
            self.assertNotIn('OEBPS/Images/broken.bmp', names)
            # Buena convertida a BMP con 4 grises
            self.assertIn('OEBPS/Images/good.bmp', names)
            im = Image.open(io.BytesIO(zf.read('OEBPS/Images/good.bmp')))
            self.assertEqual(set(im.getdata()), {(0, 0, 0), (85, 85, 85), (170, 170, 170), (255, 255, 255)})

            # HTML limpio, sin mojibake, sin link CSS, sin tiny/white, broken intacta, good -> bmp
            ch1_out = zf.read('OEBPS/Text/ch1.xhtml').decode('utf-8')
            self.assertIn('El camión ¿qué pasa?', ch1_out)
            self.assertNotIn('\ufeff', ch1_out)
            self.assertNotIn('main.css', ch1_out)
            self.assertNotIn('tiny.', ch1_out)
            self.assertNotIn('white.', ch1_out)
            self.assertIn('broken.png', ch1_out)
            self.assertIn('good.bmp', ch1_out)

            # OPF coherente
            opf_out = zf.read('OEBPS/content.opf').decode('utf-8')
            self.assertNotIn('main.css', opf_out)
            self.assertNotIn('book.ttf', opf_out)
            self.assertNotIn('tiny.', opf_out)
            self.assertNotIn('white.', opf_out)
            self.assertNotIn('blank.xhtml', opf_out)
            self.assertIn('broken.png', opf_out)
            self.assertIn('good.bmp', opf_out)

    def test_drm_skipped_and_font_obfuscation_allowed(self):
        """Libros con DRM se omiten sin tocar; ofuscación de fuentes IDPF sí se procesa."""
        base_files = {
            'OEBPS/content.opf': '''<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0">
  <manifest><item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/></manifest>
  <spine><itemref idref="ch1"/></spine>
</package>''',
            'OEBPS/ch1.xhtml': '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml"><body><p>Hola</p></body></html>',
        }
        drm_xml = '''<?xml version="1.0" encoding="UTF-8"?>
<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" xmlns:enc="http://www.w3.org/2001/04/xmlenc#">
  <enc:EncryptedData><enc:EncryptionMethod Algorithm="http://www.w3.org/2001/04/xmlenc#aes128-cbc"/></enc:EncryptedData>
</encryption>'''
        obf_xml = '''<?xml version="1.0" encoding="UTF-8"?>
<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" xmlns:enc="http://www.w3.org/2001/04/xmlenc#">
  <enc:EncryptedData><enc:EncryptionMethod Algorithm="http://www.idpf.org/2008/embedding"/></enc:EncryptedData>
</encryption>'''

        drm_epub = self.root / 'protegido.epub'
        obf_epub = self.root / 'ofuscado.epub'
        _write_epub(drm_epub, {**base_files, 'META-INF/encryption.xml': drm_xml})
        _write_epub(obf_epub, {**base_files, 'META-INF/encryption.xml': obf_xml})

        self.app.folder_path = str(self.root)
        self.app.run_optimization()

        # DRM omitido: sigue en su sitio, no hay _X4p, no movido a ORIGINAL/
        self.assertTrue(drm_epub.exists())
        self.assertFalse((self.root / 'protegido_X4p.epub').exists())
        self.assertFalse((self.root / 'ORIGINAL' / 'protegido.epub').exists())

        # Ofuscación de fuente: procesado normalmente
        self.assertTrue((self.root / 'ofuscado_X4p.epub').exists())
        self.assertTrue((self.root / 'ORIGINAL' / 'ofuscado.epub').exists())

    def test_safe_move_to_original_no_data_loss(self):
        """Si ORIGINAL/libro.epub existe y es distinto, debe guardar libro (1).epub; si es idéntico, limpiar duplicado."""
        orig_dir = self.root / 'ORIGINAL'
        orig_dir.mkdir()

        # Caso 1: contenido distinto -> NO debe sobrescribir ni borrar
        existing = orig_dir / 'duplicado.epub'
        existing.write_bytes(b'VERSION_ANTIGUA')
        new_diff = self.root / 'duplicado.epub'
        new_diff.write_bytes(b'VERSION_NUEVA')

        self.app._move_to_original(new_diff, base_root=self.root)
        self.assertEqual(existing.read_bytes(), b'VERSION_ANTIGUA')
        saved_copy = orig_dir / 'duplicado (1).epub'
        self.assertTrue(saved_copy.exists())
        self.assertEqual(saved_copy.read_bytes(), b'VERSION_NUEVA')
        self.assertFalse(new_diff.exists())

        # Caso 2: contenido idéntico -> elimina duplicado sin crear (2)
        new_same = self.root / 'duplicado.epub'
        new_same.write_bytes(b'VERSION_ANTIGUA')
        self.app._move_to_original(new_same, base_root=self.root)
        self.assertFalse(new_same.exists())
        self.assertFalse((orig_dir / 'duplicado (2).epub').exists())

    def test_case_insensitive_excluded_dirs_and_parallel_jobs(self):
        """Carpeta 'original/' en minúsculas debe excluirse; subcarpetas normales se procesan con jobs=2."""
        lower_orig = self.root / 'original'
        lower_orig.mkdir()
        sub_dir = self.root / 'SciFi'
        sub_dir.mkdir()

        minimal = {
            'OEBPS/content.opf': '''<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0">
  <manifest><item id="c" href="c.xhtml" media-type="application/xhtml+xml"/></manifest>
  <spine><itemref idref="c"/></spine>
</package>''',
            'OEBPS/c.xhtml': '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml"><body><p>Libro</p></body></html>',
        }
        _write_epub(lower_orig / 'ignorar.epub', minimal)
        _write_epub(sub_dir / 'libroA.epub', minimal)
        _write_epub(sub_dir / 'libroB.epub', minimal)

        self.app.folder_path = str(self.root)
        self.app.jobs = 2
        self.app.run_optimization()

        # original/ en minúsculas intacto
        self.assertTrue((lower_orig / 'ignorar.epub').exists())
        self.assertFalse((lower_orig / 'ignorar_X4p.epub').exists())

        # Subcarpeta SciFi procesada y originales en ORIGINAL/SciFi/
        self.assertTrue((sub_dir / 'libroA_X4p.epub').exists())
        self.assertTrue((sub_dir / 'libroB_X4p.epub').exists())
        self.assertTrue((self.root / 'ORIGINAL' / 'SciFi' / 'libroA.epub').exists())
        self.assertTrue((self.root / 'ORIGINAL' / 'SciFi' / 'libroB.epub').exists())

    def test_wallpapers_collision_exif_fill_invert_and_dry_run(self):
        """Verifica colisión foto.jpg/foto.png, EXIF orientación, opciones fill/invert/dither y dry-run."""
        wp_dir = self.root / 'wp'
        sub = wp_dir / 'sub'
        sub.mkdir(parents=True)

        # foto.jpg y foto.png con mismo stem en misma carpeta
        grad = Image.linear_gradient('L').resize((800, 600)).convert('RGB')
        grad.save(sub / 'foto.jpg', 'JPEG')
        grad.save(sub / 'foto.png', 'PNG')

        # Imagen con EXIF Orientation = 6 (90° CW): guardamos 600x400 con tag 274=6 -> debe quedar 400x600 tras transpose
        exif_img = Image.linear_gradient('L').resize((600, 400)).convert('RGB')
        exif = exif_img.getexif()
        exif[274] = 6
        exif_img.save(wp_dir / 'rotada.jpg', 'JPEG', exif=exif.tobytes())

        # Dry run primero: no modifica nada
        self.app.dry_run = True
        self.app.optimize_wallpapers(str(wp_dir))
        self.assertTrue((sub / 'foto.jpg').exists())
        self.assertFalse((wp_dir / 'ORIGINAL').exists())

        # Ejecución real con fill + invert + contrast + dither=none
        self.app.dry_run = False
        self.app.wallpaper_opts.update({
            'fit_mode': 'fill',
            'invert': True,
            'contrast': 1.2,
            'dither': 'none',
        })
        self.app.optimize_wallpapers(str(wp_dir))

        # Colisiones resueltas sin sobrescribir
        self.assertTrue((sub / 'foto_jpg_X4p.bmp').exists())
        self.assertTrue((sub / 'foto_png_X4p.bmp').exists())
        self.assertTrue((wp_dir / 'rotada_X4p.bmp').exists())

        # En modo fill, resolución exacta 480x800 y solo los 4 grises nativos
        with Image.open(wp_dir / 'rotada_X4p.bmp') as out_im:
            self.assertEqual(out_im.size, (480, 800))
            self.assertTrue(set(out_im.getdata()).issubset({(0, 0, 0), (85, 85, 85), (170, 170, 170), (255, 255, 255)}))

        # Originales en ORIGINAL/ preservando sub/
        self.assertTrue((wp_dir / 'ORIGINAL' / 'sub' / 'foto.jpg').exists())
        self.assertTrue((wp_dir / 'ORIGINAL' / 'sub' / 'foto.png').exists())
        self.assertTrue((wp_dir / 'ORIGINAL' / 'rotada.jpg').exists())

    def test_web_converter_full_pipeline_and_security(self):
        """Comprueba el motor actualizado de EPUBtoXteinkWeb/converter.py (4 grises, split, DRM, Zip Slip, CSS, EXIF)."""
        if not (WEB_DIR / 'converter.py').is_file():
            self.skipTest("EPUBtoXteinkWeb/converter.py no encontrado")
        sys.path.insert(0, str(WEB_DIR))
        import converter as web_conv

        core = web_conv.EPUBConverterCore(device_name='X4p')

        # 1. Dithering 4 grises reales
        img_file = self.root / 'grad.png'
        Image.linear_gradient('L').resize((200, 200)).convert('RGB').save(img_file, 'PNG')
        res = core._optimize_image(str(img_file), is_cover=False)
        self.assertEqual(res, 'optimized')
        bmp_file = img_file.with_suffix('.bmp')
        self.assertTrue(bmp_file.exists())
        with Image.open(bmp_file) as im:
            dist = Counter(im.getdata())
            self.assertEqual(set(dist.keys()), {(0, 0, 0), (85, 85, 85), (170, 170, 170), (255, 255, 255)})
            self.assertGreater(dist[(85, 85, 85)], 5000)
            self.assertGreater(dist[(170, 170, 170)], 5000)

        # 2. EPUB completo con portada %20, CSS, fuentes, corrupta, mojibake, vacía y split > 700 KB
        paragraphs = "".join(f"<p>El camiÃ³n {i}: " + ("contenido " * 60) + "<br/></p>\n" for i in range(1100))
        opf = '''<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0">
  <metadata><meta name="cover" content="cov"/></metadata>
  <manifest>
    <item id="css1" href="Styles/s.css" media-type="text/css"/>
    <item id="f1" href="Fonts/a.ttf" media-type="application/x-font-ttf"/>
    <item id="cov" href="Images/Mi%20Portada.JPG" media-type="image/jpeg"/>
    <item id="bad" href="Images/bad.png" media-type="image/png"/>
    <item id="ch1" href="Text/ch1.xhtml" media-type="application/xhtml+xml"/>
    <item id="empty" href="Text/empty.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine><itemref idref="ch1"/><itemref idref="empty"/></spine>
</package>'''
        ch1 = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<!DOCTYPE html><html xmlns="http://www.w3.org/1999/xhtml">'
            '<head><title>Web</title><link rel="stylesheet" href="../Styles/s.css"/></head>'
            f'<body><img src="../Images/bad.png"/>{paragraphs}</body></html>'
        )
        empty = '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml"><body><p>\xa0</p></body></html>'

        in_epub = self.root / 'web_in.epub'
        out_epub = self.root / 'web_out.epub'
        _write_epub(in_epub, {
            'OEBPS/content.opf': opf,
            'OEBPS/Styles/s.css': 'body{color:red}',
            'OEBPS/Fonts/a.ttf': os.urandom(10000),
            'OEBPS/Images/Mi Portada.JPG': _make_jpg_bytes(Image.linear_gradient('L').resize((600, 900))),
            'OEBPS/Images/bad.png': b'INVALID_IMAGE',
            'OEBPS/Text/ch1.xhtml': ch1,
            'OEBPS/Text/empty.xhtml': empty,
        })
        core.process_epub_file(in_epub, out_epub)
        self.assertTrue(out_epub.exists())

        with zipfile.ZipFile(out_epub, 'r') as zf:
            names = set(zf.namelist())
            self.assertIn('OEBPS/Images/Mi Portada.jpg', names)
            self.assertNotIn('OEBPS/Images/Mi Portada.JPG', names)
            self.assertNotIn('OEBPS/Styles/s.css', names)
            self.assertNotIn('OEBPS/Fonts/a.ttf', names)
            self.assertNotIn('OEBPS/Text/empty.xhtml', names)
            self.assertIn('OEBPS/Images/bad.png', names)
            parts = sorted(n for n in names if n.startswith('OEBPS/Text/ch1') and n.endswith('.xhtml'))
            self.assertGreaterEqual(len(parts), 3)
            for p in parts:
                raw = zf.read(p)
                self.assertLessEqual(len(raw), core.max_html_size)
                txt = raw.decode('utf-8')
                self.assertIn('El camión', txt)
                self.assertIn('<br/>', txt)

        # 3. DRM lanza ValueError claro
        drm_epub = self.root / 'web_drm.epub'
        _write_epub(drm_epub, {
            'META-INF/encryption.xml': '<encryption xmlns:enc="http://www.w3.org/2001/04/xmlenc#"><enc:EncryptedData><enc:EncryptionMethod Algorithm="http://www.w3.org/2001/04/xmlenc#aes128-cbc"/></enc:EncryptedData></encryption>',
            'OEBPS/content.opf': '<package xmlns="http://www.idpf.org/2007/opf" version="2.0"><manifest/><spine/></package>',
        })
        with self.assertRaisesRegex(ValueError, 'DRM'):
            core.process_epub_file(drm_epub, self.root / 'web_drm_out.epub')

        # 4. Zip Slip bloqueado
        slip_epub = self.root / 'web_slip.epub'
        with zipfile.ZipFile(slip_epub, 'w') as zf:
            zf.writestr('../escape.txt', 'malicious')
        with self.assertRaisesRegex(ValueError, 'insegura'):
            core.process_epub_file(slip_epub, self.root / 'web_slip_out.epub')

        # 5. optimize_wallpaper_file con EXIF transpose
        exif_in = self.root / 'wp_exif.jpg'
        exif_out = self.root / 'wp_exif_X4p.bmp'
        im_rot = Image.linear_gradient('L').resize((600, 300)).convert('RGB')
        exif = im_rot.getexif()
        exif[274] = 6  # 90° CW -> debe quedar vertical 300x600
        im_rot.save(exif_in, 'JPEG', exif=exif.tobytes())
        core.optimize_wallpaper_file(exif_in, exif_out)
        with Image.open(exif_out) as wp_res:
            self.assertEqual(wp_res.size, (300, 600))


if __name__ == '__main__':
    unittest.main()
