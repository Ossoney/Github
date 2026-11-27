"""Fábrica de archivos EPUB sintéticos (válidos y con defectos controlados) para pruebas unitarias."""

import io
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PIL import Image


SPANISH_TEXT_BLOCK = (
    "En un lugar de la Mancha, de cuyo nombre no quiero acordarme, no ha mucho tiempo que vivía "
    "un hidalgo de los de lanza en astillero, adarga antigua, rocín flaco y galgo corredor. "
    "Esta es una novela completa en español con tildes, eñes, diálogos largos y suficiente texto "
    "para que el detector de idioma y el conteo de palabras reconozcan el contenido con total claridad. "
) * 18

ENGLISH_TEXT_BLOCK = (
    "It was the best of times, it was the worst of times, it was the age of wisdom, it was the age of foolishness. "
    "There were a king with a large jaw and a queen with a plain face on the throne of England and France. "
    "This chapter contains enough English words so that the language detector identifies English reliably without ambiguity. "
) * 18


def make_jpeg_bytes(width: int = 400, height: int = 600, mode: str = "RGB", solid: bool = False) -> bytes:
    im = Image.new("RGB", (width, height), (255, 255, 255) if solid else (40, 90, 160))
    if not solid:
        # Añadir variación de píxeles para que no parezca imagen sólida
        for y in range(0, height, 4):
            for x in range(0, width, 4):
                im.putpixel((x, y), ((x * 3) % 255, (y * 5) % 255, ((x + y) * 2) % 255))
    if mode == "CMYK":
        im = im.convert("CMYK")
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def make_png_bytes(width: int = 200, height: int = 200) -> bytes:
    im = Image.new("RGB", (width, height), (120, 40, 80))
    im.putpixel((10, 10), (250, 250, 10))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def build_valid_epub(
    dest_path: Path,
    *,
    title: str = "Fundación",
    author: str = "Isaac Asimov",
    file_as: str = "Asimov, Isaac",
    language: str = "es",
    description: str = "Una obra maestra de la ciencia ficción galáctica publicada originalmente en 1951.",
    subjects: Optional[List[str]] = None,
    date_str: str = "2020-05-10",
    isbn: str = "978-84-9759-924-5",
    epub_version: str = "2.0",
    body_text: str = SPANISH_TEXT_BLOCK,
    compress_mimetype: bool = False,
    mimetype_first: bool = True,
    mimetype_content: bytes = b"application/epub+zip",
    include_mimetype: bool = True,
    extra_files: Optional[Dict[str, bytes]] = None,
    extra_manifest_xml: str = "",
    extra_spine_xml: str = "",
    extra_meta_xml: str = "",
    custom_css: str = "body { margin: 1em; text-align: justify; }\np { text-indent: 1.2em; }\n",
    cover_bytes: Optional[bytes] = None,
    ncx_uid: Optional[str] = None,
    custom_chap1_xhtml: Optional[str] = None,
) -> Path:
    subjects = ["Ciencia ficción", "Novela"] if subjects is None else subjects
    cover_data = cover_bytes if cover_bytes is not None else make_jpeg_bytes(420, 620)
    uid = "urn:uuid:12345678-1234-1234-1234-1234567890ab"
    ncx_uid_val = ncx_uid if ncx_uid is not None else uid

    subjects_xml = "\n    ".join(f"<dc:subject>{s}</dc:subject>" for s in subjects)
    v3_meta = '<meta property="dcterms:modified">2025-01-01T00:00:00Z</meta>' if epub_version.startswith("3") else ""
    nav_manifest = '<item id="nav" href="Text/nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>' if epub_version.startswith("3") else ""
    cover_prop = ' properties="cover-image"' if epub_version.startswith("3") else ""
    spine_toc = ' toc="ncx"' if not epub_version.startswith("3") else ' toc="ncx"'

    opf_xml = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="{epub_version}" unique-identifier="BookId">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
    <dc:identifier id="BookId">{uid}</dc:identifier>
    <dc:identifier opf:scheme="ISBN">{isbn}</dc:identifier>
    <dc:title>{title}</dc:title>
    <dc:creator opf:role="aut" opf:file-as="{file_as}">{author}</dc:creator>
    <dc:language>{language}</dc:language>
    <dc:date>{date_str}</dc:date>
    <dc:description>{description}</dc:description>
    {subjects_xml}
    <meta name="cover" content="cover-img"/>
    {v3_meta}
    {extra_meta_xml}
  </metadata>
  <manifest>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    {nav_manifest}
    <item id="css" href="Styles/style.css" media-type="text/css"/>
    <item id="cover-img" href="Images/cover.jpg" media-type="image/jpeg"{cover_prop}/>
    <item id="cover-page" href="Text/cover.xhtml" media-type="application/xhtml+xml"/>
    <item id="chap1" href="Text/chap1.xhtml" media-type="application/xhtml+xml"/>
    <item id="chap2" href="Text/chap2.xhtml" media-type="application/xhtml+xml"/>
    {extra_manifest_xml}
  </manifest>
  <spine{spine_toc}>
    <itemref idref="cover-page"/>
    <itemref idref="chap1"/>
    <itemref idref="chap2"/>
    {extra_spine_xml}
  </spine>
</package>
"""

    container_xml = """<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""

    toc_ncx = f"""<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <head>
    <meta name="dtb:uid" content="{ncx_uid_val}"/>
    <meta name="dtb:depth" content="1"/>
  </head>
  <docTitle><text>{title}</text></docTitle>
  <navMap>
    <navPoint id="np1" playOrder="1">
      <navLabel><text>Capítulo 1</text></navLabel>
      <content src="Text/chap1.xhtml#c1"/>
    </navPoint>
    <navPoint id="np2" playOrder="2">
      <navLabel><text>Capítulo 2</text></navLabel>
      <content src="Text/chap2.xhtml#c2"/>
    </navPoint>
  </navMap>
</ncx>
"""

    nav_xhtml = f"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/epub">
<head><title>Índice</title></head>
<body>
  <nav epub:type="toc">
    <ol>
      <li><a href="chap1.xhtml#c1">Capítulo 1</a></li>
      <li><a href="chap2.xhtml#c2">Capítulo 2</a></li>
    </ol>
  </nav>
</body>
</html>
"""

    cover_xhtml = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
<head><title>Portada</title><link rel="stylesheet" type="text/css" href="../Styles/style.css"/></head>
<body><div><img src="../Images/cover.jpg" alt="Portada"/></div></body>
</html>
"""

    body_paragraphs_html = "".join(f"<p>{seg.strip()}</p>" for seg in body_text.split("\n") if seg.strip()) or f"<p>{body_text}</p>"
    if len(body_text) > 1200 and "\n" not in body_text:
        # Dividir bloques largos sintéticos en párrafos realistas de ~600 chars para no simular muros de texto
        chunk_sz = 600
        body_paragraphs_html = "".join(
            f"<p>{body_text[i:i + chunk_sz]}</p>" for i in range(0, len(body_text), chunk_sz)
        )

    chap1_xhtml = custom_chap1_xhtml or f"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
<head><title>Capítulo 1</title><link rel="stylesheet" type="text/css" href="../Styles/style.css"/></head>
<body>
  <h1 id="c1">Capítulo 1</h1>
  {body_paragraphs_html}
</body>
</html>
"""

    chap2_xhtml = f"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
<head><title>Capítulo 2</title><link rel="stylesheet" type="text/css" href="../Styles/style.css"/></head>
<body>
  <h1 id="c2">Capítulo 2</h1>
  {body_paragraphs_html}
</body>
</html>
"""

    entries: List[Tuple[str, bytes, int]] = []
    if include_mimetype and mimetype_first:
        entries.append(("mimetype", mimetype_content, zipfile.ZIP_DEFLATED if compress_mimetype else zipfile.ZIP_STORED))

    entries.extend([
        ("META-INF/container.xml", container_xml.encode("utf-8"), zipfile.ZIP_DEFLATED),
        ("OEBPS/content.opf", opf_xml.encode("utf-8"), zipfile.ZIP_DEFLATED),
        ("OEBPS/toc.ncx", toc_ncx.encode("utf-8"), zipfile.ZIP_DEFLATED),
        ("OEBPS/Styles/style.css", custom_css.encode("utf-8"), zipfile.ZIP_DEFLATED),
        ("OEBPS/Images/cover.jpg", cover_data, zipfile.ZIP_DEFLATED),
        ("OEBPS/Text/cover.xhtml", cover_xhtml.encode("utf-8"), zipfile.ZIP_DEFLATED),
        ("OEBPS/Text/chap1.xhtml", chap1_xhtml.encode("utf-8"), zipfile.ZIP_DEFLATED),
        ("OEBPS/Text/chap2.xhtml", chap2_xhtml.encode("utf-8"), zipfile.ZIP_DEFLATED),
    ])

    if epub_version.startswith("3"):
        entries.append(("OEBPS/Text/nav.xhtml", nav_xhtml.encode("utf-8"), zipfile.ZIP_DEFLATED))

    if include_mimetype and not mimetype_first:
        entries.append(("mimetype", mimetype_content, zipfile.ZIP_DEFLATED if compress_mimetype else zipfile.ZIP_STORED))

    if extra_files:
        for k, v in extra_files.items():
            entries.append((k, v, zipfile.ZIP_DEFLATED))

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest_path, "w") as zf:
        for arcname, data, comp in entries:
            zf.writestr(arcname, data, compress_type=comp)
    return dest_path
