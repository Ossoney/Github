import os
import re
import posixpath
import urllib.parse
import warnings
import zipfile
import logging
import concurrent.futures
from pathlib import Path
import tempfile

try:
    from bs4 import BeautifulSoup
    try:
        from bs4 import XMLParsedAsHTMLWarning
        warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
    except ImportError:
        pass
except ImportError:
    BeautifulSoup = None

try:
    from PIL import Image, ImageOps, ImageStat
    Image.MAX_IMAGE_PIXELS = 200_000_000
except ImportError:
    Image = None
    ImageOps = None
    ImageStat = None

try:
    import lxml  # noqa: F401
    import lxml.etree as _lxml_etree
    HTML_PARSER = 'lxml'
    _LXML_AVAILABLE = True
except ImportError:
    _lxml_etree = None
    HTML_PARSER = 'html.parser'
    _LXML_AVAILABLE = False

DEVICE_PROFILES = {
    'X3': {
        'name': 'Xteink X3',
        'max_width': 480,
        'max_height': 640,
        'suffix': '_X3'
    },
    'X4': {
        'name': 'Xteink X4',
        'max_width': 480,
        'max_height': 800,
        'suffix': '_X4'
    },
    'X4p': {
        'name': 'Xteink X4 Pro',
        'max_width': 480,
        'max_height': 800,
        'suffix': '_X4p'
    },
}

IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp'}
FONT_EXTS = {'.ttf', '.otf', '.woff', '.woff2'}
HTML_EXTS = {'.html', '.xhtml', '.htm'}

# Algoritmos estándar de ofuscación de fuentes en EPUB (NO son DRM)
FONT_OBFUSCATION_ALGORITHMS = {
    'http://www.idpf.org/2008/embedding',
    'http://ns.adobe.com/pdf/enc#RC',
}

EINK_4GRAY_PALETTE = [0, 0, 0,  85, 85, 85,  170, 170, 170,  255, 255, 255] + [0] * (768 - 12)


def clean_mojibake_and_typography(text: str) -> str:
    """
    Detecta y repara mojibake (errores comunes de doble codificación UTF-8 interpretada
    como Windows-1252 o ISO-8859-1) y normaliza caracteres conflictivos en pantallas E-Ink.
    Ejemplo: 'camiÃ³n' -> 'camión', 'Â¿QuÃ©?' -> '¿Qué?'
    """
    if not text:
        return text

    if 'Ã' in text or 'Â' in text or 'â€' in text:
        replacements = [
            # Vocales acentuadas y diéresis minúsculas
            ('Ã¡', 'á'), ('Ã©', 'é'), ('Ã\xad', 'í'), ('Ã­', 'í'), ('Ã³', 'ó'), ('Ãº', 'ú'),
            ('Ã\xa0', 'à'), ('Ã¨', 'è'), ('Ã¬', 'ì'), ('Ã²', 'ò'), ('Ã¹', 'ù'),
            ('Ã¤', 'ä'), ('Ã«', 'ë'), ('Ã¯', 'ï'), ('Ã¶', 'ö'), ('Ã¼', 'ü'),
            ('Ã¢', 'â'), ('Ãª', 'ê'), ('Ã®', 'î'), ('Ã´', 'ô'), ('Ã»', 'û'),
            # Vocales mayúsculas
            ('Ã\x81', 'Á'), ('Ã\x89', 'É'), ('Ã\x8d', 'Í'), ('Ã\x93', 'Ó'), ('Ã\x9a', 'Ú'),
            ('Ã\x80', 'À'), ('Ã\x88', 'È'), ('Ã\x8c', 'Ì'), ('Ã\x92', 'Ò'), ('Ã\x99', 'Ù'),
            ('Ã\x84', 'Ä'), ('Ã\x8b', 'Ë'), ('Ã\x8f', 'Ï'), ('Ã\x96', 'Ö'), ('Ã\x9c', 'Ü'),
            # Letra eñe y cedilla
            ('Ã±', 'ñ'), ('Ã\x91', 'Ñ'), ('Ã§', 'ç'), ('Ã\x87', 'Ç'),
            # Signos de puntuación y apertura en español
            ('Â¿', '¿'), ('Â¡', '¡'), ('Â«', '«'), ('Â»', '»'),
            # Comillas y guiones tipográficos corruptos
            ('â€“', '–'), ('â€”', '—'), ('â€˜', '‘'), ('â€™', '’'),
            ('â€œ', '“'), ('â€\x9d', '”'), ('â€¦', '…'),
            ('Â ', ' '), ('Â·', '·'), ('Â°', '°')
        ]
        for bad, good in replacements:
            text = text.replace(bad, good)

    # Eliminar marcas de orden de bytes (BOM) residuales
    text = text.replace('\ufeff', '')
    return text


def create_4gray_palette_image():
    if not Image:
        return None
    pal_img = Image.new('P', (1, 1))
    pal_img.putpalette(EINK_4GRAY_PALETTE)
    return pal_img


def _resolve_rel_posix(base_dir: Path, raw_ref: str, temp_root: Path):
    """
    Resuelve léxicamente una referencia relativa (href/src) decodificando %XX y eliminando
    #fragment / ?query, devolviendo su ruta POSIX relativa a temp_root sin consultar disco.
    """
    if not raw_ref:
        return None
    ref_clean = raw_ref.split('#')[0].split('?')[0].strip()
    if not ref_clean or ref_clean.startswith(('http://', 'https://', 'mailto:', 'data:', 'javascript:')):
        return None
    ref_decoded = urllib.parse.unquote(ref_clean).replace('\\', '/')
    try:
        base_rel = base_dir.resolve().relative_to(temp_root.resolve()).as_posix()
    except ValueError:
        return None
    joined = (posixpath.normpath(posixpath.join(base_rel, ref_decoded))
              if base_rel not in ('', '.') else posixpath.normpath(ref_decoded))
    if joined.startswith('..') or joined in ('', '.'):
        return None
    return joined


def _replace_ref_ext(raw_ref: str, new_ext: str) -> str:
    """Reemplaza la extensión en un href/src preservando directorio, %XX y #fragment/?query."""
    m = re.match(r'^([^?#]+)(.*)$', raw_ref)
    if not m:
        return raw_ref
    path_part, tail = m.group(1), m.group(2)
    base, _old_ext = posixpath.splitext(path_part)
    return f"{base}{new_ext}{tail}"


def _replace_ref_filename(raw_ref: str, new_filename: str) -> str:
    """Reemplaza el nombre de archivo en un href/src (descartando #fragment/?query)."""
    path_part = raw_ref.split('#')[0].split('?')[0]
    dir_part = posixpath.dirname(path_part)
    encoded_name = urllib.parse.quote(new_filename) if '%' in path_part else new_filename
    return f"{dir_part}/{encoded_name}" if dir_part else encoded_name


def _is_valid_xml(content: str) -> bool:
    """Comprueba si un texto XHTML es XML bien formado usando lxml (sin resolver entidades)."""
    if not _LXML_AVAILABLE or _lxml_etree is None:
        return False
    try:
        parser = _lxml_etree.XMLParser(resolve_entities=False, no_network=True)
        _lxml_etree.fromstring(content.encode('utf-8'), parser=parser)
        return True
    except Exception:
        return False


def _save_image_exact_case(img, orig_path: Path, out_path: Path, fmt: str, **save_kwargs):
    """
    Guarda una imagen asegurando que el nombre en disco coincida exactamente en
    mayúsculas/minúsculas con out_path (evita desajustes Cover.JPG vs Cover.jpg en Windows).
    """
    orig_str = str(orig_path)
    out_str = str(out_path)
    same_case_insensitive = (orig_path.parent.resolve() == out_path.parent.resolve()
                             and orig_path.name.lower() == out_path.name.lower())

    if same_case_insensitive and orig_path.name != out_path.name:
        tmp_path = out_path.with_name(f"._xteink_tmp_{out_path.name}")
        img.save(str(tmp_path), fmt, **save_kwargs)
        try:
            os.remove(orig_str)
        except OSError:
            pass
        os.replace(str(tmp_path), out_str)
    else:
        img.save(out_str, fmt, **save_kwargs)
        if not same_case_insensitive and orig_path.exists():
            try:
                os.remove(orig_str)
            except OSError:
                pass


class EPUBConverterCore:
    def __init__(self, device_name='X4p', progress_callback=None):
        if device_name not in DEVICE_PROFILES:
            device_name = 'X4p'
        self.device_name = device_name
        profile = DEVICE_PROFILES[device_name]
        self.max_width = profile['max_width']
        self.max_height = profile['max_height']
        self.suffix = profile['suffix']
        self.max_html_size = 300 * 1024
        self.progress_callback = progress_callback or (lambda msg, pct: None)

    @staticmethod
    def _safe_extract_zip(zf: zipfile.ZipFile, dest_dir: str):
        """Extrae un ZIP validando contra ataques Zip Slip (path traversal)."""
        dest_root = Path(dest_dir).resolve()
        for member in zf.infolist():
            member_path = (dest_root / member.filename).resolve()
            try:
                member_path.relative_to(dest_root)
            except ValueError:
                raise ValueError(f"Ruta insegura detectada en el archivo EPUB: {member.filename}")
        zf.extractall(dest_dir)

    @staticmethod
    def _has_drm(zf: zipfile.ZipFile) -> bool:
        """
        Comprueba si el EPUB contiene cifrado DRM en META-INF/encryption.xml.
        Ignora la ofuscación estándar de fuentes (IDPF / Adobe) porque no es DRM.
        """
        enc_entry = None
        for name in zf.namelist():
            if name.replace('\\', '/').lower() == 'meta-inf/encryption.xml':
                enc_entry = name
                break
        if not enc_entry:
            return False

        try:
            raw = zf.read(enc_entry)
            soup = BeautifulSoup(raw, 'xml')
            enc_nodes = soup.find_all('EncryptedData')
            if not enc_nodes:
                return False
            for node in enc_nodes:
                method = node.find('EncryptionMethod')
                alg = method.get('Algorithm', '').strip() if method else ''
                if alg not in FONT_OBFUSCATION_ALGORITHMS:
                    return True
            return False
        except Exception as e:
            logging.warning("[DRM CHECK] %s", e)
            return False

    @staticmethod
    def _find_opf_path(temp_dir: str):
        """Localiza el archivo .opf leyendo META-INF/container.xml (con fallback por escaneo)."""
        temp_root = Path(temp_dir)
        container_path = temp_root / 'META-INF' / 'container.xml'
        if container_path.is_file():
            try:
                with open(container_path, 'r', encoding='utf-8', errors='ignore') as f:
                    soup = BeautifulSoup(f.read(), 'xml')
                rootfile = soup.find('rootfile')
                if rootfile and rootfile.get('full-path'):
                    candidate = (temp_root / urllib.parse.unquote(rootfile['full-path'])).resolve()
                    if candidate.is_file():
                        return str(candidate)
            except Exception:
                pass

        for root_dir, _, files in os.walk(temp_dir):
            for file in files:
                if file.lower().endswith('.opf'):
                    return os.path.join(root_dir, file)
        return None

    @staticmethod
    def _extract_cover_rels(opf_path: str, temp_root: Path) -> set:
        """Devuelve el conjunto de rutas POSIX relativas a temp_root correspondientes a portadas."""
        cover_rels = set()
        if not opf_path or not os.path.isfile(opf_path):
            return cover_rels
        opf_dir = Path(opf_path).parent
        try:
            with open(opf_path, 'r', encoding='utf-8', errors='ignore') as f:
                soup = BeautifulSoup(f.read(), 'xml')
            meta_cover = soup.find('meta', attrs={'name': 'cover'})
            if meta_cover and meta_cover.get('content'):
                cover_item = soup.find('item', id=meta_cover.get('content'))
                if cover_item and cover_item.get('href'):
                    rel = _resolve_rel_posix(opf_dir, cover_item.get('href'), temp_root)
                    if rel:
                        cover_rels.add(rel)
            for item in soup.find_all('item'):
                props = (item.get('properties') or '').split()
                if 'cover-image' in props and item.get('href'):
                    rel = _resolve_rel_posix(opf_dir, item.get('href'), temp_root)
                    if rel:
                        cover_rels.add(rel)
        except Exception as e:
            logging.warning("[OPF COVER READ] %s: %s", opf_path, e)
        return cover_rels

    def _optimize_image(self, file_path, is_cover=False, temp_root=None):
        """
        Optimiza una imagen individual (100% thread-safe).
        Si temp_root se pasa (uso interno del pipeline), devuelve dict con
        status, orig_rel, new_rel y dims. Si temp_root es None (llamada directa),
        devuelve el string de estado ('optimized', 'deleted', 'deleted_blank_or_black', 'skipped').
        """
        orig_path = Path(file_path)
        orig_rel = (orig_path.resolve().relative_to(temp_root.resolve()).as_posix()
                    if temp_root is not None else orig_path.name)

        def _ret(status, new_rel=None, dims=None):
            if temp_root is None:
                return status
            return {'status': status, 'orig_rel': orig_rel, 'new_rel': new_rel, 'dims': dims}

        try:
            with Image.open(orig_path) as raw_img:
                img = ImageOps.exif_transpose(raw_img) if ImageOps else raw_img

                if img.width <= 15 or img.height <= 15:
                    img.close()
                    os.remove(orig_path)
                    return _ret("deleted")

                # Redimensionar conservando proporción dentro de los límites del lector
                img.thumbnail((self.max_width, self.max_height), Image.Resampling.LANCZOS)
                final_w, final_h = img.size

                # Aplanar canal Alpha sobre blanco
                if img.mode in ('RGBA', 'LA', 'PA') or (img.mode == 'P' and 'transparency' in img.info):
                    background = Image.new('RGB', img.size, (255, 255, 255))
                    if img.mode in ('P', 'PA'):
                        img = img.convert('RGBA')
                    background.paste(img, mask=img.split()[-1])
                    img = background

                # Detectar y eliminar imágenes completamente en blanco o en negro sólido
                if not is_cover and ImageStat:
                    gray_check = img.convert('L')
                    stat = ImageStat.Stat(gray_check)
                    if stat.var and stat.var[0] < 0.5 and (stat.mean[0] >= 250 or stat.mean[0] <= 5):
                        img.close()
                        os.remove(orig_path)
                        return _ret("deleted_blank_or_black")

                if is_cover:
                    # PORTADA: escala de grises limpia (modo L) en JPEG para el bookshelf
                    out_img = img.convert('L')
                    out_path = orig_path.with_suffix('.jpg')
                    _save_image_exact_case(out_img, orig_path, out_path, 'JPEG', quality=95, optimize=True)
                else:
                    # RESTO DE IMÁGENES: Floyd-Steinberg cuantizado a 4 grises nativos en BMP 24-bits
                    # NOTA: quantize(palette=...) requiere modo RGB en Pillow; convertimos L -> RGB antes.
                    pal_img = create_4gray_palette_image()
                    out_img = img.convert('L').convert('RGB').quantize(
                        palette=pal_img, dither=Image.Dither.FLOYDSTEINBERG
                    ).convert('RGB')
                    out_path = orig_path.with_suffix('.bmp')
                    _save_image_exact_case(out_img, orig_path, out_path, 'BMP')

            new_rel = str(Path(orig_rel).with_suffix(out_path.suffix)).replace('\\', '/')
            return _ret("optimized", new_rel=new_rel, dims=(final_w, final_h) if is_cover else None)
        except Exception as e:
            logging.warning("[IMG SKIP] %s: %s", file_path, e)
            return _ret("skipped")

    @staticmethod
    def _parse_html_preserving_xml(content: str):
        """
        Parsea contenido XHTML con parser XML si está bien formado (preserva <br/>,
        atributos SVG viewBox/xlink:href y declaración XML); si no, cae al parser HTML.
        """
        if _is_valid_xml(content):
            return BeautifulSoup(content, 'xml'), True
        return BeautifulSoup(content, HTML_PARSER), False

    def _is_empty_or_blank_html(self, soup, file_path: Path, temp_root: Path,
                                cover_rels: set, deleted_images: set) -> bool:
        """
        Determina si un documento XHTML es una página en blanco, en negro o sin contenido real.
        Preserva portadas, archivos de navegación (nav/toc) y páginas con texto/tablas/imágenes válidas.
        """
        fname_lower = file_path.name.lower()
        if fname_lower in ('nav.xhtml', 'nav.html', 'toc.xhtml', 'toc.html') or 'cover' in fname_lower:
            return False

        if not soup.body:
            return True

        if soup.find('nav'):
            return False

        body_text = soup.body.get_text(strip=True)
        clean_text = body_text.replace('\xa0', '').replace('\u200b', '').replace('\u3000', '').strip()
        if clean_text:
            return False

        if soup.body.find('table'):
            return False

        html_dir = file_path.parent
        img_tags = soup.body.find_all(['img', 'image'])
        if img_tags:
            for tag in img_tags:
                raw_ref = tag.get('src') or tag.get('xlink:href') or tag.get('href') or ''
                rel = _resolve_rel_posix(html_dir, raw_ref, temp_root)
                if rel and (rel in cover_rels):
                    return False
                if rel and rel not in deleted_images:
                    candidate = temp_root / rel
                    if candidate.exists() or candidate.with_suffix('.bmp').exists() or candidate.with_suffix('.jpg').exists():
                        return False
            return True

        if soup.body.find('svg'):
            return False

        return True

    def _purge_html_soup(self, soup, html_dir: Path, temp_root: Path,
                         converted_images: dict, deleted_images: set,
                         cover_rels: set, cover_dimensions: dict):
        """
        Elimina scripts, estilos, CSS externos (<link rel="stylesheet">), iframes y multimedia.
        Reescribe únicamente imágenes efectivamente convertidas y elimina las etiquetas de imágenes borradas.
        """
        for tag in soup(["script", "style", "iframe", "base", "canvas", "video", "audio"]):
            tag.decompose()

        for link_tag in list(soup.find_all('link')):
            rel_attr = link_tag.get('rel') or []
            if isinstance(rel_attr, str):
                rel_tokens = rel_attr.lower().split()
            else:
                rel_tokens = [r.lower() for r in rel_attr]
            href = (link_tag.get('href') or '').lower()
            if 'stylesheet' in rel_tokens or href.split('?')[0].endswith('.css'):
                link_tag.decompose()

        for tag in soup.find_all(True):
            if tag.has_attr('style'):
                del tag['style']
            if tag.has_attr('class'):
                del tag['class']

        for tag in list(soup.find_all('img')):
            src = tag.get('src', '')
            if not src:
                continue
            rel = _resolve_rel_posix(html_dir, src, temp_root)
            if rel in deleted_images:
                tag.decompose()
                continue
            if rel in converted_images:
                new_ext = Path(converted_images[rel]).suffix
                tag['src'] = _replace_ref_ext(src, new_ext)

        for tag in list(soup.find_all('image')):
            decomposed = False
            for attr in ('xlink:href', 'href', 'src'):
                val = tag.get(attr, '')
                if not val:
                    continue
                rel = _resolve_rel_posix(html_dir, val, temp_root)
                if rel in deleted_images:
                    tag.decompose()
                    decomposed = True
                    break
                if rel in converted_images:
                    new_ext = Path(converted_images[rel]).suffix
                    tag[attr] = _replace_ref_ext(val, new_ext)
                    if rel in cover_rels and rel in cover_dimensions:
                        cw, ch = cover_dimensions[rel]
                        tag['width'] = str(cw)
                        tag['height'] = str(ch)
                        svg_parent = tag.find_parent('svg')
                        if svg_parent:
                            if svg_parent.has_attr('viewbox'):
                                del svg_parent['viewbox']
                            svg_parent['viewBox'] = f"0 0 {cw} {ch}"
                            svg_parent['width'] = "100%"
                            svg_parent['height'] = "100%"
            if decomposed:
                continue

        return soup

    def _optimize_and_split_html(self, file_path: str, temp_root: Path,
                                 converted_images: dict, deleted_images: set,
                                 cover_rels: set, cover_dimensions: dict):
        """
        Repara mojibake, purga HTML, elimina páginas en blanco y divide capítulos > 300 KB
        por tamaño real en bytes en una sola pasada (_part2, _part3, ...).
        Devuelve (is_empty_deleted: bool, split_parts_rels: list[str]).
        """
        path_obj = Path(file_path)

        try:
            with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
                content = f.read()

            content = clean_mojibake_and_typography(content)
            soup, is_xml = self._parse_html_preserving_xml(content)
            soup = self._purge_html_soup(
                soup, path_obj.parent, temp_root,
                converted_images, deleted_images, cover_rels, cover_dimensions
            )

            if self._is_empty_or_blank_html(soup, path_obj, temp_root, cover_rels, deleted_images):
                try:
                    os.remove(file_path)
                except OSError:
                    pass
                return True, []

            purged_bytes = str(soup).encode('utf-8')
            split_rels = []

            if len(purged_bytes) > self.max_html_size and soup.body:
                children = list(soup.body.find_all(recursive=False))

                while len(children) == 1 and children[0].name in ('div', 'section', 'article', 'main'):
                    children[0].unwrap()
                    children = list(soup.body.find_all(recursive=False))

                if len(children) > 1:
                    head_tag = soup.find('head')
                    head_html = str(head_tag) if head_tag else '<head></head>'
                    overhead = len(head_html.encode('utf-8')) + 512
                    chunk_budget = max(32 * 1024, int(self.max_html_size * 0.92) - overhead)

                    chunks = []
                    current_chunk = []
                    current_bytes = 0

                    for child in children:
                        child_bytes = len(str(child).encode('utf-8')) + 2
                        if current_chunk and (current_bytes + child_bytes > chunk_budget):
                            chunks.append(current_chunk)
                            current_chunk = [child]
                            current_bytes = child_bytes
                        else:
                            current_chunk.append(child)
                            current_bytes += child_bytes

                    if current_chunk:
                        chunks.append(current_chunk)

                    if len(chunks) > 1:
                        parser_for_parts = 'xml' if is_xml else HTML_PARSER
                        for part_idx, chunk_nodes in enumerate(chunks[1:], start=2):
                            part_name = f"{path_obj.stem}_part{part_idx}{path_obj.suffix}"
                            part_path = path_obj.with_name(part_name)

                            if is_xml:
                                template = (
                                    f'<?xml version="1.0" encoding="utf-8"?>'
                                    f'<!DOCTYPE html>'
                                    f'<html xmlns="http://www.w3.org/1999/xhtml">'
                                    f'{head_html}<body></body></html>'
                                )
                            else:
                                template = f'<!DOCTYPE html><html>{head_html}<body></body></html>'

                            part_soup = BeautifulSoup(template, parser_for_parts)
                            for node in chunk_nodes:
                                part_soup.body.append(node.extract())

                            with open(part_path, 'w', encoding='utf-8', newline='\n') as f_part:
                                f_part.write(str(part_soup))

                            part_rel = part_path.resolve().relative_to(temp_root.resolve()).as_posix()
                            split_rels.append(part_rel)

            with open(file_path, 'w', encoding='utf-8', newline='\n') as f:
                f.write(str(soup))

            return False, split_rels

        except Exception as e:
            logging.warning("[HTML SKIP] %s: %s", file_path, e)
            return False, []

    def _update_opf(self, opf_path: str, temp_root: Path,
                    converted_images: dict, deleted_paths: set,
                    split_map: dict):
        """Actualiza content.opf en una única pasada (borrados, imágenes convertidas y splits)."""
        if not opf_path or not os.path.isfile(opf_path):
            return

        opf_dir = Path(opf_path).parent

        try:
            if _LXML_AVAILABLE and _lxml_etree is not None:
                etree = _lxml_etree
                tree = etree.parse(opf_path)
                root_el = tree.getroot()
                opf_ns = root_el.nsmap.get(None, 'http://www.idpf.org/2007/opf')
                ns = f'{{{opf_ns}}}' if opf_ns else ''

                manifest = root_el.find(f'{ns}manifest')
                spine = root_el.find(f'{ns}spine')

                if manifest is not None:
                    removed_ids = set()
                    existing_ids = {item.get('id') for item in manifest if item.get('id')}

                    for item in list(manifest):
                        href = item.get('href', '')
                        rel = _resolve_rel_posix(opf_dir, href, temp_root)
                        if rel in deleted_paths:
                            item_id = item.get('id')
                            if item_id:
                                removed_ids.add(item_id)
                            manifest.remove(item)
                            continue
                        if rel in converted_images:
                            new_ext = Path(converted_images[rel]).suffix.lower()
                            item.set('href', _replace_ref_ext(href, new_ext))
                            item.set('media-type', 'image/jpeg' if new_ext == '.jpg' else 'image/bmp')

                    if spine is not None and removed_ids:
                        for itemref in list(spine):
                            if itemref.get('idref') in removed_ids:
                                spine.remove(itemref)

                    for orig_rel, part_rels in split_map.items():
                        orig_item = None
                        for item in manifest:
                            if _resolve_rel_posix(opf_dir, item.get('href', ''), temp_root) == orig_rel:
                                orig_item = item
                                break
                        if orig_item is None:
                            continue

                        orig_href = orig_item.get('href', '')
                        orig_id = orig_item.get('id', 'item')
                        media_type = orig_item.get('media-type', 'application/xhtml+xml')

                        insert_item_idx = list(manifest).index(orig_item) + 1
                        spine_idx = None
                        if spine is not None:
                            for idx_s, itemref in enumerate(list(spine)):
                                if itemref.get('idref') == orig_id:
                                    spine_idx = idx_s + 1
                                    break

                        for part_num, part_rel in enumerate(part_rels, start=2):
                            part_filename = Path(part_rel).name
                            part_href = _replace_ref_filename(orig_href, part_filename)
                            part_id = f"{orig_id}_part{part_num}"
                            while part_id in existing_ids:
                                part_id += "_x"
                            existing_ids.add(part_id)

                            new_item = etree.Element(f'{ns}item')
                            new_item.set('id', part_id)
                            new_item.set('href', part_href)
                            new_item.set('media-type', media_type)
                            manifest.insert(insert_item_idx, new_item)
                            insert_item_idx += 1

                            if spine is not None and spine_idx is not None:
                                new_ref = etree.Element(f'{ns}itemref')
                                new_ref.set('idref', part_id)
                                spine.insert(spine_idx, new_ref)
                                spine_idx += 1

                tree.write(opf_path, xml_declaration=True, encoding='UTF-8', pretty_print=True)
            else:
                with open(opf_path, 'r', encoding='utf-8', errors='ignore') as f:
                    soup = BeautifulSoup(f.read(), 'xml')

                manifest = soup.find('manifest')
                spine = soup.find('spine')
                if manifest:
                    removed_ids = set()
                    existing_ids = {item.get('id') for item in manifest.find_all('item') if item.get('id')}

                    for item in list(manifest.find_all('item')):
                        href = item.get('href', '')
                        rel = _resolve_rel_posix(opf_dir, href, temp_root)
                        if rel in deleted_paths:
                            item_id = item.get('id')
                            if item_id:
                                removed_ids.add(item_id)
                            item.decompose()
                            continue
                        if rel in converted_images:
                            new_ext = Path(converted_images[rel]).suffix.lower()
                            item['href'] = _replace_ref_ext(href, new_ext)
                            item['media-type'] = 'image/jpeg' if new_ext == '.jpg' else 'image/bmp'

                    if spine and removed_ids:
                        for itemref in list(spine.find_all('itemref')):
                            if itemref.get('idref') in removed_ids:
                                itemref.decompose()

                    for orig_rel, part_rels in split_map.items():
                        orig_item = None
                        for item in manifest.find_all('item'):
                            if _resolve_rel_posix(opf_dir, item.get('href', ''), temp_root) == orig_rel:
                                orig_item = item
                                break
                        if not orig_item:
                            continue

                        orig_href = orig_item.get('href', '')
                        orig_id = orig_item.get('id', 'item')
                        media_type = orig_item.get('media-type', 'application/xhtml+xml')

                        anchor_item = orig_item
                        anchor_spine = spine.find('itemref', idref=orig_id) if spine else None

                        for part_num, part_rel in enumerate(part_rels, start=2):
                            part_filename = Path(part_rel).name
                            part_href = _replace_ref_filename(orig_href, part_filename)
                            part_id = f"{orig_id}_part{part_num}"
                            while part_id in existing_ids:
                                part_id += "_x"
                            existing_ids.add(part_id)

                            new_el = soup.new_tag('item', href=part_href, id=part_id, **{'media-type': media_type})
                            anchor_item.insert_after(new_el)
                            anchor_item = new_el

                            if anchor_spine:
                                new_ref = soup.new_tag('itemref', idref=part_id)
                                anchor_spine.insert_after(new_ref)
                                anchor_spine = new_ref

                with open(opf_path, 'w', encoding='utf-8') as f:
                    f.write(str(soup))
        except Exception as e:
            logging.warning('[OPF ERROR] %s: %s', opf_path, e)

    def _patch_ncx(self, temp_dir: str, temp_root: Path, deleted_html_rels: set, split_map: dict):
        if not deleted_html_rels and not split_map:
            return

        ncx_path = None
        for root_dir, _, files in os.walk(temp_dir):
            for file in files:
                if file.lower().endswith('.ncx'):
                    ncx_path = os.path.join(root_dir, file)
                    break
            if ncx_path:
                break
        if not ncx_path:
            return

        ncx_dir = Path(ncx_path).parent

        try:
            if _LXML_AVAILABLE and _lxml_etree is not None:
                etree = _lxml_etree
                tree = etree.parse(ncx_path)
                root_el = tree.getroot()
                ncx_ns = root_el.nsmap.get(None, 'http://www.daisy.org/z3986/2005/ncx/')
                ns = f'{{{ncx_ns}}}' if ncx_ns else ''

                if deleted_html_rels:
                    for nav_point in list(root_el.findall(f'.//{ns}navPoint')):
                        content_el = nav_point.find(f'{ns}content')
                        if content_el is None:
                            continue
                        rel = _resolve_rel_posix(ncx_dir, content_el.get('src', ''), temp_root)
                        if rel in deleted_html_rels:
                            parent = nav_point.getparent()
                            if parent is not None:
                                parent.remove(nav_point)

                for orig_rel, part_rels in split_map.items():
                    for nav_point in root_el.findall(f'.//{ns}navPoint'):
                        content_el = nav_point.find(f'{ns}content')
                        if content_el is None:
                            continue
                        src = content_el.get('src', '')
                        if _resolve_rel_posix(ncx_dir, src, temp_root) != orig_rel:
                            continue

                        label_el = nav_point.find(f'{ns}navLabel/{ns}text')
                        orig_label = label_el.text if label_el is not None else Path(orig_rel).name
                        parent = nav_point.getparent()
                        if parent is None:
                            break
                        insert_idx = list(parent).index(nav_point) + 1

                        for part_num, part_rel in enumerate(part_rels, start=2):
                            part_filename = Path(part_rel).name
                            new_nav = etree.Element(f'{ns}navPoint')
                            new_nav.set('id', f"{nav_point.get('id', 'navPoint')}_part{part_num}")
                            lbl = etree.SubElement(new_nav, f'{ns}navLabel')
                            txt = etree.SubElement(lbl, f'{ns}text')
                            suffix_lbl = "(cont.)" if len(part_rels) == 1 else f"(part {part_num})"
                            txt.text = f'{orig_label} {suffix_lbl}'
                            cnt = etree.SubElement(new_nav, f'{ns}content')
                            cnt.set('src', _replace_ref_filename(src, part_filename))
                            parent.insert(insert_idx, new_nav)
                            insert_idx += 1
                        break

                for i, np in enumerate(root_el.findall(f'.//{ns}navPoint'), start=1):
                    np.set('playOrder', str(i))

                tree.write(ncx_path, xml_declaration=True, encoding='UTF-8', pretty_print=True)
            else:
                with open(ncx_path, 'r', encoding='utf-8', errors='ignore') as f:
                    soup = BeautifulSoup(f.read(), 'xml')

                if deleted_html_rels:
                    for nav_point in list(soup.find_all('navPoint')):
                        content_el = nav_point.find('content')
                        if content_el and _resolve_rel_posix(ncx_dir, content_el.get('src', ''), temp_root) in deleted_html_rels:
                            nav_point.decompose()

                for orig_rel, part_rels in split_map.items():
                    for nav_point in soup.find_all('navPoint'):
                        content_el = nav_point.find('content')
                        if not content_el:
                            continue
                        src = content_el.get('src', '')
                        if _resolve_rel_posix(ncx_dir, src, temp_root) != orig_rel:
                            continue

                        label_el = nav_point.find('text')
                        orig_label = label_el.string if label_el else Path(orig_rel).name
                        anchor_nav = nav_point

                        for part_num, part_rel in enumerate(part_rels, start=2):
                            part_filename = Path(part_rel).name
                            new_nav = soup.new_tag('navPoint', id=f"{nav_point.get('id', 'navPoint')}_part{part_num}")
                            lbl = soup.new_tag('navLabel')
                            txt = soup.new_tag('text')
                            suffix_lbl = "(cont.)" if len(part_rels) == 1 else f"(part {part_num})"
                            txt.string = f'{orig_label} {suffix_lbl}'
                            lbl.append(txt)
                            new_nav.append(lbl)
                            cnt = soup.new_tag('content', src=_replace_ref_filename(src, part_filename))
                            new_nav.append(cnt)
                            anchor_nav.insert_after(new_nav)
                            anchor_nav = new_nav
                        break

                for i, np in enumerate(soup.find_all('navPoint'), start=1):
                    np['playOrder'] = str(i)

                with open(ncx_path, 'w', encoding='utf-8') as f:
                    f.write(str(soup))
        except Exception as e:
            logging.warning('[NCX ERROR] %s: %s', ncx_path, e)

    def _patch_nav(self, temp_dir: str, temp_root: Path, deleted_html_rels: set, split_map: dict):
        if not deleted_html_rels and not split_map:
            return

        nav_candidates = []
        for root_dir, _, files in os.walk(temp_dir):
            for file in files:
                if file.lower() in ('nav.xhtml', 'nav.html', 'toc.xhtml', 'toc.html'):
                    nav_candidates.append(os.path.join(root_dir, file))

        for nav_path in nav_candidates:
            try:
                with open(nav_path, 'r', encoding='utf-8', errors='ignore') as f:
                    content = f.read()

                if '<nav' not in content.lower():
                    continue

                nav_dir = Path(nav_path).parent
                soup, is_xml = self._parse_html_preserving_xml(content)
                parser_used = 'xml' if is_xml else HTML_PARSER
                modified = False

                if deleted_html_rels:
                    for a_tag in list(soup.find_all('a')):
                        rel = _resolve_rel_posix(nav_dir, a_tag.get('href', ''), temp_root)
                        if rel in deleted_html_rels:
                            parent_li = a_tag.find_parent('li')
                            if parent_li and not parent_li.find('ol') and not parent_li.find('ul'):
                                parent_li.decompose()
                                modified = True

                for orig_rel, part_rels in split_map.items():
                    for a_tag in soup.find_all('a'):
                        href = a_tag.get('href', '')
                        if _resolve_rel_posix(nav_dir, href, temp_root) != orig_rel:
                            continue
                        parent_li = a_tag.find_parent('li')
                        if not parent_li:
                            continue
                        anchor_li = parent_li
                        base_text = a_tag.get_text()
                        for part_num, part_rel in enumerate(part_rels, start=2):
                            part_filename = Path(part_rel).name
                            suffix_lbl = "(cont.)" if len(part_rels) == 1 else f"(part {part_num})"
                            new_li = BeautifulSoup(
                                f'<li><a href="{_replace_ref_filename(href, part_filename)}">'
                                f'{base_text} {suffix_lbl}</a></li>',
                                parser_used
                            ).find('li')
                            if new_li:
                                anchor_li.insert_after(new_li)
                                anchor_li = new_li
                                modified = True
                        break

                if modified:
                    with open(nav_path, 'w', encoding='utf-8') as f:
                        f.write(str(soup))
            except Exception as e:
                logging.warning('[NAV ERROR] %s: %s', nav_path, e)

    def process_epub_file(self, input_path, output_path):
        input_file = Path(input_path)
        output_file = Path(output_path)

        if not zipfile.is_zipfile(input_file):
            raise ValueError("El archivo no es un EPUB/ZIP válido.")

        self.progress_callback("Validando y extrayendo archivo EPUB...", 10)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp_dir:
            temp_root = Path(temp_dir).resolve()

            with zipfile.ZipFile(input_file, 'r') as zf:
                if self._has_drm(zf):
                    raise ValueError("El archivo EPUB está protegido con DRM y no puede optimizarse.")
                self._safe_extract_zip(zf, temp_dir)

            opf_path = self._find_opf_path(temp_dir)
            cover_rels = self._extract_cover_rels(opf_path, temp_root)

            image_tasks = []
            html_tasks = []
            assets_to_delete = []

            for root_dir, _, files in os.walk(temp_dir):
                for file in files:
                    full_path = os.path.join(root_dir, file)
                    ext = Path(file).suffix.lower()
                    if ext in HTML_EXTS:
                        html_tasks.append(full_path)
                    elif ext in IMAGE_EXTS:
                        image_tasks.append(full_path)
                    elif ext in FONT_EXTS or ext == '.css':
                        assets_to_delete.append(full_path)

            deleted_paths = set()
            for asset_path in assets_to_delete:
                rel = Path(asset_path).resolve().relative_to(temp_root).as_posix()
                try:
                    os.remove(asset_path)
                    deleted_paths.add(rel)
                except OSError:
                    pass

            self.progress_callback(f"Optimizando {len(image_tasks)} imágenes...", 30)
            workers = min(8, os.cpu_count() or 2)

            def optimize_wrapper(path):
                rel = Path(path).resolve().relative_to(temp_root).as_posix()
                is_cover = rel in cover_rels
                return self._optimize_image(path, is_cover=is_cover, temp_root=temp_root)

            converted_images = {}
            deleted_images = set()
            cover_dimensions = {}

            if image_tasks:
                with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
                    results = list(executor.map(optimize_wrapper, image_tasks))
                for res in results:
                    if res['status'] == 'optimized':
                        converted_images[res['orig_rel']] = res['new_rel']
                        if res['dims']:
                            cover_dimensions[res['orig_rel']] = res['dims']
                    elif res['status'] in ('deleted', 'deleted_blank_or_black'):
                        deleted_images.add(res['orig_rel'])
                        deleted_paths.add(res['orig_rel'])

            self.progress_callback("Purgando CSS, reparando mojibake, eliminando páginas vacías y dividiendo capítulos > 300KB...", 65)
            deleted_html_rels = set()
            split_map = {}

            for html_path in sorted(html_tasks):
                orig_rel = Path(html_path).resolve().relative_to(temp_root).as_posix()
                was_empty, part_rels = self._optimize_and_split_html(
                    html_path, temp_root,
                    converted_images, deleted_images,
                    cover_rels, cover_dimensions
                )
                if was_empty:
                    deleted_html_rels.add(orig_rel)
                    deleted_paths.add(orig_rel)
                elif part_rels:
                    split_map[orig_rel] = part_rels

            self.progress_callback("Sincronizando manifiesto OPF y tablas TOC...", 85)
            self._update_opf(opf_path, temp_root, converted_images, deleted_paths, split_map)
            self._patch_ncx(temp_dir, temp_root, deleted_html_rels, split_map)
            self._patch_nav(temp_dir, temp_root, deleted_html_rels, split_map)

            self.progress_callback("Reempaquetando EPUB optimizado...", 95)
            tmp_out = output_file.parent / f".{output_file.name}.tmp"
            try:
                with zipfile.ZipFile(tmp_out, 'w', zipfile.ZIP_DEFLATED) as zf:
                    mimetype_path = os.path.join(temp_dir, 'mimetype')
                    if os.path.exists(mimetype_path):
                        zf.write(mimetype_path, 'mimetype', compress_type=zipfile.ZIP_STORED)

                    for root, _, files in os.walk(temp_dir):
                        for file in files:
                            if file == 'mimetype' and root == temp_dir:
                                continue
                            file_path = os.path.join(root, file)
                            arcname = Path(file_path).relative_to(temp_dir).as_posix()
                            zf.write(file_path, arcname)
                os.replace(str(tmp_out), str(output_file))
            except Exception:
                if tmp_out.exists():
                    try:
                        tmp_out.unlink()
                    except OSError:
                        pass
                raise

            self.progress_callback("¡Optimización finalizada con éxito!", 100)
            return output_file

    def optimize_wallpaper_file(self, input_path, output_path):
        """Optimiza una imagen individual para wallpaper en formato BMP 24b a 4 grises."""
        with Image.open(input_path) as raw_img:
            img = ImageOps.exif_transpose(raw_img) if ImageOps else raw_img
            img.thumbnail((self.max_width, self.max_height), Image.Resampling.LANCZOS)

            if img.mode in ('RGBA', 'LA', 'PA') or (img.mode == 'P' and 'transparency' in img.info):
                background = Image.new('RGB', img.size, (255, 255, 255))
                if img.mode in ('P', 'PA'):
                    img = img.convert('RGBA')
                background.paste(img, mask=img.split()[-1])
                img = background

            pal_img = create_4gray_palette_image()
            out = img.convert('L').convert('RGB').quantize(
                palette=pal_img, dither=Image.Dither.FLOYDSTEINBERG
            ).convert('RGB')
            out.save(output_path, 'BMP')
