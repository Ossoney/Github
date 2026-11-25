#!/usr/bin/env python3
"""
build_catalog.py — Generador de catálogo estático para xteink_biblio_opds
(Cloudflare Pages + Functions y servidor local).

Lee la carpeta fuente de EPUBs (sin modificar los originales), extrae y normaliza
metadatos OPF, comprime mini-portadas JPEG ligeras, copia los EPUBs con nombres
ASCII seguros para ESP32/CrossPoint y genera dist/catalog.json.
"""

import argparse
import datetime as dt
import hashlib
import html
import io
import json
import os
import re
import shutil
import sys
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

try:
    from PIL import Image
except ImportError:
    Image = None

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG = BASE_DIR / "config.json"

XML_ILLEGAL_RE = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]")

# Normalización de etiquetas frecuentes (mayúsculas, tildes, erratas menores)
TAG_NORMALIZATION = {
    "ciencia ficcion": "Ciencia Ficción",
    "ciencia-ficcion": "Ciencia Ficción",
    "cicncia ficcion": "Ciencia Ficción",
    "sci-fi": "Ciencia Ficción",
    "science fiction": "Ciencia Ficción",
    "novela": "Novela",
    "relato": "Relatos",
    "relatos": "Relatos",
    "cuento": "Relatos",
    "cuentos": "Relatos",
    "antologia": "Antologías",
    "fantastico": "Fantasía",
    "fantasia": "Fantasía",
    "humor": "Humor",
    "aventuras": "Aventuras",
    "aventura": "Aventuras",
    "terror": "Terror",
    "misterio": "Misterio",
    "divulgacion": "Divulgación",
    "historico": "Histórica",
    "juvenil": "Juvenil",
    "infantil": "Infantil",
}

EDITORIAL_COLLECTIONS = {
    "super ficcion": "Super Ficción",
    "gran super ficcion": "Gran Super Ficción",
    "ciencia ficcion - grandes exitos (ultramar)": "Ultramar - Grandes Éxitos",
}


def strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def clean_xml_text(text: str) -> str:
    if not text:
        return ""
    text = html.unescape(text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = XML_ILLEGAL_RE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def slugify(text: str, max_len: int = 80) -> str:
    s = strip_accents(text).lower()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    if len(s) > max_len:
        s = s[:max_len].rstrip("-")
    return s or "item"


def sort_key_ascii(text: str) -> str:
    return strip_accents(text or "").lower().strip()


def normalize_author_display(raw_author: str) -> str:
    """Convierte 'Asimov, Isaac' -> 'Isaac Asimov' si es un solo autor con coma."""
    a = clean_xml_text(raw_author)
    if not a:
        return "Autor desconocido"
    # Si contiene '&' o ';' (múltiples autores), solo limpiar espacios
    if "&" in a or ";" in a:
        return a
    if a.count(",") == 1:
        last, first = [p.strip() for p in a.split(",", 1)]
        if first and last and not re.search(r"\b(jr|sr|iii|ii)\b", first, re.I):
            return f"{first} {last}"
    return a


def derive_author_sort(display_author: str, file_as: str, filename_author: str) -> str:
    """Devuelve clave de ordenación tipo 'Asimov, Isaac'."""
    if file_as and "," in file_as:
        return clean_xml_text(file_as)
    if filename_author and "," in filename_author and "&" not in filename_author:
        return clean_xml_text(filename_author)
    parts = display_author.split()
    if len(parts) >= 2 and "&" not in display_author:
        return f"{parts[-1]}, {' '.join(parts[:-1])}"
    return display_author


def parse_filename_hints(filename: str) -> dict:
    """Extrae pistas del nombre de archivo ('Apellido, Nombre - [Colección N] Título_X4p.epub')."""
    stem = Path(filename).stem
    stem = re.sub(r"_(X3|X4p|X4|Xteink)$", "", stem, flags=re.I).strip()

    fn_author = ""
    rest = stem
    if " - " in stem:
        fn_author, rest = stem.split(" - ", 1)
        fn_author = fn_author.strip()
        rest = rest.strip()

    brackets = re.findall(r"\[([^\]]+)\]", rest)
    collection = ""
    series = ""
    series_index = ""

    for b in brackets:
        b_clean = b.strip()
        if b_clean.isdigit():
            continue  # ID tipo [28014]
        # Separar posible número al final: "Super Ficción 05", "Super Ficción 2 101", "Dune 01"
        m = re.match(r"^(.*?)(?:\s+(\d+(?:\.\d+)?(?:\s+\d+)?))$", b_clean)
        name_part = m.group(1).strip() if m else b_clean
        num_part = m.group(2).strip() if m else ""
        norm = strip_accents(name_part).lower()

        if norm in EDITORIAL_COLLECTIONS:
            collection = EDITORIAL_COLLECTIONS[norm]
        elif norm.startswith("super ficcion"):
            collection = "Super Ficción"
        elif not series:
            series = name_part
            series_index = num_part

    # Título limpio sin corchetes ni (r1.0 ...)
    clean_title = re.sub(r"\[[^\]]+\]", "", rest)
    clean_title = re.sub(r"\(r\d+(?:\.\d+)?[^)]*\)", "", clean_title, flags=re.I)
    clean_title = re.sub(r"\s+", " ", clean_title).strip(" -_")

    return {
        "fn_author": fn_author,
        "fn_title": clean_title or stem,
        "collection": collection,
        "series": series,
        "series_index": series_index,
    }


def extract_opf_and_cover(epub_path: Path) -> dict:
    """Lee metadatos OPF e imagen de portada desde un archivo .epub."""
    meta = {
        "title": "",
        "author": "",
        "file_as": "",
        "description": "",
        "language": "es",
        "subjects": [],
        "series": "",
        "series_index": "",
        "cover_bytes": None,
    }

    with zipfile.ZipFile(epub_path, "r") as z:
        names = z.namelist()
        opf_path = None
        if "META-INF/container.xml" in names:
            try:
                cont = z.read("META-INF/container.xml").decode("utf-8", "ignore")
                m = re.search(r'full-path=["\']([^"\']+)["\']', cont)
                if m and m.group(1) in names:
                    opf_path = m.group(1)
            except Exception:
                pass
        if not opf_path:
            cands = [n for n in names if n.lower().endswith(".opf")]
            opf_path = cands[0] if cands else None

        cover_href = None
        opf_dir = os.path.dirname(opf_path) if opf_path else ""

        if opf_path:
            raw_opf = z.read(opf_path)
            try:
                root = ET.fromstring(raw_opf)
                # Buscar namespaces de forma flexible por nombre local
                def local(tag: str) -> str:
                    return tag.split("}", 1)[-1].lower()

                manifest = {}
                cover_id = None

                for el in root.iter():
                    lt = local(el.tag)
                    if lt == "title" and not meta["title"] and el.text:
                        meta["title"] = clean_xml_text(el.text)
                    elif lt == "creator" and not meta["author"] and el.text:
                        meta["author"] = clean_xml_text(el.text)
                        for ak, av in el.attrib.items():
                            if local(ak) == "file-as":
                                meta["file_as"] = clean_xml_text(av)
                    elif lt == "description" and not meta["description"] and el.text:
                        meta["description"] = clean_xml_text(el.text)
                    elif lt == "language" and el.text:
                        lang = clean_xml_text(el.text).lower()[:5]
                        if lang and lang != "und":
                            meta["language"] = lang
                    elif lt == "subject" and el.text:
                        for part in re.split(r"[,;/|]", el.text):
                            p = clean_xml_text(part)
                            if p:
                                meta["subjects"].append(p)
                    elif lt == "meta":
                        mname = (el.attrib.get("name") or "").lower()
                        mprop = (el.attrib.get("property") or "").lower()
                        mcont = el.attrib.get("content") or (el.text or "")
                        if mname == "calibre:series" and mcont.strip():
                            meta["series"] = clean_xml_text(mcont)
                        elif mname == "calibre:series_index" and mcont.strip():
                            meta["series_index"] = clean_xml_text(mcont)
                        elif mprop == "belongs-to-collection" and mcont.strip() and not meta["series"]:
                            meta["series"] = clean_xml_text(mcont)
                        elif mname == "cover" and mcont.strip():
                            cover_id = mcont.strip()
                    elif lt == "item":
                        iid = el.attrib.get("id", "")
                        href = el.attrib.get("href", "")
                        props = el.attrib.get("properties", "")
                        mtype = el.attrib.get("media-type", "")
                        if iid:
                            manifest[iid] = (href, mtype)
                        if "cover-image" in props and href:
                            cover_href = href

                if not cover_href and cover_id and cover_id in manifest:
                    cover_href = manifest[cover_id][0]
            except Exception:
                # Fallback regex si el XML del OPF estuviera mal formado
                opf_str = raw_opf.decode("utf-8", "ignore")
                mt = re.search(r"<dc:title[^>]*>(.*?)</dc:title>", opf_str, re.I | re.S)
                ma = re.search(r"<dc:creator[^>]*>(.*?)</dc:creator>", opf_str, re.I | re.S)
                md = re.search(r"<dc:description[^>]*>(.*?)</dc:description>", opf_str, re.I | re.S)
                if mt:
                    meta["title"] = clean_xml_text(mt.group(1))
                if ma:
                    meta["author"] = clean_xml_text(ma.group(1))
                if md:
                    meta["description"] = clean_xml_text(md.group(1))

        # Localizar bytes de portada
        cover_zip_path = None
        if cover_href:
            joined = os.path.normpath(os.path.join(opf_dir, cover_href)).replace("\\", "/")
            if joined in names:
                cover_zip_path = joined
        if not cover_zip_path:
            # Buscar cover.jpg / cover.jpeg / primera imagen JPEG/PNG
            img_cands = [n for n in names if n.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))]
            for cand in img_cands:
                if "cover" in os.path.basename(cand).lower() or "portada" in os.path.basename(cand).lower():
                    cover_zip_path = cand
                    break
            if not cover_zip_path and img_cands:
                cover_zip_path = img_cands[0]

        if cover_zip_path:
            try:
                meta["cover_bytes"] = z.read(cover_zip_path)
            except Exception:
                meta["cover_bytes"] = None

    return meta


def save_cover_thumbnail(raw_bytes: bytes, dest_path: Path, max_w: int, max_h: int, quality: int) -> bool:
    if not raw_bytes:
        return False
    if Image is None:
        dest_path.write_bytes(raw_bytes)
        return True
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            if img.mode in ("RGBA", "LA", "P"):
                bg = Image.new("RGB", img.size, (255, 255, 255))
                if img.mode == "P":
                    img = img.convert("RGBA")
                bg.paste(img, mask=img.split()[-1] if img.mode in ("RGBA", "LA") else None)
                img = bg
            elif img.mode != "RGB":
                img = img.convert("RGB")
            img.thumbnail((max_w, max_h), Image.Resampling.LANCZOS)
            img.save(dest_path, format="JPEG", quality=quality, optimize=True, progressive=False)
            return True
    except Exception:
        return False


def normalize_tags(raw_subjects: list[str], title: str, file_size: int) -> list[str]:
    seen = set()
    result = []
    for s in raw_subjects:
        norm = strip_accents(s).lower().strip()
        if norm in ("spanish", "es", "general interest", "espacio", "planetas"):
            continue
        mapped = TAG_NORMALIZATION.get(norm)
        if mapped:
            if mapped not in seen:
                seen.add(mapped)
                result.append(mapped)
    # Clasificación auxiliar si no tenía etiqueta de formato
    if "Relatos" not in seen and "Novela" not in seen:
        if file_size < 45 * 1024:
            result.append("Relatos")
            seen.add("Relatos")
    if "Ciencia Ficción" not in seen:
        result.insert(0, "Ciencia Ficción")
    return result


def detect_collections(hints: dict, meta: dict, title: str, file_size: int) -> list[str]:
    cols = []
    if hints["collection"]:
        cols.append(hints["collection"])
    if re.search(r"\bpremios?\s+(hugo|nebula|locus|ignotus|campbell|minotauro|ditmar)\b", title, re.I):
        cols.append("Premios y Antologías")
    if hints["series"] or meta["series"]:
        cols.append("Sagas y Series")
    if file_size < 45 * 1024:
        cols.append("Relatos Cortos")
    elif not cols:
        cols.append("Novelas Independientes")
    # Preservar orden sin duplicados
    out = []
    for c in cols:
        if c not in out:
            out.append(c)
    return out


def build(config_path: Path, clean: bool = True) -> None:
    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    source_dir = Path(cfg["source_dir"])
    output_dir = (BASE_DIR / cfg["output_dir"]).resolve()

    if not source_dir.exists():
        print(f"[ERROR] No existe la carpeta fuente: {source_dir}", file=sys.stderr)
        sys.exit(1)

    exclude_dirs = {d.lower() for d in cfg.get("exclude_dirs", ["ORIGINAL", "backup", "backups"])}
    epub_files = []
    for p in source_dir.rglob("*"):
        if not (p.is_file() and p.suffix.lower() == ".epub"):
            continue
        rel_parts = p.relative_to(source_dir).parts[:-1]
        if any(part.lower() in exclude_dirs for part in rel_parts):
            continue
        epub_files.append(p)
    epub_files.sort(key=lambda p: sort_key_ascii(p.name))

    if not epub_files:
        print(f"[ERROR] No se encontraron archivos .epub en {source_dir}", file=sys.stderr)
        sys.exit(1)

    books_dir = output_dir / "books"
    covers_dir = output_dir / "covers"

    if clean and output_dir.exists():
        shutil.rmtree(output_dir)

    books_dir.mkdir(parents=True, exist_ok=True)
    if cfg.get("include_covers", True):
        covers_dir.mkdir(parents=True, exist_ok=True)

    used_slugs = set()
    books = []
    covers_ok = 0
    total_book_bytes = 0
    total_cover_bytes = 0
    max_summary = int(cfg.get("max_summary_chars", 500))

    print(f"Procesando {len(epub_files)} EPUBs desde: {source_dir}")

    for idx, src_path in enumerate(epub_files, 1):
        fsize = src_path.stat().st_size
        mtime = dt.datetime.fromtimestamp(src_path.stat().st_mtime, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        hints = parse_filename_hints(src_path.name)
        meta = extract_opf_and_cover(src_path)

        title = meta["title"] or hints["fn_title"]
        raw_author = meta["author"] or hints["fn_author"]
        author = normalize_author_display(raw_author)
        author_sort = derive_author_sort(author, meta["file_as"], hints["fn_author"])
        author_slug = slugify(author, 60)

        series = meta["series"] or hints["series"]
        series_index = meta["series_index"] or hints["series_index"]

        summary = meta["description"]
        if len(summary) > max_summary:
            summary = summary[: max_summary - 1].rstrip() + "…"

        tags = normalize_tags(meta["subjects"], title, fsize)
        collections = detect_collections(hints, meta, title, fsize)

        # Slug único y corto (ASCII seguro para ESP32 / URLs)
        base_slug = slugify(f"{author_sort.split(',')[0]}-{title}", 64)
        slug = base_slug
        n = 2
        while slug in used_slugs:
            slug = f"{base_slug}-{n}"
            n += 1
        used_slugs.add(slug)

        dest_epub = books_dir / f"{slug}.epub"
        shutil.copy2(src_path, dest_epub)
        total_book_bytes += fsize

        cover_rel = ""
        if cfg.get("include_covers", True) and meta["cover_bytes"]:
            dest_cover = covers_dir / f"{slug}.jpg"
            if save_cover_thumbnail(
                meta["cover_bytes"],
                dest_cover,
                int(cfg.get("cover_max_width", 240)),
                int(cfg.get("cover_max_height", 360)),
                int(cfg.get("cover_quality", 72)),
            ):
                cover_rel = f"/covers/{slug}.jpg"
                covers_ok += 1
                total_cover_bytes += dest_cover.stat().st_size

        # ID estable tipo URN
        uid = hashlib.sha1(f"{author}|{title}|{slug}".encode("utf-8")).hexdigest()[:16]

        # Nombre limpio para descarga en el Xteink
        dl_name = f"{slug}.epub"

        books.append(
            {
                "id": f"urn:xteink:book:{uid}",
                "slug": slug,
                "title": title,
                "title_sort": sort_key_ascii(title),
                "author": author,
                "author_sort": sort_key_ascii(author_sort),
                "author_display_sort": author_sort,
                "author_slug": author_slug,
                "language": meta["language"] or "es",
                "summary": summary,
                "series": series,
                "series_index": series_index,
                "collections": collections,
                "tags": tags,
                "size": fsize,
                "updated": mtime,
                "href": f"/books/{slug}.epub",
                "download_name": dl_name,
                "cover": cover_rel,
            }
        )

    # Orden predeterminado por título
    books.sort(key=lambda b: (b["title_sort"], b["author_sort"]))

    now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    catalog = {
        "title": cfg.get("library_title", "CI&FI Xteink OPDS"),
        "subtitle": cfg.get("library_subtitle", "Biblioteca OPDS para Xteink"),
        "author": cfg.get("library_author", "Xteink Biblio OPDS"),
        "page_size": int(cfg.get("page_size", 25)),
        "updated": now_iso,
        "book_count": len(books),
        "books": books,
    }

    catalog_path = output_dir / "catalog.json"
    catalog_path.write_text(json.dumps(catalog, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    # Archivo vacío _headers para asegurar cabeceras limpias en Cloudflare Pages
    headers_txt = (
        "/books/*\n"
        "  Content-Type: application/epub+zip\n"
        "  Cache-Control: private, max-age=86400\n\n"
        "/covers/*\n"
        "  Content-Type: image/jpeg\n"
        "  Cache-Control: private, max-age=604800\n"
    )
    (output_dir / "_headers").write_text(headers_txt, encoding="utf-8")

    cat_kb = catalog_path.stat().st_size / 1024
    print("\n" + "=" * 60)
    print("  BUILD COMPLETADO")
    print("=" * 60)
    print(f"  Libros procesados : {len(books)}")
    print(f"  Portadas JPEG     : {covers_ok} ({total_cover_bytes / (1024*1024):.2f} MB)")
    print(f"  Peso EPUBs        : {total_book_bytes / (1024*1024):.2f} MB")
    print(f"  Peso catalog.json : {cat_kb:.1f} KB")
    print(f"  Peso total dist/  : {(total_book_bytes + total_cover_bytes + catalog_path.stat().st_size) / (1024*1024):.2f} MB")
    print(f"  Salida            : {output_dir}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Construye dist/ para xteink_biblio_opds.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="Ruta a config.json")
    parser.add_argument("--no-clean", action="store_true", help="No borrar dist/ antes de construir")
    args = parser.parse_args()
    build(args.config, clean=not args.no_clean)
