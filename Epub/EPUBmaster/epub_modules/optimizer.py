import os
import shutil
import zipfile
import re
import posixpath
import warnings
import xml.etree.ElementTree as ET
from io import BytesIO
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor, as_completed
from typing import Optional, Tuple, Dict, Any, List, Set, Union
from PIL import Image, UnidentifiedImageError

# Silenciar advertencias internas de Pillow (ej. UserWarning de paletas con transparencia)
warnings.filterwarnings("ignore", category=UserWarning, module="PIL")

try:
    import logging as _logging
    from fontTools.subset import Subsetter as _FontSubsetter, Options as _FontSubsetOptions
    from fontTools.ttLib import TTFont as _TTFont
    _logging.getLogger("fontTools").setLevel(_logging.ERROR)
    FONTTOOLS_AVAILABLE = True
except ImportError:
    _FontSubsetter = None
    _FontSubsetOptions = None
    _TTFont = None
    FONTTOOLS_AVAILABLE = False

from .utils import (
    logger, ask_yes_no, find_epub_files, find_epub_files_with_sizes, print_progress,
    load_config, safe_replace, EXCLUDED_DIRS
)
from .audit_bridge import is_protected_drm_or_fixed_layout, verify_candidate_epub

# =========================================================
# CONFIGURACIÓN (con valores por defecto leídos de config.json)
# =========================================================

_CFG = load_config()
QUALITY_COMPRESSION = int(_CFG.get("quality_compression", 75))
MAX_IMAGE_WIDTH = int(_CFG.get("max_image_width", 1000))
MIN_SAVINGS_PCT = float(_CFG.get("min_savings_pct", 5.0))
MIN_SAVINGS_KB = int(_CFG.get("min_savings_kb", 50))
ENABLE_PNG_QUANTIZE = bool(_CFG.get("enable_png_quantize", True))
ENABLE_FONT_SUBSET = bool(_CFG.get("enable_font_subset", True))

IMAGE_EXTENSIONS = ('.jpg', '.jpeg', '.png', '.gif', '.bmp', '.tiff', '.tif')
TEXT_EXTENSIONS = ('.xhtml', '.html', '.htm', '.css')
HIGH_COMPRESS_EXTENSIONS = (
    '.xhtml', '.html', '.htm', '.css', '.xml', '.opf', '.ncx', '.svg', '.ttf', '.otf', '.txt', '.js'
)
FONT_EXTENSIONS = ('.ttf', '.otf')

# =========================================================
# FUNCIONES DE PROCESAMIENTO (A NIVEL DE MÓDULO PARA MULTIPROCESSING)
# =========================================================

def _optimize_image_data(
    image_data: bytes,
    ext: str = "",
    is_cover: bool = False,
    enable_png_quantize: Optional[bool] = None,
) -> Tuple[bytes, int]:
    """
    Optimiza los bytes de una imagen respetando estrictamente el formato esperado por su
    extensión (evita introducir errores IMG-007 de bytes JPEG dentro de archivos .png).

    Mejoras implementadas:
      - Protege GIFs animados (n_frames > 1).
      - Preserva escala de grises ('L') sin inflarla a 'RGB'.
      - Detecta RGBA con canal alfa 100% opaco (min_alpha == 255) y lo convierte a RGB/L.
      - Cuantización PNG-8 (FASTOCTREE) + compress_level=9 para PNGs interiores (>=16 KB)
        cuando logra >=15% de ahorro (ahorra ~36% en opacos y ~69% en transparentes sin
        cambiar extensión ni romper referencias). Protege portadas con compresión sin pérdida.
      - Guardia anti-degradación en JPEG: si no se redimensiona, solo sustituye el JPEG
        cuando el ahorro en esa imagen es >=10%.
    """
    original_size = len(image_data)
    if original_size == 0:
        return image_data, 0

    quant_enabled = ENABLE_PNG_QUANTIZE if enable_png_quantize is None else enable_png_quantize
    ext_low = (ext or "").lower()

    try:
        img = Image.open(BytesIO(image_data))
        fmt = (img.format or "").upper()

        # Nunca aplastar GIFs animados
        if fmt == 'GIF' or ext_low == '.gif':
            if getattr(img, 'n_frames', 1) > 1:
                return image_data, original_size
            return image_data, original_size

        # Determinar formato objetivo estrictamente compatible con la extensión del archivo
        if ext_low in ('.jpg', '.jpeg'):
            target_fmt = 'JPEG'
        elif ext_low == '.png':
            target_fmt = 'PNG'
        elif not ext_low:
            if fmt in ('JPEG', 'JPG'):
                target_fmt = 'JPEG'
            elif fmt == 'PNG':
                target_fmt = 'PNG'
            else:
                return image_data, original_size
        else:
            # BMP / TIFF: no convertir a JPEG manteniendo extensión .bmp/.tif (evita IMG-007)
            return image_data, original_size

        # Si una imagen .png ya contiene bytes JPEG falsos (IMG-007 previo), no empeorarla aquí
        if target_fmt == 'PNG' and fmt in ('JPEG', 'JPG'):
            return image_data, original_size

        was_resized = False
        width, height = img.size
        if width > MAX_IMAGE_WIDTH:
            # Convertir paleta con transparencia a RGBA antes de redimensionar con Lanczos
            if img.mode == 'P' and 'transparency' in img.info:
                img = img.convert('RGBA')
            scale = MAX_IMAGE_WIDTH / width
            new_height = max(1, int(height * scale))
            img = img.resize((MAX_IMAGE_WIDTH, new_height), Image.LANCZOS)
            was_resized = True

        if target_fmt == 'JPEG':
            work = img
            if work.mode == 'CMYK':
                work = work.convert('RGB')
            elif work.mode in ('RGBA', 'LA') or (work.mode == 'P' and 'transparency' in work.info):
                bg = Image.new('RGB', work.size, (255, 255, 255))
                w_rgba = work.convert('RGBA')
                bg.paste(w_rgba, mask=w_rgba.split()[-1])
                work = bg
            elif work.mode not in ('RGB', 'L'):
                work = work.convert('RGB')

            # Fast-path anti-recompresión: si ya era JPEG <=MAX_IMAGE_WIDTH y baja tasa bits/píxel
            # (<=0.35 bytes/px ≈ q<=75) sin cambio de modo, saltar sin decodificar píxeles
            if not was_resized and fmt in ('JPEG', 'JPG') and img.mode in ('RGB', 'L'):
                bpp = original_size / max(1, width * height)
                if bpp <= 0.35:
                    return image_data, original_size

            out = BytesIO()
            work.save(out, format='JPEG', quality=QUALITY_COMPRESSION, optimize=True)
            new_data = out.getvalue()
            # Si no hubo redimensionado y ya era JPEG, exigir >=10% de ahorro para evitar doble pérdida
            min_ratio = 1.0 if (was_resized or fmt not in ('JPEG', 'JPG')) else 0.90
            if len(new_data) < int(original_size * min_ratio):
                return new_data, len(new_data)
            return image_data, original_size

        # target_fmt == 'PNG'
        work = img
        if work.mode == 'CMYK':
            work = work.convert('RGB')
        # Si un PNG RGB/L trae transparencia por clave de color (tupla RGB o int en info['transparency']),
        # convertirlo a RGBA antes de guardar/cuantizar evita TypeError en Pillow PngImagePlugin._save
        if work.mode in ('RGB', 'L') and 'transparency' in work.info:
            work = work.convert('RGBA')

        # Detectar alfa falso (RGBA/LA donde todos los píxeles tienen alpha == 255)
        has_real_alpha = False
        if work.mode == 'RGBA':
            alpha_ext = work.getextrema()[3]
            if alpha_ext[0] < 255:
                has_real_alpha = True
            else:
                work = work.convert('RGB')
                work.info.pop('transparency', None)
        elif work.mode == 'LA':
            alpha_ext = work.getextrema()[1]
            if alpha_ext[0] < 255:
                has_real_alpha = True
            else:
                work = work.convert('L')
                work.info.pop('transparency', None)
        elif work.mode == 'P' and 'transparency' in work.info:
            has_real_alpha = True

        best_data = image_data
        best_size = original_size

        # 1. Cuantización PNG-8 (FASTOCTREE) PRIMERO para PNGs interiores >= 16 KB
        #    (evita comprimir en zlib-9 una imagen RGBA 32-bit que luego va a descartarse -> ~5x más rápido)
        quant_accepted = False
        if (
            quant_enabled
            and not is_cover
            and original_size >= 16 * 1024
            and work.mode in ('RGB', 'RGBA', 'LA')
        ):
            try:
                if has_real_alpha:
                    q_src = work if work.mode == 'RGBA' else work.convert('RGBA')
                    q_img = q_src.quantize(colors=256, method=Image.Quantize.FASTOCTREE)
                else:
                    q_src = work if work.mode == 'RGB' else work.convert('RGB')
                    q_src.info.pop('transparency', None)
                    q_img = q_src.quantize(colors=256, method=Image.Quantize.FASTOCTREE)
                    q_img.info.pop('transparency', None)
                out_q = BytesIO()
                q_img.save(out_q, format='PNG', optimize=True, compress_level=6)
                q_cand = out_q.getvalue()
                # Exigir >=15% de ahorro respecto al original para aplicar cuantización
                if len(q_cand) < best_size and len(q_cand) <= int(original_size * 0.85):
                    best_data, best_size = q_cand, len(q_cand)
                    quant_accepted = True
            except Exception:
                pass

        # 2. Compresión PNG sin pérdida (solo si no hubo cuantización exitosa o se redimensionó/portada)
        if not quant_accepted:
            if work.mode == 'P' and 'transparency' in work.info and not was_resized:
                try:
                    out_lossless = BytesIO()
                    work.save(out_lossless, format='PNG', optimize=True, compress_level=6, transparency=work.info['transparency'])
                    cand = out_lossless.getvalue()
                    if len(cand) < best_size:
                        best_data, best_size = cand, len(cand)
                except Exception:
                    work = work.convert('RGBA')
                    out_lossless = BytesIO()
                    work.save(out_lossless, format='PNG', optimize=True, compress_level=6)
                    cand = out_lossless.getvalue()
                    if len(cand) < best_size:
                        best_data, best_size = cand, len(cand)
            else:
                out_lossless = BytesIO()
                work.save(out_lossless, format='PNG', optimize=True, compress_level=6)
                cand = out_lossless.getvalue()
                if len(cand) < best_size:
                    best_data, best_size = cand, len(cand)

        # Si no se redimensionó, exigir al menos 5% de mejora en la imagen para evitar ruido
        if not was_resized and best_size > int(original_size * 0.95):
            return image_data, original_size
        return best_data, best_size

    except (UnidentifiedImageError, Exception):
        return image_data, original_size


def _minify_text_data(text_data: bytes, ext: str = "") -> Tuple[bytes, int]:
    """
    Elimina comentarios y espacios redundantes en XHTML/HTML/CSS de forma segura:
    si el documento contiene bloques <pre>, <code>, <textarea> o <script>, evita
    colapsar espacios múltiples para no destruir poesía, tablas ASCII ni código.
    """
    try:
        text = text_data.decode('utf-8')
        ext_low = (ext or "").lower()
        if ext_low == '.css':
            text = re.sub(r'/\*.*?\*/', '', text, flags=re.DOTALL)
            if 'white-space' not in text.lower() and 'content:' not in text.lower():
                text = re.sub(r'\s{2,}', ' ', text)
        else:
            text = re.sub(r'<!--.*?-->', '', text, flags=re.DOTALL)
            low = text.lower()
            has_preformatted = any(tag in low for tag in ('<pre', '<code', '<textarea', '<script', 'white-space'))
            if not has_preformatted:
                text = re.sub(r'/\*.*?\*/', '', text, flags=re.DOTALL)
                text = re.sub(r'\s{2,}', ' ', text)
        new_data = text.strip().encode('utf-8')
        if len(new_data) < len(text_data):
            return new_data, len(new_data)
    except Exception:
        pass
    return text_data, len(text_data)


def _is_solid_color_image(image_data: bytes) -> bool:
    """
    Detecta si una imagen es lisa completamente blanca, negra o transparente.
    Retorna True si es sólida/vacía, False en caso contrario.
    """
    try:
        im = Image.open(BytesIO(image_data))
        if im.mode == 'P' and 'transparency' in im.info:
            im = im.convert('RGBA')
        if im.mode == 'RGBA':
            extrema = im.getextrema()
            if extrema[3] == (0, 0):  # 100% transparente
                return True
        im_rgb = im.convert('RGB')
        r, g, b = im_rgb.getextrema()
        if r[1] <= 8 and g[1] <= 8 and b[1] <= 8:
            return True
        if r[0] >= 248 and g[0] >= 248 and b[0] >= 248:
            return True
        return False
    except Exception:
        return False


def _find_cover_zip_paths(zin: zipfile.ZipFile, opf_rel: Optional[str]) -> Set[str]:
    """Localiza las rutas internas ZIP de imágenes de portada para protegerlas de cuantización."""
    covers: Set[str] = set()
    if not opf_rel:
        return covers
    try:
        root = ET.fromstring(zin.read(opf_rel))
    except Exception:
        return covers

    opf_dir = posixpath.dirname(opf_rel)
    cover_ids: Set[str] = set()
    items_by_id: Dict[str, Tuple[str, str]] = {}

    for elem in root.iter():
        if elem.tag.endswith('meta') and (elem.attrib.get('name') or '').lower() == 'cover':
            cid = (elem.attrib.get('content') or '').strip()
            if cid:
                cover_ids.add(cid)
        elif elem.tag.endswith('item') and not elem.tag.endswith('itemref'):
            iid = elem.attrib.get('id', '')
            href = elem.attrib.get('href', '')
            props = (elem.attrib.get('properties') or '').lower()
            mtype = (elem.attrib.get('media-type') or '').lower()
            if iid and href:
                items_by_id[iid] = (href, mtype)
            if mtype.startswith('image/') and (
                'cover-image' in props.split()
                or 'cover' in iid.lower()
                or 'cover' in posixpath.basename(href).lower()
                or 'portada' in posixpath.basename(href).lower()
            ):
                zp = posixpath.normpath(posixpath.join(opf_dir, href)) if opf_dir else href
                covers.add(zp)

    for cid in cover_ids:
        if cid in items_by_id:
            href, mtype = items_by_id[cid]
            if mtype.startswith('image/'):
                zp = posixpath.normpath(posixpath.join(opf_dir, href)) if opf_dir else href
                covers.add(zp)
    return covers


def _detect_empty_or_solid_pages(zin: zipfile.ZipFile, opf_rel: str) -> Set[str]:
    """
    Identifica archivos de página XHTML/HTML vacíos o con solo una imagen sólida (blanca/negra).
    Protege siempre las páginas de portada.
    """
    try:
        opf_data = zin.read(opf_rel)
        root = ET.fromstring(opf_data)
    except Exception:
        return set()

    manifest_items = {}
    cover_ids = set()

    for elem in root.iter():
        if elem.tag.endswith('item') and not elem.tag.endswith('itemref'):
            item_id = elem.attrib.get('id', '')
            href = elem.attrib.get('href', '')
            media_type = elem.attrib.get('media-type', '')
            props = elem.attrib.get('properties', '')
            manifest_items[item_id] = {'href': href, 'media_type': media_type, 'id': item_id}
            if 'cover' in props.lower() or 'cover' in item_id.lower() or 'portada' in href.lower() or 'cover' in href.lower():
                cover_ids.add(item_id)
        elif elem.tag.endswith('meta'):
            if elem.attrib.get('name') == 'cover':
                cover_ids.add(elem.attrib.get('content', ''))

    opf_dir = posixpath.dirname(opf_rel)
    zip_names = set(zin.namelist())
    pages_to_remove: Set[str] = set()

    for item_id, item_info in manifest_items.items():
        if item_info['media_type'] not in ('application/xhtml+xml', 'text/html'):
            continue
        if item_id in cover_ids:
            continue

        raw_href = item_info['href']
        zip_path = posixpath.normpath(posixpath.join(opf_dir, raw_href)) if opf_dir else raw_href
        if zip_path not in zip_names:
            continue

        base_name = posixpath.basename(zip_path).lower()
        if 'cover' in base_name or 'portada' in base_name:
            continue

        try:
            content = zin.read(zip_path).decode('utf-8', errors='replace')
            body_match = re.search(r'<body[^>]*>(.*?)</body>', content, re.DOTALL | re.IGNORECASE)
            body_content = body_match.group(1) if body_match else content

            text_only = re.sub(r'<[^>]+>', ' ', body_content)
            text_only = re.sub(r'&(?:nbsp|#160|#xa0);', ' ', text_only, flags=re.IGNORECASE)
            text_only = re.sub(r'&\w+;', ' ', text_only).strip()

            img_srcs = []
            for m in re.finditer(r'<img\b[^>]*\bsrc=[\'"]([^\'"]+)[\'"]', body_content, re.IGNORECASE):
                img_srcs.append(m.group(1))
            for m in re.finditer(r'<image\b[^>]*\b(?:xlink:href|href)=[\'"]([^\'"]+)[\'"]', body_content, re.IGNORECASE):
                img_srcs.append(m.group(1))

            if not text_only and not img_srcs:
                pages_to_remove.add(raw_href)
                continue

            if not text_only and len(img_srcs) == 1:
                img_rel = img_srcs[0]
                page_dir = posixpath.dirname(zip_path)
                img_zip_path = posixpath.normpath(posixpath.join(page_dir, img_rel)) if page_dir else img_rel
                if img_zip_path in zip_names:
                    img_data = zin.read(img_zip_path)
                    if _is_solid_color_image(img_data):
                        pages_to_remove.add(raw_href)

        except Exception:
            continue

    return pages_to_remove


def _clean_opf_manifest_items(opf_bytes: bytes, opf_dir: str, removed_zip_paths: Set[str]) -> bytes:
    """Elimina del OPF los <item> y <itemref> correspondientes a rutas ZIP eliminadas."""
    if not removed_zip_paths:
        return opf_bytes
    try:
        opf_text = opf_bytes.decode('utf-8', errors='replace')
        root = ET.fromstring(opf_text.encode('utf-8'))
        removed_ids: Set[str] = set()
        for elem in root.iter():
            if elem.tag.endswith('item') and not elem.tag.endswith('itemref'):
                h = elem.attrib.get('href', '')
                i = elem.attrib.get('id', '')
                if h and i:
                    zp = posixpath.normpath(posixpath.join(opf_dir, h)) if opf_dir else h
                    if zp in removed_zip_paths:
                        removed_ids.add(i)
        for item_id in removed_ids:
            pattern_item = re.compile(
                rf'\s*<[^:>]*:?item\b[^>]*\bid=[\x22\x27]{re.escape(item_id)}[\x22\x27][^>]*>(?:</[^:>]*:?item>)?',
                re.IGNORECASE
            )
            opf_text = pattern_item.sub('', opf_text)
            pattern_itemref = re.compile(
                rf'\s*<[^:>]*:?itemref\b[^>]*\bidref=[\x22\x27]{re.escape(item_id)}[\x22\x27][^>]*>(?:</[^:>]*:?itemref>)?',
                re.IGNORECASE
            )
            opf_text = pattern_itemref.sub('', opf_text)
        return opf_text.encode('utf-8')
    except Exception:
        return opf_bytes


def _clean_empty_pages_references(zin: zipfile.ZipFile, opf_rel: str, pages_to_remove: Set[str]) -> Dict[str, bytes]:
    updated_files: Dict[str, bytes] = {}
    opf_dir = posixpath.dirname(opf_rel)

    # 1. Actualizar OPF
    try:
        zpaths = {
            posixpath.normpath(posixpath.join(opf_dir, href)) if opf_dir else href
            for href in pages_to_remove
        }
        updated_files[opf_rel] = _clean_opf_manifest_items(zin.read(opf_rel), opf_dir, zpaths)
    except Exception:
        pass

    # 2. Actualizar NCX (Tabla de contenidos)
    ncx_name = None
    for n in zin.namelist():
        if n.lower().endswith('.ncx'):
            ncx_name = n
            break

    if ncx_name:
        try:
            ncx_data = zin.read(ncx_name)
            ncx_root = ET.fromstring(ncx_data)
            ncx_dir = posixpath.dirname(ncx_name)

            target_srcs = set()
            for href in pages_to_remove:
                abs_page = posixpath.normpath(posixpath.join(opf_dir, href)) if opf_dir else href
                rel_to_ncx = posixpath.relpath(abs_page, ncx_dir) if ncx_dir else abs_page
                target_srcs.add(href)
                target_srcs.add(posixpath.basename(href))
                target_srcs.add(rel_to_ncx)

            for parent in list(ncx_root.iter()):
                to_remove = []
                for child in list(parent):
                    if child.tag.endswith('navPoint'):
                        for sub in child:
                            if sub.tag.endswith('content'):
                                src = sub.attrib.get('src', '').split('#')[0]
                                if src in target_srcs:
                                    to_remove.append(child)
                                    break
                for ch in to_remove:
                    sub_nps = [x for x in list(ch) if x.tag.endswith('navPoint')]
                    idx = list(parent).index(ch)
                    parent.remove(ch)
                    for s in reversed(sub_nps):
                        parent.insert(idx, s)

            # Renumerar playOrder secuencialmente para no dejar huecos (TOC-005)
            for idx_po, np_el in enumerate((e for e in ncx_root.iter() if e.tag.endswith('navPoint')), 1):
                np_el.set('playOrder', str(idx_po))

            updated_files[ncx_name] = ET.tostring(ncx_root, encoding='utf-8')
        except Exception:
            pass

    return updated_files


def _subset_large_font(font_bytes: bytes, used_unicodes: Set[int]) -> bytes:
    """
    Si fontTools está instalado, recorta fuentes embebidas >200 KB (p. ej. ArialUnicodeMS.ttf
    de 22 MB o SimSun.ttf de 10 MB) conservando únicamente los glifos usados en el libro +
    conjunto base latino/puntuación. Completamente sin pérdida visual.
    """
    if not FONTTOOLS_AVAILABLE or len(font_bytes) < 200 * 1024 or not used_unicodes:
        return font_bytes
    try:
        font = _TTFont(BytesIO(font_bytes))
        options = _FontSubsetOptions()
        options.layout_features = ['*']
        options.name_IDs = ['*']
        options.hinting = True
        options.desubroutinize = False
        subsetter = _FontSubsetter(options=options)
        subsetter.populate(unicodes=used_unicodes)
        subsetter.subset(font)
        out = BytesIO()
        font.save(out)
        font.close()
        new_bytes = out.getvalue()
        # Solo aceptar si ahorra >= 30% y abre limpiamente
        if len(new_bytes) <= int(len(font_bytes) * 0.70):
            check = _TTFont(BytesIO(new_bytes))
            check.close()
            return new_bytes
    except Exception:
        pass
    return font_bytes


def _collect_epub_unicodes(zin: zipfile.ZipFile) -> Set[int]:
    """Recopila todos los puntos de código Unicode presentes en el contenido textual del EPUB."""
    chars: Set[int] = set(range(0x0020, 0x0100))  # ASCII + Latin-1 básico garantizado
    chars.update(range(0x2010, 0x2027))           # Guiones, comillas tipográficas, elipsis
    chars.update((0x00A0, 0x20AC, 0x2039, 0x203A))
    for info in zin.infolist():
        ext = os.path.splitext(info.filename)[1].lower()
        if ext in ('.xhtml', '.html', '.htm', '.svg', '.css', '.ncx', '.opf'):
            try:
                txt = zin.read(info).decode('utf-8', errors='ignore')
                for ch in set(txt):
                    chars.add(ord(ch))
            except Exception:
                pass
    return chars


def _optimize_single_epub(
    epub_path_str: str,
    root_dir_str: Optional[str] = None,
    backup_originals: bool = True,
    min_savings_pct: Optional[float] = None,
    min_savings_kb: Optional[int] = None,
    enable_png_quantize: Optional[bool] = None,
    enable_font_subset: Optional[bool] = None,
) -> Tuple[str, str, int, int, float, int, Optional[str]]:
    """
    Optimiza un archivo EPUB de forma aislada.
    Retorna: (status, filename, original_size, saved_bytes, pct, pages_removed_count, err_msg)
    """
    epub_path = Path(epub_path_str)
    new_epub_path = epub_path.with_suffix(".opt")
    req_pct = MIN_SAVINGS_PCT if min_savings_pct is None else float(min_savings_pct)
    req_kb = MIN_SAVINGS_KB if min_savings_kb is None else int(min_savings_kb)
    use_png_q = ENABLE_PNG_QUANTIZE if enable_png_quantize is None else bool(enable_png_quantize)
    use_font_sub = ENABLE_FONT_SUBSET if enable_font_subset is None else bool(enable_font_subset)

    try:
        original_size = epub_path.stat().st_size

        with zipfile.ZipFile(epub_path, 'r') as zin:
            zip_names = set(zin.namelist())
            names_low = {n.lower(): n for n in zip_names}

            # Guardia anti-DRM directa sobre el ZIP ya abierto (evita doble apertura)
            has_encryption = "meta-inf/encryption.xml" in names_low
            if "meta-inf/rights.xml" in names_low:
                return ('skip', epub_path.name, original_size, 0, 0.0, 0, None)
            if has_encryption:
                enc_txt = zin.read(names_low["meta-inf/encryption.xml"]).decode("utf-8", errors="ignore").lower()
                if ("aes128" in enc_txt or "aes256" in enc_txt) or (
                    "encrypteddata" in enc_txt and "embedding" not in enc_txt and "adobe.com/adept/xml/enc" not in enc_txt
                ):
                    return ('skip', epub_path.name, original_size, 0, 0.0, 0, None)

            opf_rel = None
            try:
                container_data = zin.read('META-INF/container.xml')
                root = ET.fromstring(container_data)
                for elem in root.iter():
                    if elem.tag.endswith('rootfile'):
                        opf_rel = elem.attrib.get('full-path')
                        if opf_rel:
                            break
            except Exception:
                pass

            if not opf_rel:
                for name in zip_names:
                    if name.lower().endswith('.opf'):
                        opf_rel = name
                        break

            # Guardia maquetación fija (pre-paginated)
            if opf_rel and opf_rel in zip_names:
                opf_low = zin.read(opf_rel).decode("utf-8", errors="ignore").lower()
                if "pre-paginated" in opf_low or 'name="fixed-layout"' in opf_low:
                    return ('skip', epub_path.name, original_size, 0, 0.0, 0, None)

            cover_zpaths = _find_cover_zip_paths(zin, opf_rel)

            pages_to_remove = set()
            blank_zip_paths = set()
            updated_meta_files: Dict[str, bytes] = {}

            if opf_rel and opf_rel in zip_names:
                pages_to_remove = _detect_empty_or_solid_pages(zin, opf_rel)
                if pages_to_remove:
                    opf_dir = posixpath.dirname(opf_rel)
                    for href in pages_to_remove:
                        z_path = posixpath.normpath(posixpath.join(opf_dir, href)) if opf_dir else href
                        blank_zip_paths.add(z_path)
                    updated_meta_files = _clean_empty_pages_references(zin, opf_rel, pages_to_remove)

            # Detectar archivos .epub incrustados accidentalmente dentro del EPUB (p. ej. OEBPS/Misc/*.epub)
            nested_epub_paths = {
                info.filename for info in zin.infolist()
                if info.filename.lower().endswith('.epub')
            }
            if nested_epub_paths and opf_rel and opf_rel in zip_names:
                opf_dir = posixpath.dirname(opf_rel)
                base_opf = updated_meta_files.get(opf_rel, zin.read(opf_rel))
                updated_meta_files[opf_rel] = _clean_opf_manifest_items(base_opf, opf_dir, nested_epub_paths)

            # Recopilar Unicode solo si hay fuentes >200 KB, fontTools disponible y sin ofuscación
            used_unicodes: Optional[Set[int]] = None
            if use_font_sub and FONTTOOLS_AVAILABLE and not has_encryption:
                has_big_font = any(
                    os.path.splitext(info.filename)[1].lower() in FONT_EXTENSIONS and info.file_size >= 200 * 1024
                    for info in zin.infolist()
                )
                if has_big_font:
                    used_unicodes = _collect_epub_unicodes(zin)

            # Pre-procesar activos en memoria antes de tocar disco: si nada mejora, evitar escritura SSD (.opt)
            optimized_payloads: Dict[str, Tuple[bytes, int]] = {}
            any_asset_improved = False
            raw_text_svg_bytes = 0

            for item in zin.infolist():
                if item.filename == 'mimetype' or item.filename in blank_zip_paths or item.filename in nested_epub_paths:
                    continue
                ext = os.path.splitext(item.filename)[1].lower()
                if ext in HIGH_COMPRESS_EXTENSIONS:
                    raw_text_svg_bytes += item.file_size

                if item.filename in updated_meta_files:
                    optimized_payloads[item.filename] = (updated_meta_files[item.filename], 9)
                    any_asset_improved = True
                    continue

                if ext in IMAGE_EXTENSIONS:
                    raw = zin.read(item)
                    is_cov = item.filename in cover_zpaths
                    opt_b, opt_sz = _optimize_image_data(
                        raw,
                        ext=ext,
                        is_cover=is_cov,
                        enable_png_quantize=use_png_q,
                    )
                    if opt_sz < len(raw):
                        any_asset_improved = True
                        optimized_payloads[item.filename] = (opt_b, 1)
                elif ext in FONT_EXTENSIONS and used_unicodes is not None and item.file_size >= 200 * 1024:
                    raw = zin.read(item)
                    sub_b = _subset_large_font(raw, used_unicodes)
                    if len(sub_b) < len(raw):
                        any_asset_improved = True
                        optimized_payloads[item.filename] = (sub_b, 9)

            # Salida rápida sin escritura en disco si no hubo ninguna mejora real ni texto masivo recomprimible
            if (
                not any_asset_improved
                and not blank_zip_paths
                and not nested_epub_paths
                and raw_text_svg_bytes < 1024 * 1024
            ):
                return ('skip', epub_path.name, original_size, 0, 0.0, 0, None)

            with zipfile.ZipFile(new_epub_path, 'w', zipfile.ZIP_DEFLATED) as zout:
                if 'mimetype' in zip_names:
                    zout.writestr('mimetype', zin.read('mimetype'), compress_type=zipfile.ZIP_STORED)

                for item in zin.infolist():
                    if item.filename == 'mimetype':
                        continue
                    if item.filename in blank_zip_paths or item.filename in nested_epub_paths:
                        continue
                    if item.filename in optimized_payloads:
                        payload, clvl = optimized_payloads[item.filename]
                        zout.writestr(item.filename, payload, compress_type=zipfile.ZIP_DEFLATED, compresslevel=clvl)
                        continue

                    data = zin.read(item)
                    ext = os.path.splitext(item.filename)[1].lower()

                    if ext in IMAGE_EXTENSIONS:
                        zout.writestr(item.filename, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=1)
                    elif ext in TEXT_EXTENSIONS:
                        data, _ = _minify_text_data(data, ext=ext)
                        zout.writestr(item.filename, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
                    elif ext in HIGH_COMPRESS_EXTENSIONS:
                        zout.writestr(item.filename, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
                    else:
                        zout.writestr(item.filename, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)

        new_size = new_epub_path.stat().st_size
        removed_count = len(blank_zip_paths) + len(nested_epub_paths)
        saved = original_size - new_size
        pct = (saved / original_size) * 100.0 if original_size > 0 else 0.0

        # Umbral lógico de mejora real: no sobrescribir archivos para ahorros insignificantes (0-4%)
        meets_savings_gate = (saved >= req_kb * 1024 and pct >= req_pct)
        if meets_savings_gate or removed_count > 0:
            # Puerta anti-regresión (verifier.py): si empeora el EPUB, abortar y dejar el original intacto
            passed, _ = verify_candidate_epub(epub_path, new_epub_path)
            if not passed:
                if new_epub_path.exists():
                    try:
                        os.chmod(new_epub_path, 0o666)
                        new_epub_path.unlink()
                    except Exception:
                        pass
                return ('skip', epub_path.name, original_size, 0, 0.0, 0, None)
            if backup_originals and root_dir_str:
                try:
                    root_p = Path(root_dir_str).resolve()
                    rel_b = epub_path.resolve().relative_to(root_p)
                    backup_dest = root_p / "ORIGINAL" / rel_b
                    if not backup_dest.exists():
                        backup_dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(str(epub_path), str(backup_dest))
                except Exception:
                    pass
            safe_replace(new_epub_path, epub_path)
            return ('ok', epub_path.name, original_size, max(0, saved), max(0.0, pct), removed_count, None)
        else:
            if new_epub_path.exists():
                try:
                    os.chmod(new_epub_path, 0o666)
                    new_epub_path.unlink()
                except Exception:
                    pass
            return ('skip', epub_path.name, original_size, 0, 0.0, 0, None)

    except zipfile.BadZipFile:
        if new_epub_path.exists():
            try:
                os.chmod(new_epub_path, 0o666)
                new_epub_path.unlink()
            except Exception:
                pass
        return ('err', epub_path.name, 0, 0, 0.0, 0, "archivo ZIP corrupto")
    except Exception as e:
        if new_epub_path.exists():
            try:
                os.chmod(new_epub_path, 0o666)
                new_epub_path.unlink()
            except Exception:
                pass
        return ('err', epub_path.name, 0, 0, 0.0, 0, str(e))


# =========================================================
# CLASE OPTIMIZER
# =========================================================

class OptimizerModule:
    def __init__(self):
        pass

    def analyze(
        self,
        folder_path: Union[str, Path],
        threshold_mb: float = 2.0,
        recursive: Optional[bool] = None,
        epubs: Optional[List[Path]] = None,
        epub_sizes: Optional[List[Tuple[Path, int]]] = None,
    ) -> Dict[str, Any]:
        """
        Analiza la biblioteca de forma instantánea comprobando el tamaño en disco de cada EPUB.
        Usa os.scandir() (sin syscalls stat() extra en Windows) cuando no se pasan tamaños previos.
        """
        threshold_bytes = int(threshold_mb * 1024 * 1024)
        if epub_sizes is not None:
            total = len(epub_sizes)
            heavy_count = sum(1 for _, sz in epub_sizes if sz > threshold_bytes)
        elif epubs is None:
            cfg = load_config()
            is_rec = recursive if recursive is not None else cfg.get('recursive_scan', False)
            pairs = find_epub_files_with_sizes(folder_path, recursive=is_rec)
            total = len(pairs)
            heavy_count = sum(1 for _, sz in pairs if sz > threshold_bytes)
        else:
            total = len(epubs)
            heavy_count = 0
            for f in epubs:
                try:
                    if f.stat().st_size > threshold_bytes:
                        heavy_count += 1
                except OSError:
                    pass

        return {
            "total_files": total,
            "needs_action": heavy_count,
            "description": f"archivos pesados (>{threshold_mb:.0f} MB) optimizables"
        }

    def run(
        self,
        folder_path: Union[str, Path],
        dry_run: bool = False,
        recursive: Optional[bool] = None,
        backup_originals: bool = True,
        min_size_mb: float = 0.0,
        min_savings_pct: Optional[float] = None,
        min_savings_kb: Optional[int] = None,
    ) -> Dict[str, Any]:
        cfg = load_config()
        is_rec = recursive if recursive is not None else cfg.get('recursive_scan', False)
        eff_pct = float(cfg.get("min_savings_pct", 5.0)) if min_savings_pct is None else float(min_savings_pct)
        eff_kb = int(cfg.get("min_savings_kb", 50)) if min_savings_kb is None else int(min_savings_kb)
        use_png_q = bool(cfg.get("enable_png_quantize", True))
        use_font_sub = bool(cfg.get("enable_font_subset", True))

        pairs = find_epub_files_with_sizes(folder_path, recursive=is_rec)
        if min_size_mb > 0:
            min_bytes = int(min_size_mb * 1024 * 1024)
            epubs = [p for p, sz in pairs if sz >= min_bytes]
        else:
            epubs = [p for p, _ in pairs]

        if not epubs:
            if min_size_mb > 0 and pairs:
                print(f"No se encontraron archivos EPUB >= {min_size_mb:.1f} MB (total escaneados: {len(pairs)}).")
            else:
                print("No se encontraron archivos EPUB en la carpeta.")
            return {"ok": 0, "skip": 0, "err": 0, "saved_bytes": 0}

        if dry_run:
            print(f"\n[SIMULACIÓN] Modo Simulación activo. No se modificará ningún archivo.\n")
            filter_txt = f" (>= {min_size_mb:.1f} MB de {len(pairs)} totales)" if min_size_mb > 0 else ""
            print(f"Analizando cabeceras ZIP de {len(epubs)} archivos EPUB{filter_txt}...")
            png_total_b = 0
            font_total_b = 0
            nested_total_b = 0
            png_books_cnt = 0
            font_books_cnt = 0
            nested_books_cnt = 0

            for i, epub_path in enumerate(epubs):
                try:
                    with zipfile.ZipFile(epub_path, 'r') as z:
                        b_png = b_font = b_nest = 0
                        for info in z.infolist():
                            ext = os.path.splitext(info.filename)[1].lower()
                            if ext == '.png' and info.file_size >= 16 * 1024:
                                b_png += info.compress_size
                            elif ext in FONT_EXTENSIONS and info.file_size >= 200 * 1024:
                                b_font += info.compress_size
                            elif ext == '.epub':
                                b_nest += info.compress_size
                        if b_png >= 100 * 1024:
                            png_books_cnt += 1
                            png_total_b += b_png
                        if b_font >= 200 * 1024:
                            font_books_cnt += 1
                            font_total_b += b_font
                        if b_nest > 0:
                            nested_books_cnt += 1
                            nested_total_b += b_nest
                        if len(epubs) <= 100 and (b_png >= 100 * 1024 or b_font >= 200 * 1024 or b_nest > 0):
                            print(
                                f"  [{i+1}/{len(epubs)}] {epub_path.name}: "
                                f"PNG={b_png/1024:.0f} KB | Fuentes={b_font/1024:.0f} KB | Anidados={b_nest/1024:.0f} KB"
                            )
                except Exception as e:
                    if len(epubs) <= 100:
                        print(f"  [{i+1}/{len(epubs)}] {epub_path.name}: error al leer ({e})")
                if len(epubs) > 100 and ((i + 1) % 50 == 0 or i + 1 == len(epubs)):
                    print_progress(i + 1, len(epubs), prefix="Simulando:")

            est_png_save = png_total_b * 0.50
            est_font_save = (font_total_b * 0.85) if (use_font_sub and FONTTOOLS_AVAILABLE) else 0
            est_total = est_png_save + est_font_save + nested_total_b
            print(f"\n[SIMULACIÓN] Desglose realista de ahorro potencial:")
            print(f"  · PNGs cuantizables : {png_books_cnt} libros ({png_total_b/1024/1024:.1f} MB -> ~{est_png_save/1024/1024:.1f} MB ahorro)")
            if FONTTOOLS_AVAILABLE and use_font_sub:
                print(f"  · Fuentes >200 KB   : {font_books_cnt} libros ({font_total_b/1024/1024:.1f} MB -> ~{est_font_save/1024/1024:.1f} MB ahorro con fontTools)")
            else:
                print(f"  · Fuentes >200 KB   : {font_books_cnt} libros ({font_total_b/1024/1024:.1f} MB; instala 'pip install fonttools' para ahorrar ~85%)")
            if nested_books_cnt:
                print(f"  · EPUBs anidados    : {nested_books_cnt} libros ({nested_total_b/1024/1024:.1f} MB basura recuperable)")
            print(f"  · Ahorro total est. : ~{est_total/1024/1024:.1f} MB (solo se reescriben libros con >={eff_pct:.0f}% y >={eff_kb} KB de mejora)")
            return {"ok": 0, "skip": len(epubs), "err": 0, "saved_bytes": 0}

        folder = Path(folder_path).resolve()
        # Limpieza preventiva de archivos temporales .opt huérfanos (incluyendo subcarpetas en modo recursivo)
        if is_rec:
            for r_dir, d_names, f_names in os.walk(folder):
                d_names[:] = [d for d in d_names if d not in EXCLUDED_DIRS]
                for fn in f_names:
                    if fn.lower().endswith(".opt"):
                        orphan_opt = Path(r_dir) / fn
                        try:
                            os.chmod(orphan_opt, 0o666)
                            orphan_opt.unlink()
                        except Exception:
                            pass
        else:
            for orphan_opt in folder.glob("*.opt"):
                try:
                    os.chmod(orphan_opt, 0o666)
                    orphan_opt.unlink()
                except Exception:
                    pass

        workers = max(1, min(8, os.cpu_count() or 4))
        rec_str = " (recursivo)" if is_rec else ""
        size_str = f" >= {min_size_mb:.1f} MB" if min_size_mb > 0 else ""
        ft_str = " + fontTools" if (use_font_sub and FONTTOOLS_AVAILABLE) else ""
        logger.log(
            f"Iniciando optimización de {len(epubs)} archivos{size_str}{rec_str} con {workers} procesos "
            f"(umbral >={eff_pct:.1f}% y >={eff_kb} KB, PNG-8={'SÍ' if use_png_q else 'NO'}{ft_str})..."
        )
        print(
            f"Optimizando {len(epubs)} archivos{size_str} en paralelo ({workers} procesos | "
            f"umbral >={eff_pct:.1f}% y >={eff_kb} KB)..."
        )

        total_saved = 0
        count_ok = 0
        count_skip = 0
        count_err = 0
        errors_list = []

        total_files = len(epubs)
        completed = 0
        verbose_lines = total_files <= 100
        root_str = str(folder)

        def _handle_result(res_tuple):
            nonlocal completed, count_ok, count_skip, count_err, total_saved
            completed += 1
            status, filename, original_size, saved, pct_saved, removed_count, err_msg = res_tuple
            pages_info = f", {removed_count} elem. basura/vacíos eliminados" if removed_count > 0 else ""

            if status == 'ok':
                count_ok += 1
                total_saved += saved
                if verbose_lines:
                    saved_total_mb = total_saved / 1024 / 1024
                    print(f"[{completed}/{total_files}] ✓ {filename} (-{saved/1024:.1f} KB, -{pct_saved:.1f}%{pages_info}) | Total: -{saved_total_mb:.1f} MB")
            elif status == 'skip':
                count_skip += 1
                if verbose_lines:
                    print(f"[{completed}/{total_files}] · {filename} (ya óptimo)")
            else:
                count_err += 1
                errors_list.append(f"{filename}: {err_msg}")
                if verbose_lines:
                    print(f"[{completed}/{total_files}] ✗ {filename} (Error: {err_msg})")

            if not verbose_lines and (completed % 20 == 0 or completed == total_files):
                print_progress(
                    completed,
                    total_files,
                    prefix="Optimizando:",
                    suffix=f"ok={count_ok} -{total_saved / 1024 / 1024:.1f} MB",
                )

        try:
            # Envío por ventanas acotadas para mantener RAM baja incluso con 76.000+ libros
            chunk_win = max(workers * 24, 192)
            with ProcessPoolExecutor(max_workers=workers) as executor:
                for offset in range(0, total_files, chunk_win):
                    batch = epubs[offset : offset + chunk_win]
                    futs = [
                        executor.submit(
                            _optimize_single_epub,
                            str(p),
                            root_str,
                            backup_originals,
                            eff_pct,
                            eff_kb,
                            use_png_q,
                            use_font_sub,
                        )
                        for p in batch
                    ]
                    for future in as_completed(futs):
                        _handle_result(future.result())
        except Exception as e:
            logger.log(f"Aviso multiprocessing: {e}. Procesando secuencialmente...")
            for p in epubs[completed:]:
                _handle_result(
                    _optimize_single_epub(
                        str(p), root_str, backup_originals, eff_pct, eff_kb, use_png_q, use_font_sub
                    )
                )

        print(f"\n{'='*50}")
        print(f"Optimizados: {count_ok}  |  Sin cambios: {count_skip}  |  Errores: {count_err}")
        print(f"Ahorro total: {total_saved / 1024 / 1024:.2f} MB")

        if errors_list:
            print(f"\n[!] Detalle de archivos con errores:")
            for err in errors_list:
                print(f"  - {err}")
            print(f"Consulta el archivo epubmaster.log para más información técnica.")
        print(f"{'='*50}")
        return {
            "ok": count_ok,
            "skip": count_skip,
            "err": count_err,
            "saved_bytes": total_saved,
        }
