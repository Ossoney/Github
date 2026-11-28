#!/usr/bin/env python3
"""
build_catalog.py — Generador de catálogo OPDS para xteink_biblio_opds.

Mantiene EXACTAMENTE la estructura de carpetas de la biblioteca fuente,
sin crear criterios, categorías ni agrupaciones adicionales.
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
CF_PAGES_MAX_FILE_BYTES = 25 * 1024 * 1024  # 25 MiB límite por archivo en Cloudflare Pages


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


def natural_sort_key(text: str):
    parts = re.split(r"(\d+)", strip_accents(text or "").lower())
    return [int(p) if p.isdigit() else p for p in parts]


def normalize_author_display(raw_author: str) -> str:
    a = clean_xml_text(raw_author)
    if not a:
        return "Autor desconocido"
    if "&" in a or ";" in a:
        return a
    if a.count(",") == 1:
        last, first = [p.strip() for p in a.split(",", 1)]
        if first and last and not re.search(r"\b(jr|sr|iii|ii)\b", first, re.I):
            return f"{first} {last}"
    return a


def parse_filename_fallback(filename: str) -> tuple[str, str]:
    stem = Path(filename).stem
    stem = re.sub(r"_(X3|X4p|X4|Xteink)$", "", stem, flags=re.I).strip()
    if " - " in stem:
        a, t = stem.split(" - ", 1)
        t = re.sub(r"\(r\d+(?:\.\d+)?[^)]*\)", "", t, flags=re.I)
        t = re.sub(r"\s+", " ", t).strip()
        return a.strip(), t or stem
    return "", stem


def extract_opf_and_cover(epub_path: Path) -> dict:
    meta = {
        "title": "",
        "author": "",
        "description": "",
        "language": "es",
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
                    elif lt == "description" and not meta["description"] and el.text:
                        meta["description"] = clean_xml_text(el.text)
                    elif lt == "language" and el.text:
                        lang = clean_xml_text(el.text).lower()[:5]
                        if lang and lang != "und":
                            meta["language"] = lang
                    elif lt == "meta":
                        mname = (el.attrib.get("name") or "").lower()
                        mcont = el.attrib.get("content") or (el.text or "")
                        if mname == "cover" and mcont.strip():
                            cover_id = mcont.strip()
                    elif lt == "item":
                        iid = el.attrib.get("id", "")
                        href = el.attrib.get("href", "")
                        props = el.attrib.get("properties", "")
                        if iid:
                            manifest[iid] = href
                        if "cover-image" in props and href:
                            cover_href = href

                if not cover_href and cover_id and cover_id in manifest:
                    cover_href = manifest[cover_id]
            except Exception:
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

        cover_zip_path = None
        if cover_href:
            joined = os.path.normpath(os.path.join(opf_dir, cover_href)).replace("\\", "/")
            if joined in names:
                cover_zip_path = joined
        if not cover_zip_path:
            img_cands = [n for n in names if n.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))]
            for cand in img_cands:
                bname = os.path.basename(cand).lower()
                if "cover" in bname or "portada" in bname:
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


def build(config_path: Path, clean: bool = True) -> None:
    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    source_dir = Path(cfg["source_dir"])
    output_dir = (BASE_DIR / cfg["output_dir"]).resolve()

    if not source_dir.exists():
        print(f"[ERROR] No existe la carpeta fuente: {source_dir}", file=sys.stderr)
        sys.exit(1)

    exclude_dirs = {d.lower() for d in cfg.get("exclude_dirs", ["ORIGINAL", "originales", "backup", "backups", ".git"])}

    books_dir = output_dir / "books"
    covers_dir = output_dir / "covers"

    if clean and output_dir.exists():
        shutil.rmtree(output_dir)

    books_dir.mkdir(parents=True, exist_ok=True)
    if cfg.get("include_covers", True):
        covers_dir.mkdir(parents=True, exist_ok=True)

    # Construir árbol exacto de carpetas
    folders: dict[str, dict] = {}

    def ensure_folder(rel_posix: str) -> dict:
        if rel_posix in folders:
            return folders[rel_posix]
        if rel_posix == "":
            node = {
                "path": "",
                "name": cfg.get("library_title", "CI&FI Xteink OPDS"),
                "parent": None,
                "subfolders": [],
                "book_indices": [],
                "total_books": 0,
            }
            folders[""] = node
            return node
        parts = rel_posix.split("/")
        parent_path = "/".join(parts[:-1])
        parent_node = ensure_folder(parent_path)
        node = {
            "path": rel_posix,
            "name": parts[-1],
            "parent": parent_path,
            "subfolders": [],
            "book_indices": [],
            "total_books": 0,
        }
        folders[rel_posix] = node
        if rel_posix not in parent_node["subfolders"]:
            parent_node["subfolders"].append(rel_posix)
        return node

    ensure_folder("")

    # Recorrer carpeta fuente respetando carpetas y excluyendo respaldos
    epub_entries: list[tuple[str, Path]] = []
    for dp, dns, fns in os.walk(source_dir):
        dns[:] = sorted([d for d in dns if d.lower() not in exclude_dirs], key=natural_sort_key)
        rel_dir = os.path.relpath(dp, source_dir)
        rel_posix = "" if rel_dir == "." else rel_dir.replace("\\", "/")
        for fn in sorted(fns, key=natural_sort_key):
            if fn.lower().endswith(".epub"):
                epub_entries.append((rel_posix, Path(dp) / fn))

    if not epub_entries:
        print(f"[ERROR] No se encontraron archivos .epub en {source_dir}", file=sys.stderr)
        sys.exit(1)

    used_slugs = set()
    books = []
    covers_ok = 0
    total_book_bytes = 0
    total_cover_bytes = 0
    oversized = []
    max_summary = int(cfg.get("max_summary_chars", 500))

    print(f"Procesando {len(epub_entries)} EPUBs desde: {source_dir}")

    for folder_path, src_path in epub_entries:
        fsize = src_path.stat().st_size
        if fsize > CF_PAGES_MAX_FILE_BYTES:
            oversized.append((str(src_path), fsize))

        mtime = dt.datetime.fromtimestamp(src_path.stat().st_mtime, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        fn_author, fn_title = parse_filename_fallback(src_path.name)
        meta = extract_opf_and_cover(src_path)

        title = meta["title"] or fn_title
        author = normalize_author_display(meta["author"] or fn_author)

        summary = meta["description"]
        if len(summary) > max_summary:
            summary = summary[: max_summary - 1].rstrip() + "…"

        # Slug ASCII único y corto para URL segura en ESP32/CrossPoint
        folder_prefix = slugify(folder_path.split("/")[-1], 18) if folder_path else "root"
        base_slug = slugify(f"{folder_prefix}-{src_path.stem}", 72)
        base_slug = re.sub(r"-(x3|x4p|x4|xteink)$", "", base_slug)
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

        uid = hashlib.sha1(f"{folder_path}/{src_path.name}".encode("utf-8")).hexdigest()[:16]
        book_idx = len(books)

        books.append(
            {
                "id": f"urn:xteink:book:{uid}",
                "slug": slug,
                "folder": folder_path,
                "filename": src_path.name,
                "title": title,
                "author": author,
                "language": meta["language"] or "es",
                "summary": summary,
                "size": fsize,
                "updated": mtime,
                "href": f"/books/{slug}.epub",
                "cover": cover_rel,
            }
        )

        fnode = ensure_folder(folder_path)
        fnode["book_indices"].append(book_idx)

    # Ordenar subcarpetas y calcular totales recursivos
    def finalize_folder(path: str) -> int:
        node = folders[path]
        node["subfolders"].sort(key=lambda p: natural_sort_key(folders[p]["name"]))
        total = len(node["book_indices"])
        for sub in node["subfolders"]:
            total += finalize_folder(sub)
        node["total_books"] = total
        return total

    finalize_folder("")

    now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    catalog = {
        "title": cfg.get("library_title", "CI&FI Xteink OPDS"),
        "subtitle": cfg.get("library_subtitle", "Biblioteca OPDS para Xteink"),
        "page_size": int(cfg.get("page_size", 25)),
        "updated": now_iso,
        "book_count": len(books),
        "folders": folders,
        "books": books,
    }

    catalog_path = output_dir / "catalog.json"
    catalog_path.write_text(json.dumps(catalog, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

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
    print("  BUILD COMPLETADO (ESTRUCTURA EXACTA DE CARPETAS)")
    print("=" * 60)
    print(f"  Libros procesados : {len(books)}")
    print(f"  Carpetas          : {len(folders) - 1}")
    for sub in folders[""]["subfolders"]:
        sn = folders[sub]
        sub_info = f" ({len(sn['subfolders'])} subcarpetas)" if sn["subfolders"] else ""
        print(f"    - {sn['name']}: {sn['total_books']} libros{sub_info}")
    print(f"  Portadas JPEG     : {covers_ok} ({total_cover_bytes / (1024*1024):.2f} MB)")
    print(f"  Peso EPUBs        : {total_book_bytes / (1024*1024):.2f} MB")
    print(f"  Peso catalog.json : {cat_kb:.1f} KB")
    print(f"  Peso total dist/  : {(total_book_bytes + total_cover_bytes + catalog_path.stat().st_size) / (1024*1024):.2f} MB")
    print(f"  Salida            : {output_dir}")

    if oversized:
        print("\n[AVISO] Archivos > 25 MiB (superan límite por archivo de Cloudflare Pages):")
        for fp, sz in oversized:
            print(f"  - {sz / (1024*1024):.2f} MB: {fp}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Construye dist/ replicando las carpetas exactas.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="Ruta a config.json")
    parser.add_argument("--no-clean", action="store_true", help="No borrar dist/ antes de construir")
    args = parser.parse_args()
    build(args.config, clean=not args.no_clean)
