import unittest
from io import BytesIO
from PIL import Image
from epub_modules.optimizer import _optimize_image_data, _is_solid_color_image, _minify_text_data

class TestOptimizer(unittest.TestCase):
    def test_palette_image_with_transparency_no_warning(self):
        # Crear una imagen PNG en modo 'P' con transparencia por bytes
        img = Image.new('RGBA', (50, 50), (255, 0, 0, 0))
        # Dibujar algo semitransparente o transparente
        img_p = img.convert('P')
        img_p.info['transparency'] = b'\x00'
        
        buf = BytesIO()
        img_p.save(buf, format='PNG')
        raw_data = buf.getvalue()
        
        # Debe procesarse sin emitir excepciones ni fallar
        opt_data, opt_size = _optimize_image_data(raw_data)
        self.assertIsInstance(opt_data, bytes)
        self.assertGreater(opt_size, 0)

    def test_is_solid_color_image_with_transparency(self):
        # Imagen transparente en modo 'P'
        img = Image.new('RGBA', (20, 20), (0, 0, 0, 0))
        img_p = img.convert('P')
        img_p.info['transparency'] = b'\x00'
        
        buf = BytesIO()
        img_p.save(buf, format='PNG')
        raw_data = buf.getvalue()
        
        is_solid = _is_solid_color_image(raw_data)
        self.assertTrue(is_solid)

    def test_minify_html(self):
        html = b"<html>  <!-- comentario --> \n\n <body>   <h1>Hola</h1> </body></html>"
        minified, sz = _minify_text_data(html)
        self.assertNotIn(b"<!-- comentario -->", minified)
        self.assertLess(sz, len(html))

if __name__ == '__main__':
    unittest.main()
