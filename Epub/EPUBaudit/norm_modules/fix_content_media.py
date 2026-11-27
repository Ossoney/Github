"""
Normalizador Nivel 3 (Contenido XHTML, Mojibake, Portada Minimalista, Imágenes y CSS).
Cubre: TXT-003 (mojibake/UTF-8/control chars), TXT-004 (split capítulos >300KB),
       TXT-005 (páginas vacías), IMG-001 (portada OPF + generador minimalista),
       IMG-004 (SVG viewBox), IMG-005 (CMYK->sRGB), IMG-007/OPF-007 (extensión/MIME),
       IMG-008/009 (imágenes sólidas negras/blancas, redimensionado y referencias rotas),
       CSS-001/002/004/005 (CSS faltante, modo oscuro, @font-face roto, fuentes huérfanas).
"""

import hashlib
import io
import os
import posixpath
import re
import textwrap
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import lxml.etree as LET
from PIL import Image, ImageDraw, ImageFont, ImageStat, UnidentifiedImageError

from audit_modules.epub_checks import (
    FONT_EXTS,
    ILLEGAL_XML_CTRL_RE,
    MOJIBAKE_RE,
    RASTER_EXTS,
    _detect_image_magic,
    _is_solid_image,
    _local_tag,
)
from .fix_container_opf import NCX_NS, EpubPackage, _xml_parse_recover
from .fix_metadata import repair_mojibake_str

try:
    from charset_normalizer import from_bytes as _detect_charset
except ImportError:
    _detect_charset = None


# =========================================================
# GENERADOR DE PORTADA TIPOGRÁFICA MINIMALISTA (600x900)
# =========================================================

def _load_truetype_font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    candidates = (
        ["georgiab.ttf", "timesbd.ttf", "segoeuib.ttf", "arialbd.ttf", "DejaVuSerif-Bold.ttf"]
        if bold
        else ["georgia.ttf", "times.ttf", "segoeui.ttf", "arial.ttf", "DejaVuSerif.ttf"]
    )
    for name in candidates:
        fp = win_fonts / name
        if fp.exists():
            try:
                return ImageFont.truetype(str(fp), size=size)
            except Exception:
                continue
        try:
            return ImageFont.truetype(name, size=size)
        except Exception:
            continue
    return ImageFont.load_default()


def generate_minimalist_cover_jpeg(
    title: str,
    author: str,
    series: str = "",
    width: int = 600,
    height: int = 900,
    quality: int = 92,
) -> bytes:
    """
    Genera una portada tipográfica minimalista nítida (600x900, sRGB, papel cálido y tinta oscura)
    legible tanto en pantallas a color como en e-readers E-Ink.
    """
    clean_title = " ".join((title or "Sin título").split()).strip()
    clean_author = " ".join((author or "").split()).strip()
    clean_series = " ".join((series or "").split()).strip()

    bg_color = (246, 244, 238)     # Papel crema suave
    ink_dark = (26, 28, 34)        # Tinta carbón
    ink_muted = (92, 96, 108)      # Gris editorial
    rule_color = (60, 64, 76)

    im = Image.new("RGB", (width, height), bg_color)
    draw = ImageDraw.Draw(im)

    # Doble marco editorial fino
    draw.rectangle([28, 28, width - 29, height - 29], outline=ink_dark, width=3)
    draw.rectangle([40, 40, width - 41, height - 41], outline=ink_muted, width=1)

    # Pequeño ornamento superior (serie o etiqueta discreta)
    font_series = _load_truetype_font(20, bold=False)
    if clean_series:
        ser_txt = clean_series.upper()[:42]
        bbox = draw.textbbox((0, 0), ser_txt, font=font_series)
        tw = bbox[2] - bbox[0]
        draw.text(((width - tw) / 2, 92), ser_txt, fill=ink_muted, font=font_series)
        draw.line([(width // 2 - 55, 130), (width // 2 + 55, 130)], fill=rule_color, width=1)
    else:
        draw.line([(width // 2 - 45, 115), (width // 2 + 45, 115)], fill=rule_color, width=2)

    # Título centrado con ajuste dinámico de tamaño y envoltura
    title_size = 46 if len(clean_title) <= 28 else (38 if len(clean_title) <= 55 else 32)
    font_title = _load_truetype_font(title_size, bold=True)
    wrap_chars = 16 if title_size >= 44 else (20 if title_size >= 36 else 24)
    lines = textwrap.wrap(clean_title, width=wrap_chars)[:6]

    line_heights = []
    line_widths = []
    for ln in lines:
        bb = draw.textbbox((0, 0), ln, font=font_title)
        line_widths.append(bb[2] - bb[0])
        line_heights.append(bb[3] - bb[1])

    line_gap = 14
    total_h = sum(line_heights) + line_gap * max(0, len(lines) - 1)
    y_cursor = max(180, int((height * 0.44) - total_h / 2))

    for ln, lw, lh in zip(lines, line_widths, line_heights):
        draw.text(((width - lw) / 2, y_cursor), ln, fill=ink_dark, font=font_title)
        y_cursor += lh + line_gap

    # Separador central bajo el título
    sep_y = min(height - 230, y_cursor + 34)
    draw.line([(width // 2 - 80, sep_y), (width // 2 + 80, sep_y)], fill=rule_color, width=2)

    # Autor en la zona inferior
    if clean_author:
        auth_size = 28 if len(clean_author) <= 30 else 22
        font_author = _load_truetype_font(auth_size, bold=False)
        auth_lines = textwrap.wrap(clean_author, width=28)[:3]
        ay = height - 185
        for aln in auth_lines:
            bb = draw.textbbox((0, 0), aln, font=font_author)
            aw = bb[2] - bb[0]
            ah = bb[3] - bb[1]
            draw.text(((width - aw) / 2, ay), aln, fill=ink_dark, font=font_author)
            ay += ah + 8

    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()


# =========================================================
# HELPERS INTERNOS DE NIVEL 3
# =========================================================

def _find_cover_image_paths(pkg: EpubPackage) -> Set[str]:
    covers: Set[str] = set()
    meta_el = pkg.find_opf_section("metadata")
    manifest_by_id = {it.attrib.get("id", ""): it for it in pkg.get_manifest_items()}
    if meta_el is not None:
        for el in meta_el:
            if _local_tag(el) == "meta" and el.attrib.get("name", "").lower() == "cover":
                cid = el.attrib.get("content", "").strip()
                if cid in manifest_by_id:
                    it = manifest_by_id[cid]
                    if (it.attrib.get("media-type") or "").startswith("image/"):
                        covers.add(pkg.resolve_href(pkg.opf_dir, it.attrib.get("href", "")))
    for it in pkg.get_manifest_items():
        if "cover-image" in (it.attrib.get("properties") or "").lower().split():
            covers.add(pkg.resolve_href(pkg.opf_dir, it.attrib.get("href", "")))
    return covers


def _ensure_or_generate_cover(
    pkg: EpubPackage,
    norm_cfg: Dict[str, Any],
    online_data: Optional[Dict[str, Any]] = None,
) -> Set[str]:
    """
    Asegura declaración válida de portada en OPF (IMG-001).
    Si no existe ninguna imagen de portada y generate_minimalist_cover=True,
    genera una portada tipográfica minimalista y la registra en manifest y spine.
    """
    ns = pkg.opf_ns_prefix()
    meta_el = pkg.find_opf_section("metadata")
    manifest_el = pkg.find_opf_section("manifest")
    spine_el = pkg.find_opf_section("spine")
    if meta_el is None or manifest_el is None or spine_el is None:
        return set()

    manifest_items = pkg.get_manifest_items()
    manifest_by_id = {it.attrib.get("id", ""): it for it in manifest_items}

    # 1. Reparar <meta name="cover" content="cover.jpg"> cuando content es un href/basename en vez de id
    for el in meta_el:
        if _local_tag(el) == "meta" and el.attrib.get("name", "").lower() == "cover":
            cval = (el.attrib.get("content") or "").strip()
            if cval and cval not in manifest_by_id:
                for it in manifest_items:
                    href = it.attrib.get("href", "")
                    if (it.attrib.get("media-type") or "").startswith("image/") and (
                        href == cval or posixpath.basename(href).lower() == posixpath.basename(cval).lower()
                    ):
                        el.set("content", it.attrib.get("id", ""))
                        pkg.record_change(f"IMG-001: Corregido <meta name='cover'> apuntando al ID '{it.attrib.get('id')}'")
                        break

    covers = _find_cover_image_paths(pkg)
    valid_covers = {c for c in covers if c in pkg.files}
    if valid_covers:
        return valid_covers

    # 2. Buscar imagen existente con 'cover'/'portada'/'cubierta' sin declarar en OPF
    for it in manifest_items:
        mtype = (it.attrib.get("media-type") or "").lower()
        href = (it.attrib.get("href") or "").strip()
        zp = pkg.resolve_href(pkg.opf_dir, href)
        if mtype.startswith("image/") and zp in pkg.files:
            low = zp.lower()
            if any(k in low for k in ("cover", "portada", "cubierta")):
                iid = it.attrib.get("id", "cover-img")
                # Añadir <meta name="cover">
                existing_mc = [
                    el for el in meta_el
                    if _local_tag(el) == "meta" and el.attrib.get("name", "").lower() == "cover"
                ]
                if existing_mc:
                    existing_mc[0].set("content", iid)
                else:
                    mc = LET.SubElement(meta_el, f"{ns}meta")
                    mc.set("name", "cover")
                    mc.set("content", iid)
                if pkg.is_epub3:
                    props = set((it.attrib.get("properties") or "").split())
                    props.add("cover-image")
                    it.set("properties", " ".join(sorted(props)))
                pkg.record_change(f"IMG-001: Declarada portada existente '{href}' en OPF")
                return {zp}

    # 3. No existe ninguna portada -> prioridad: (a) portada real descargada online (Bloque 3),
    #    (b) portada tipográfica minimalista local (600x900)
    online_cov_bytes = online_data.get("cover_bytes") if online_data else None
    if online_cov_bytes:
        cov_jpg = online_cov_bytes
        img_name = "Images/cover_online.jpg"
        page_name = "Text/cover_online.xhtml"
        change_msg = f"IMG-001 [ONLINE:{online_data.get('source', 'online')}]: Incrustada portada real descargada y registrada en OPF/spine"
    else:
        if not norm_cfg.get("generate_minimalist_cover", True):
            return set()

        # Leer título, autor y serie del OPF ya normalizado en L2
        title_txt = ""
        author_txt = ""
        series_txt = ""
        for el in meta_el:
            lt = _local_tag(el)
            if lt == "title" and not title_txt:
                title_txt = (el.text or "").strip()
            elif lt == "creator" and not author_txt:
                author_txt = (el.text or "").strip()
            elif lt == "meta" and el.attrib.get("name", "").lower() == "calibre:series":
                series_txt = (el.attrib.get("content") or "").strip()

        if not title_txt:
            title_txt = pkg.source_path.stem

        cov_jpg = generate_minimalist_cover_jpeg(
            title=title_txt,
            author=author_txt,
            series=series_txt,
            quality=int(norm_cfg.get("cover_jpeg_quality", 92)),
        )
        img_name = "Images/cover_minimal.jpg"
        page_name = "Text/cover_minimal.xhtml"
        change_msg = "IMG-001: Generada portada tipográfica minimalista (600x900) y registrada en OPF/spine"

    img_zpath = posixpath.join(pkg.opf_dir, img_name) if pkg.opf_dir else img_name
    page_zpath = posixpath.join(pkg.opf_dir, page_name) if pkg.opf_dir else page_name

    cover_xhtml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml">\n'
        "<head><title>Portada</title>"
        "<style type=\"text/css\">body{margin:0;padding:0;text-align:center;}img{max-width:100%;max-height:100%;}</style>"
        "</head>\n"
        '<body><div style="text-align:center;">'
        f'<img src="../{img_name}" alt="Portada"/>'
        "</div></body>\n"
        "</html>\n"
    ).encode("utf-8")

    pkg.files[img_zpath] = cov_jpg
    pkg.files[page_zpath] = cover_xhtml

    # Registrar en manifest
    existing_ids = set(manifest_by_id.keys())
    img_id = "cover-img-gen"
    while img_id in existing_ids:
        img_id += "_1"
    page_id = "cover-page-gen"
    while page_id in existing_ids:
        page_id += "_1"

    img_item = LET.SubElement(manifest_el, f"{ns}item")
    img_item.set("id", img_id)
    img_item.set("href", pkg.rel_href_from_opf(img_zpath))
    img_item.set("media-type", "image/jpeg")
    if pkg.is_epub3:
        img_item.set("properties", "cover-image")

    page_item = LET.SubElement(manifest_el, f"{ns}item")
    page_item.set("id", page_id)
    page_item.set("href", pkg.rel_href_from_opf(page_zpath))
    page_item.set("media-type", "application/xhtml+xml")

    # Declarar <meta name="cover">
    existing_mc = [
        el for el in meta_el
        if _local_tag(el) == "meta" and el.attrib.get("name", "").lower() == "cover"
    ]
    if existing_mc:
        existing_mc[0].set("content", img_id)
    else:
        mc = LET.SubElement(meta_el, f"{ns}meta")
        mc.set("name", "cover")
        mc.set("content", img_id)

    # Insertar como primer elemento del spine
    cov_ref = LET.Element(f"{ns}itemref")
    cov_ref.set("idref", page_id)
    spine_el.insert(0, cov_ref)

    pkg.record_change(change_msg)
    return {img_zpath}


def _repair_text_mojibake(pkg: EpubPackage) -> None:
    """Repara codificación no UTF-8, mojibake, BOM internos y caracteres de control XML (TXT-003)."""
    fixed_count = 0
    for zpath, data in list(pkg.files.items()):
        ext = posixpath.splitext(zpath)[1].lower()
        if ext not in (".xhtml", ".html", ".htm", ".ncx"):
            continue

        was_non_utf8 = False
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            was_non_utf8 = True
            if _detect_charset is not None:
                best = _detect_charset(data).best()
                text = str(best) if best is not None else data.decode("latin-1", errors="replace")
            else:
                text = data.decode("latin-1", errors="replace")

        new_text = text
        if MOJIBAKE_RE.search(new_text):
            new_text = repair_mojibake_str(new_text)
        if ILLEGAL_XML_CTRL_RE.search(new_text):
            new_text = ILLEGAL_XML_CTRL_RE.sub("", new_text)
        if "\ufeff" in new_text:
            new_text = new_text.replace("\ufeff", "")

        if was_non_utf8 or new_text != text:
            pkg.files[zpath] = new_text.encode("utf-8")
            fixed_count += 1

    if fixed_count:
        pkg.record_change(f"TXT-003: Reparada codificación/mojibake en {fixed_count} documento(s)")


def _process_images(pkg: EpubPackage, cover_paths: Set[str], config: Dict[str, Any], norm_cfg: Dict[str, Any]) -> Set[str]:
    """
    Procesa imágenes:
      - CMYK -> sRGB (IMG-005)
      - Extensión engañosa -> re-codifica al formato real de su extensión (IMG-007 / OPF-007)
      - Elimina imágenes interiores 100% sólidas blanco/negro/transparente (IMG-008)
      - Redimensiona imágenes interiores gigantes si está activado (IMG-008)
    Devuelve conjunto de zpaths de imágenes eliminadas para limpiar sus referencias.
    """
    max_w = int(config.get("max_image_width_px", 2000))
    max_b = int(config.get("max_image_size_kb", 1500)) * 1024
    jpg_q = int(norm_cfg.get("jpeg_quality", 85))
    cov_q = int(norm_cfg.get("cover_jpeg_quality", 92))
    rm_solid = bool(norm_cfg.get("remove_solid_interior_images", True))
    resize_big = bool(norm_cfg.get("resize_oversized_images", True))

    removed_imgs: Set[str] = set()
    cmyk_fixed = 0
    ext_fixed = 0
    resized_fixed = 0

    for zpath, data in list(pkg.files.items()):
        ext = posixpath.splitext(zpath)[1].lower()
        if ext not in RASTER_EXTS:
            continue
        is_cov = zpath in cover_paths
        magic = _detect_image_magic(data[:256])
        expected_magic = "jpeg" if ext in (".jpg", ".jpeg") else ("tiff" if ext in (".tif", ".tiff") else ext.lstrip("."))
        wrong_ext = bool(magic and magic != expected_magic)

        try:
            with Image.open(io.BytesIO(data)) as im:
                im.load()
                w, h = im.size

                # 1. Eliminar imágenes interiores 100% sólidas (como los 139 EPL_logo.bmp negros!)
                if not is_cov and rm_solid and _is_solid_image(im):
                    removed_imgs.add(zpath)
                    continue

                needs_save = False
                work = im

                # 2. Convertir CMYK -> sRGB (IMG-005)
                if work.mode == "CMYK":
                    work = work.convert("RGB")
                    needs_save = True
                    cmyk_fixed += 1

                # 3. Redimensionar imágenes interiores sobredimensionadas (IMG-008)
                if not is_cov and resize_big and (w > max_w or len(data) > max_b):
                    if w > max_w:
                        new_h = max(1, int(h * (max_w / w)))
                        work = work.resize((max_w, new_h), Image.Resampling.LANCZOS)
                    needs_save = True
                    resized_fixed += 1

                if wrong_ext:
                    needs_save = True
                    ext_fixed += 1

                if needs_save:
                    out = io.BytesIO()
                    target_fmt = "JPEG" if ext in (".jpg", ".jpeg") else ("PNG" if ext == ".png" else ("BMP" if ext == ".bmp" else "JPEG"))
                    if target_fmt == "JPEG":
                        if work.mode in ("RGBA", "LA") or (work.mode == "P" and "transparency" in work.info):
                            bg = Image.new("RGB", work.size, (255, 255, 255))
                            w_rgba = work.convert("RGBA")
                            bg.paste(w_rgba, mask=w_rgba.split()[-1])
                            work = bg
                        elif work.mode not in ("RGB", "L"):
                            work = work.convert("RGB")
                        work.save(out, format="JPEG", quality=cov_q if is_cov else jpg_q, optimize=True)
                    elif target_fmt == "PNG":
                        work.save(out, format="PNG", optimize=True)
                    else:
                        work.convert("RGB").save(out, format="BMP")
                    new_bytes = out.getvalue()
                    if wrong_ext or cmyk_fixed or len(new_bytes) < len(data):
                        pkg.files[zpath] = new_bytes
        except (UnidentifiedImageError, OSError, Exception):
            continue

    # Borrar imágenes sólidas del ZIP y del OPF manifest
    if removed_imgs:
        manifest_el = pkg.find_opf_section("manifest")
        for zp in removed_imgs:
            pkg.files.pop(zp, None)
        if manifest_el is not None:
            for item in list(pkg.get_manifest_items()):
                zp = pkg.resolve_href(pkg.opf_dir, item.attrib.get("href", ""))
                if zp in removed_imgs:
                    manifest_el.remove(item)
        pkg.record_change(f"IMG-008: Eliminadas {len(removed_imgs)} imagen(es) interior(es) sólida(s) blanca/negra")

    if cmyk_fixed:
        pkg.record_change(f"IMG-005: Convertidas {cmyk_fixed} imagen(es) CMYK -> sRGB")
    if ext_fixed:
        pkg.record_change(f"IMG-007: Re-codificadas {ext_fixed} imagen(es) con extensión falsa")
    if resized_fixed:
        pkg.record_change(f"IMG-008: Optimizadas {resized_fixed} imagen(es) sobredimensionada(s)")

    return removed_imgs


def _clean_broken_img_css_refs_and_empty_pages(pkg: EpubPackage, cover_paths: Set[str]) -> None:
    """
    Limpia en XHTML:
      - <img> / <image> apuntando a imágenes eliminadas o inexistentes (IMG-008/IMG-009)
      - <link rel='stylesheet'> apuntando a CSS inexistentes (CSS-001)
      - Recalcula SVG viewBox de portada (IMG-004)
      - Elimina páginas XHTML del spine que queden completamente vacías (TXT-005)
    """
    manifest_el = pkg.find_opf_section("manifest")
    spine_el = pkg.find_opf_section("spine")
    manifest_by_id = {it.attrib.get("id", ""): it for it in pkg.get_manifest_items()}
    spine_zpaths = []
    for ref in pkg.get_spine_itemrefs():
        it = manifest_by_id.get(ref.attrib.get("idref", ""))
        if it is not None:
            zp = pkg.resolve_href(pkg.opf_dir, it.attrib.get("href", ""))
            if zp in pkg.files:
                spine_zpaths.append((ref.attrib.get("idref", ""), zp))

    pruned_img_tags = 0
    pruned_css_links = 0
    fixed_case_refs = 0
    relinked_anchors = 0
    fixed_svg_vb = 0
    empty_spine_ids: Set[str] = set()
    empty_zpaths: Set[str] = set()
    lower_file_map = {k.lower(): k for k in pkg.files}

    # Índice global de IDs por archivo para re-enlazar anclas rotas tras divisiones de capítulos (TXT-008)
    global_id_to_zpaths: Dict[str, List[str]] = {}
    parsed_cache: Dict[str, LET._Element] = {}
    for _, zp in spine_zpaths:
        r = _xml_parse_recover(pkg.files[zp])
        if r is not None:
            parsed_cache[zp] = r
            for el in r.iter():
                for k_attr in ("id", "name"):
                    v_id = el.attrib.get(k_attr)
                    if v_id:
                        global_id_to_zpaths.setdefault(v_id, []).append(zp)

    for idx_s, (item_id, zp) in enumerate(spine_zpaths):
        root = parsed_cache.get(zp)
        if root is None:
            continue
        page_dir = posixpath.dirname(zp)
        changed = False

        # Limpiar/reparar <link> CSS, <img>, <a> y SVG viewBox
        for el in list(root.iter()):
            lt = _local_tag(el)
            if lt == "link" and "stylesheet" in (el.attrib.get("rel") or "").lower():
                href = (el.attrib.get("href") or "").strip()
                if href and not href.startswith(("http://", "https://")):
                    target = pkg.resolve_href(page_dir, href)
                    if target not in pkg.files:
                        if target.lower() in lower_file_map:
                            exact = lower_file_map[target.lower()]
                            el.set("href", posixpath.relpath(exact, page_dir) if page_dir else exact)
                            fixed_case_refs += 1
                            changed = True
                        else:
                            parent = el.getparent()
                            if parent is not None:
                                parent.remove(el)
                                pruned_css_links += 1
                                changed = True
            elif lt == "img":
                src = (el.attrib.get("src") or "").strip()
                if src and not src.startswith(("data:", "http://", "https://")):
                    target = pkg.resolve_href(page_dir, src)
                    if target not in pkg.files:
                        if target.lower() in lower_file_map:
                            exact = lower_file_map[target.lower()]
                            el.set("src", posixpath.relpath(exact, page_dir) if page_dir else exact)
                            fixed_case_refs += 1
                            changed = True
                        else:
                            parent = el.getparent()
                            if parent is not None:
                                parent.remove(el)
                                pruned_img_tags += 1
                                changed = True
            elif lt == "a":
                href = (el.attrib.get("href") or "").strip()
                if href and not href.startswith(("http://", "https://", "mailto:", "tel:", "javascript:")):
                    base_p, sep, frag = href.partition("#")
                    if sep and frag:
                        target = pkg.resolve_href(page_dir, base_p) if base_p else zp
                        cands = global_id_to_zpaths.get(frag, [])
                        if target not in cands and len(set(cands)) == 1:
                            real_target = cands[0]
                            rel_t = posixpath.relpath(real_target, page_dir) if page_dir else real_target
                            el.set("href", f"{rel_t}#{frag}")
                            relinked_anchors += 1
                            changed = True
            elif lt == "svg" and idx_s < 2:
                # Recalcular viewBox de portada si difiere de la imagen real (IMG-004)
                vb = el.attrib.get("viewBox") or el.attrib.get("viewbox")
                if vb:
                    for sub_i in el.iter():
                        if _local_tag(sub_i) == "image":
                            sub_src = ""
                            for ak, av in sub_i.attrib.items():
                                if ak.lower().endswith("href"):
                                    sub_src = av.strip()
                                    break
                            if sub_src:
                                iz = pkg.resolve_href(page_dir, sub_src)
                                if iz in pkg.files:
                                    try:
                                        with Image.open(io.BytesIO(pkg.files[iz])) as cim:
                                            cw, ch = cim.size
                                        nums = re.findall(r"\d+(?:\.\d+)?", vb)
                                        if len(nums) == 4:
                                            vw, vh = float(nums[2]), float(nums[3])
                                            if abs(vw - cw) / max(cw, 1) > 0.15 or abs(vh - ch) / max(ch, 1) > 0.15:
                                                if "viewbox" in el.attrib:
                                                    del el.attrib["viewbox"]
                                                el.set("viewBox", f"0 0 {cw} {ch}")
                                                sub_i.set("width", str(cw))
                                                sub_i.set("height", str(ch))
                                                fixed_svg_vb += 1
                                                changed = True
                                    except Exception:
                                        pass

        if changed:
            pkg.files[zp] = LET.tostring(root, xml_declaration=True, encoding="UTF-8")

        # Detectar si esta página es vacía (protegiendo portada y nav/toc)
        base_low = posixpath.basename(zp).lower()
        it_props = (manifest_by_id.get(item_id).attrib.get("properties") or "").lower() if item_id in manifest_by_id else ""
        is_protected = (
            "nav" in it_props.split()
            or any(k in base_low for k in ("cover", "portada", "cubierta", "toc", "nav"))
        )
        if not is_protected and len(spine_zpaths) > 1:
            body = None
            for el in root.iter():
                if _local_tag(el) == "body":
                    body = el
                    break
            if body is not None:
                btxt = re.sub(r"[\s\xa0\u200b\u3000]+", "", "".join(body.itertext()))
                has_media = any(_local_tag(el) in ("img", "image", "svg", "table") for el in body.iter())
                if not btxt and not has_media:
                    empty_spine_ids.add(item_id)
                    empty_zpaths.add(zp)

    # Eliminar páginas vacías de ZIP, manifest, spine y NCX
    if empty_spine_ids and manifest_el is not None and spine_el is not None:
        for zp in empty_zpaths:
            pkg.files.pop(zp, None)
        for it in list(pkg.get_manifest_items()):
            if it.attrib.get("id") in empty_spine_ids:
                manifest_el.remove(it)
        for ref in list(pkg.get_spine_itemrefs()):
            if ref.attrib.get("idref") in empty_spine_ids:
                spine_el.remove(ref)
        # Limpiar en NCX si existía referencia
        for k in list(pkg.files.keys()):
            if k.lower().endswith(".ncx"):
                ncx_r = _xml_parse_recover(pkg.files[k])
                if ncx_r is not None:
                    ncx_d = posixpath.dirname(k)
                    ncx_mod = False
                    for np in list(ncx_r.iter()):
                        if _local_tag(np) == "navpoint":
                            for sub in np:
                                if _local_tag(sub) == "content":
                                    src = (sub.attrib.get("src") or "").split("#", 1)[0]
                                    if pkg.resolve_href(ncx_d, src) in empty_zpaths:
                                        p = np.getparent()
                                        if p is not None:
                                            p.remove(np)
                                            ncx_mod = True
                                        break
                    if ncx_mod:
                        for idx_po, np_el in enumerate((e for e in ncx_r.iter() if _local_tag(e) == "navpoint"), 1):
                            np_el.set("playOrder", str(idx_po))
                        pkg.files[k] = LET.tostring(ncx_r, xml_declaration=True, encoding="UTF-8", pretty_print=True)
        pkg.record_change(f"TXT-005: Eliminadas {len(empty_spine_ids)} página(s) vacía(s) del spine")

    if pruned_img_tags:
        pkg.record_change(f"IMG-009: Eliminadas {pruned_img_tags} etiqueta(s) <img> apuntando a imágenes borradas/rotas")
    if pruned_css_links:
        pkg.record_change(f"CSS-001: Eliminados {pruned_css_links} enlace(s) a hojas CSS inexistentes")
    if fixed_case_refs:
        pkg.record_change(f"IMG-009/CSS-001: Corregidas {fixed_case_refs} ruta(s) con desajuste de mayúsculas/minúsculas")
    if relinked_anchors:
        pkg.record_change(f"TXT-008: Re-enlazadas {relinked_anchors} ancla(s) interna(s) movidas entre capítulos")
    if fixed_svg_vb:
        pkg.record_change(f"IMG-004: Recalculado viewBox SVG en {fixed_svg_vb} portada(s)")


def _split_oversized_chapters(pkg: EpubPackage, max_chapter_bytes: int) -> None:
    """Divide capítulos XHTML > max_chapter_bytes sincronizando OPF manifest, spine y NCX (TXT-004)."""
    manifest_el = pkg.find_opf_section("manifest")
    spine_el = pkg.find_opf_section("spine")
    if manifest_el is None or spine_el is None:
        return
    ns = pkg.opf_ns_prefix()
    splits_done = 0

    for _pass in range(4):  # Hasta 4 pasadas iterativas para capítulos enormes
        manifest_by_id = {it.attrib.get("id", ""): it for it in pkg.get_manifest_items()}
        split_this_pass = False

        for ref in list(pkg.get_spine_itemrefs()):
            iid = ref.attrib.get("idref", "")
            it = manifest_by_id.get(iid)
            if it is None:
                continue
            zp = pkg.resolve_href(pkg.opf_dir, it.attrib.get("href", ""))
            if zp not in pkg.files or len(pkg.files[zp]) <= max_chapter_bytes:
                continue

            root = _xml_parse_recover(pkg.files[zp])
            if root is None:
                continue
            body = None
            head = None
            for ch in root:
                lt = _local_tag(ch)
                if lt == "body":
                    body = ch
                elif lt == "head":
                    head = ch
            if body is None:
                continue

            children = list(body)
            # Desenvolver contenedor único <div>/<section> si envuelve todo el capítulo
            while len(children) == 1 and _local_tag(children[0]) in ("div", "section", "article", "main"):
                wrapper = children[0]
                inner = list(wrapper)
                if len(inner) < 2:
                    break
                body.remove(wrapper)
                for c in inner:
                    body.append(c)
                children = list(body)

            if len(children) < 2:
                continue

            mid = len(children) // 2
            new_root = LET.Element(root.tag, nsmap=root.nsmap)
            if head is not None:
                import copy
                new_root.append(copy.deepcopy(head))
            new_body = LET.SubElement(new_root, body.tag)
            for ch in children[mid:]:
                body.remove(ch)
                new_body.append(ch)

            stem_p, ext_p = posixpath.splitext(zp)
            part2_zp = f"{stem_p}_p2{ext_p}"
            c_idx = 2
            while part2_zp in pkg.files:
                c_idx += 1
                part2_zp = f"{stem_p}_p{c_idx}{ext_p}"

            pkg.files[zp] = LET.tostring(root, xml_declaration=True, encoding="UTF-8")
            pkg.files[part2_zp] = LET.tostring(new_root, xml_declaration=True, encoding="UTF-8")

            part2_id = f"{iid}_p{c_idx}"
            while part2_id in manifest_by_id:
                part2_id += "x"

            new_item = LET.Element(f"{ns}item")
            new_item.set("id", part2_id)
            new_item.set("href", pkg.rel_href_from_opf(part2_zp))
            new_item.set("media-type", it.attrib.get("media-type", "application/xhtml+xml"))
            manifest_el.insert(list(manifest_el).index(it) + 1, new_item)

            new_ref = LET.Element(f"{ns}itemref")
            new_ref.set("idref", part2_id)
            spine_el.insert(list(spine_el).index(ref) + 1, new_ref)

            splits_done += 1
            split_this_pass = True

        if not split_this_pass:
            break

    if splits_done:
        pkg.record_change(f"TXT-004: Divididos {splits_done} fragmento(s) de capítulos >{max_chapter_bytes // 1024} KB")


def _clean_css_and_fonts(pkg: EpubPackage, norm_cfg: Dict[str, Any]) -> None:
    """
    Limpia CSS y fuentes:
      - Elimina bloques @font-face apuntando a fuentes inexistentes (CSS-004)
      - Suaviza colores fijos #000/#fff que rompen Modo Oscuro (CSS-002)
      - Elimina fuentes embebidas sin usar en ningún CSS (CSS-005)
    """
    fix_dark = bool(norm_cfg.get("fix_dark_mode_css", True))
    referenced_fonts: Set[str] = set()
    broken_ff_removed = 0
    dark_css_fixed = 0

    for zpath, data in list(pkg.files.items()):
        if not zpath.lower().endswith(".css"):
            continue
        css_txt = data.decode("utf-8", errors="replace")
        orig_css = css_txt
        css_dir = posixpath.dirname(zpath)

        # 1. Filtrar @font-face con archivos inexistentes (CSS-004)
        def _check_font_face(match: re.Match) -> str:
            nonlocal broken_ff_removed
            block = match.group(0)
            urls = re.findall(r"url\(\s*['\"]?([^)'\"]+)['\"]?\s*\)", block, re.I)
            local_urls = [u.strip() for u in urls if not u.strip().startswith(("data:", "http://", "https://"))]
            if not local_urls:
                return block
            any_exists = False
            for u in local_urls:
                fz = pkg.resolve_href(css_dir, u.split("?")[0])
                if fz in pkg.files:
                    referenced_fonts.add(fz)
                    any_exists = True
            if not any_exists:
                broken_ff_removed += 1
                return ""
            return block

        css_txt = re.sub(r"@font-face\s*\{[^}]*\}", _check_font_face, css_txt, flags=re.I | re.DOTALL)

        # Registrar también cualquier otra url() de fuente fuera de @font-face
        for m_u in re.finditer(r"url\(\s*['\"]?([^)'\"]+)['\"]?\s*\)", css_txt, re.I):
            u = m_u.group(1).strip().split("?")[0]
            if posixpath.splitext(u)[1].lower() in FONT_EXTS:
                referenced_fonts.add(pkg.resolve_href(css_dir, u))

        # 2. Suavizar color:#000 / background-color:#fff rígidos (CSS-002)
        if fix_dark:
            new_css = re.sub(
                r"(?<=[{;\s])(?:color|background-color)\s*:\s*(?:#000(?:000)?|#fff(?:fff)?|black|white|rgb\(\s*(?:0\s*,\s*0\s*,\s*0|255\s*,\s*255\s*,\s*255)\s*\))\s*(?:!important)?\s*;?",
                "",
                css_txt,
                flags=re.I,
            )
            if new_css != css_txt:
                css_txt = new_css
                dark_css_fixed += 1

        if css_txt != orig_css:
            pkg.files[zpath] = css_txt.encode("utf-8")

    if broken_ff_removed:
        pkg.record_change(f"CSS-004: Eliminados {broken_ff_removed} bloque(s) @font-face con fuentes inexistentes")
    if dark_css_fixed:
        pkg.record_change(f"CSS-002: Eliminados colores fijos blanco/negro en {dark_css_fixed} hoja(s) CSS (compatible Modo Oscuro)")

    # 3. Purgar fuentes embebidas huérfanas (CSS-005) — nunca tocar fuentes ofuscadas
    if not pkg.has_obfuscated_fonts:
        unused_fonts = [
            f for f in list(pkg.files.keys())
            if posixpath.splitext(f)[1].lower() in FONT_EXTS and f not in referenced_fonts
        ]
        if unused_fonts:
            manifest_el = pkg.find_opf_section("manifest")
            for uf in unused_fonts:
                pkg.files.pop(uf, None)
            if manifest_el is not None:
                for item in list(pkg.get_manifest_items()):
                    if pkg.resolve_href(pkg.opf_dir, item.attrib.get("href", "")) in unused_fonts:
                        manifest_el.remove(item)
            pkg.record_change(f"CSS-005: Eliminadas {len(unused_fonts)} fuente(s) embebida(s) sin uso")


def _is_fixed_layout_pkg(pkg: EpubPackage) -> bool:
    meta_el = pkg.find_opf_section("metadata")
    if meta_el is None:
        return False
    for el in meta_el:
        if _local_tag(el) == "meta":
            if (el.attrib.get("property") or "").strip().lower() == "rendition:layout" and (el.text or "").strip().lower() == "pre-paginated":
                return True
            if (el.attrib.get("name") or "").strip().lower() == "fixed-layout" and (el.attrib.get("content") or "").strip().lower() == "true":
                return True
    return False


def _remove_duplicate_chapters(pkg: EpubPackage) -> None:
    """Elimina capítulos duplicados idénticos en el spine (TXT-011), limpiando manifest, ZIP y NCX."""
    manifest_el = pkg.find_opf_section("manifest")
    spine_el = pkg.find_opf_section("spine")
    if manifest_el is None or spine_el is None:
        return
    manifest_by_id = {it.attrib.get("id", ""): it for it in pkg.get_manifest_items()}

    seen_hashes: Dict[str, str] = {}
    dup_ids: Set[str] = set()
    dup_zpaths: Set[str] = set()

    for ref in pkg.get_spine_itemrefs():
        iid = ref.attrib.get("idref", "")
        it = manifest_by_id.get(iid)
        if it is None:
            continue
        zp = pkg.resolve_href(pkg.opf_dir, it.attrib.get("href", ""))
        if zp not in pkg.files:
            continue
        root = _xml_parse_recover(pkg.files[zp])
        if root is None:
            continue
        body = None
        for el in root.iter():
            if _local_tag(el) == "body":
                body = el
                break
        if body is None:
            continue
        txt = re.sub(r"[\s\xa0\u200b\u3000]+", "", "".join(body.itertext())).lower()
        if len(txt) < 500:
            continue
        img_cnt = sum(1 for el in body.iter() if _local_tag(el) in ("img", "image"))
        sig = hashlib.sha1(f"{img_cnt}:{txt}".encode("utf-8", errors="ignore")).hexdigest()
        if sig in seen_hashes:
            dup_ids.add(iid)
            dup_zpaths.add(zp)
        else:
            seen_hashes[sig] = zp

    if not dup_ids:
        return

    for zp in dup_zpaths:
        pkg.files.pop(zp, None)
    for it in list(pkg.get_manifest_items()):
        if it.attrib.get("id") in dup_ids:
            manifest_el.remove(it)
    for ref in list(pkg.get_spine_itemrefs()):
        if ref.attrib.get("idref") in dup_ids:
            spine_el.remove(ref)
    for k in list(pkg.files.keys()):
        if k.lower().endswith(".ncx"):
            ncx_r = _xml_parse_recover(pkg.files[k])
            if ncx_r is not None:
                ncx_d = posixpath.dirname(k)
                ncx_mod = False
                for np in list(ncx_r.iter()):
                    if _local_tag(np) == "navpoint":
                        for sub in np:
                            if _local_tag(sub) == "content":
                                src = (sub.attrib.get("src") or "").split("#", 1)[0]
                                if pkg.resolve_href(ncx_d, src) in dup_zpaths:
                                    p = np.getparent()
                                    if p is not None:
                                        p.remove(np)
                                        ncx_mod = True
                                    break
                if ncx_mod:
                    for idx_po, np_el in enumerate((e for e in ncx_r.iter() if _local_tag(e) == "navpoint"), 1):
                        np_el.set("playOrder", str(idx_po))
                    pkg.files[k] = LET.tostring(ncx_r, xml_declaration=True, encoding="UTF-8", pretty_print=True)

    pkg.record_change(f"TXT-011: Eliminados {len(dup_ids)} capítulo(s) duplicado(s) idéntico(s) del spine")


def apply_level3_content_media(
    pkg: EpubPackage,
    config: Dict[str, Any],
    online_data: Optional[Dict[str, Any]] = None,
) -> None:
    """Aplica la normalización de contenido, tipografía, portadas, imágenes y CSS (Nivel 3)."""
    if pkg.opf_root is None:
        return
    norm_cfg = config.get("normalizer", {})
    is_fixed = _is_fixed_layout_pkg(pkg)

    # 1. Mojibake y codificación
    _repair_text_mojibake(pkg)

    # 2. Portada (declarar existente, incrustar portada online si existe o generar portada minimalista)
    cover_paths = _ensure_or_generate_cover(pkg, norm_cfg, online_data=online_data)

    # 3. Imágenes (CMYK->sRGB, extensión falsa, sólidas blanco/negro, sobredimensionadas)
    _process_images(pkg, cover_paths, config, norm_cfg)

    # 4. Limpiar referencias rotas de imágenes/CSS, anclas movidas, SVG viewBox y páginas vacías
    _clean_broken_img_css_refs_and_empty_pages(pkg, cover_paths)

    # 5. Eliminar capítulos duplicados idénticos en spine (TXT-011)
    if not is_fixed:
        _remove_duplicate_chapters(pkg)

    # 6. Dividir capítulos >300 KB (nunca en maquetación fija)
    if not is_fixed and norm_cfg.get("split_oversized_chapters", True):
        max_chap_bytes = int(config.get("max_chapter_kb", 300)) * 1024
        _split_oversized_chapters(pkg, max_chap_bytes)

    # 7. CSS y fuentes (sin alterar CSS de modo oscuro en maquetación fija)
    css_cfg = dict(norm_cfg)
    if is_fixed:
        css_cfg["fix_dark_mode_css"] = False
    _clean_css_and_fonts(pkg, css_cfg)
