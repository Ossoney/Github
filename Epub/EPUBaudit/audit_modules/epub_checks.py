"""
Motor de inspección individual de archivos EPUB (100% SOLO LECTURA).
Jamás abre ningún EPUB en modo escritura ni modifica metadatos ni archivos en disco.
Soporta dos perfiles:
  - 'fast': ZIP, mimetype, container, DRM, OPF, manifest, spine, TOC, metadatos, tamaños.
  - 'deep': Todo lo anterior + validación XML de XHTML, mojibake, idioma real del texto,
            páginas vacías, enlaces/notas, CSS/fuentes e inspección de imágenes con Pillow.
"""

import hashlib
import io
import os
import posixpath
import re
import unicodedata
import urllib.parse
import warnings
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

try:
    from PIL import Image, ImageStat, UnidentifiedImageError
    Image.MAX_IMAGE_PIXELS = 200_000_000
    warnings.filterwarnings("ignore", category=UserWarning, module="PIL")
    _PIL_AVAILABLE = True
except ImportError:
    _PIL_AVAILABLE = False

try:
    import lxml.etree as LET
    _LXML_AVAILABLE = True
except ImportError:
    _LXML_AVAILABLE = False


# =========================================================
# CONSTANTES Y PATRONES
# =========================================================

OS_JUNK_PATTERNS = (
    "__macosx/",
    ".ds_store",
    "thumbs.db",
    "desktop.ini",
    "itunesmetadata.plist",
    "itunesartwork",
    "calibre_bookmarks.txt",
)

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".svg"}
RASTER_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tif", ".tiff"}
XHTML_EXTS = {".xhtml", ".html", ".htm"}
FONT_EXTS = {".ttf", ".otf", ".woff", ".woff2"}

EXPECTED_MIME_BY_EXT: Dict[str, Set[str]] = {
    ".xhtml": {"application/xhtml+xml", "text/html"},
    ".html": {"application/xhtml+xml", "text/html"},
    ".htm": {"application/xhtml+xml", "text/html"},
    ".css": {"text/css"},
    ".ncx": {"application/x-dtbncx+xml"},
    ".jpg": {"image/jpeg"},
    ".jpeg": {"image/jpeg"},
    ".png": {"image/png"},
    ".gif": {"image/gif"},
    ".svg": {"image/svg+xml"},
    ".webp": {"image/webp"},
    ".bmp": {"image/bmp"},
    ".ttf": {"font/ttf", "font/truetype", "application/x-font-ttf", "application/font-sfnt", "application/x-font-truetype"},
    ".otf": {"font/otf", "application/vnd.ms-opentype", "application/x-font-opentype", "application/font-sfnt"},
    ".woff": {"font/woff", "application/font-woff"},
    ".woff2": {"font/woff2"},
}

FONT_OBFUSCATION_ALGS = {
    "http://www.idpf.org/2008/embedding",
    "http://ns.adobe.com/pdf/enc#RC",
}

BAD_TITLE_VALUES = {
    "unknown", "desconocido", "sin titulo", "sin título", "untitled",
    "document", "documento", "libro", "book", "title", "titulo", "título",
}

BAD_AUTHOR_VALUES = {
    "unknown", "desconocido", "autor desconocido", "sin autor", "author",
    "user", "admin", "administrator", "calibre", "microsoft", "hp", "canon",
}

COLLECTIVE_AUTHOR_VARIANTS = {
    "vvaa", "aavv", "varios", "variosautores", "autoresvarios",
    "variosautoresas", "autoresasvarios", "various", "variousauthors",
    "colectivo", "autorcolectivo", "antologia", "anonimo",
}

VALID_ISO_639_BASE = {
    "es", "spa", "en", "eng", "fr", "fra", "fre", "de", "deu", "ger",
    "it", "ita", "pt", "por", "ca", "cat", "gl", "glg", "eu", "eus", "baq",
    "ru", "rus", "zh", "zho", "chi", "ja", "jpn", "ko", "kor", "pl", "pol",
    "nl", "nld", "dut", "sv", "swe", "da", "dan", "no", "nor", "fi", "fin",
    "tr", "tur", "ar", "ara", "he", "heb", "el", "ell", "gre", "la", "lat",
    "ro", "ron", "rum", "cs", "ces", "cze", "hu", "hun", "uk", "ukr",
}

# Stopwords distintivas por idioma para detección ligera y rápida sin dependencias
LANG_STOPWORDS: Dict[str, Set[str]] = {
    "es": {"el", "la", "los", "las", "que", "de", "en", "por", "para", "con", "una", "pero", "como", "más", "sus", "entre", "había", "está", "también", "cuando", "sobre", "todo", "desde", "porque", "estaba", "donde", "hacia"},
    "en": {"the", "and", "that", "have", "with", "this", "from", "they", "would", "there", "their", "what", "about", "which", "when", "were", "been", "into", "could", "through", "before", "because"},
    "fr": {"les", "des", "une", "dans", "pour", "avec", "plus", "mais", "comme", "tout", "était", "sont", "cette", "elle", "nous", "vous", "fait", "aussi", "leur", "être", "sans"},
    "pt": {"não", "uma", "para", "com", "mais", "como", "mas", "pelo", "pela", "está", "isso", "também", "entre", "sobre", "quando", "muito", "ainda", "depois", "porque", "estava"},
    "ca": {"els", "les", "amb", "per", "una", "més", "com", "però", "això", "també", "entre", "quan", "havia", "estava", "aquest", "aquesta", "fins", "seva", "seus", "dels"},
    "gl": {"os", "as", "unha", "para", "coa", "polo", "pola", "máis", "pero", "tamén", "cando", "estaba", "entre", "sobre", "porque", "dende", "aquel", "aquela", "mentres", "despois"},
    "it": {"che", "non", "per", "una", "con", "sono", "della", "nella", "anche", "come", "questo", "questa", "stato", "aveva", "degli", "delle", "perché", "quando", "sempre", "tutto"},
    "de": {"der", "die", "das", "und", "nicht", "ein", "eine", "mit", "sich", "auf", "für", "ist", "den", "dem", "des", "war", "aber", "auch", "noch", "nach", "über", "wenn"},
}

HTML4_NAMED_ENTITIES_RE = re.compile(
    r"&(nbsp|mdash|ndash|laquo|raquo|ldquo|rdquo|lsquo|rsquo|hellip|copy|reg|trade|aacute|eacute|iacute|oacute|uacute|ntilde|uuml|iquest|iexcl|Aacute|Eacute|Iacute|Oacute|Uacute|Ntilde);"
)

MOJIBAKE_RE = re.compile(
    r"(?:Ã[¡©­³º±\x81\x89\x8d\x93\x9a\x91¤«¯¶¼]|Â[¿¡«»°·\xa0]|â€[“”‘’—–…\x9d]|\ufffd)"
)

ILLEGAL_XML_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

SPAM_PATTERNS = [
    re.compile(r"descargad[oa]\s+(?:en|de|desde)\s+(?:www\.|https?://|[a-z0-9-]+\.(?:com|net|org|es|info|me|cc))", re.I),
    re.compile(r"lectulandia|epubgratis|bajaebooks|espaebook|ebiblioteca\.org|leelibros|librosgratisxd", re.I),
    re.compile(r"visita\s+nuestra\s+web\s+para\s+m[aá]s\s+libros", re.I),
]

SAMPLE_PREVIEW_PATTERNS = [
    re.compile(r"you have either reached a page that is unavailable for viewing", re.I),
    re.compile(r"fin de la muestra|muestra gratuita|este es un fragmento promocional|primer cap[ií]tulo gratuito", re.I),
]

SERIES_IN_TITLE_RE = re.compile(r"^\s*\[([^\]]+\s+\d+(?:\.\d+)?)\]\s*(.+)$")
# ID de catálogo ePubLibre: aparece tras el título (nunca un prefijo de colección como "[02] Autor - Título")
EPL_ID_RE = re.compile(r"\s-\s.+\[(\d{2,7})\](?=\s*(?:\(|\[|_X\d|[\s.]|$))", re.I)
EPL_REV_RE = re.compile(r"[\(\[]\s*(r\d+(?:\.\d+)+(?:\s+[^\)\]]{1,25})?)\s*[\)\]]", re.I)

ENGLISH_SUBJECTS = {
    "fiction", "nonfiction", "non-fiction", "science fiction", "fantasy",
    "mystery", "thriller", "romance", "horror", "history", "biography",
    "self-help", "young adult", "juvenile fiction", "general", "literary",
    "historical fiction", "detective", "suspense", "essays", "poetry",
}


# =========================================================
# HELPERS PUROS
# =========================================================

def _strip_accents_alnum(text: str) -> str:
    norm = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]", "", norm)


def _norm_zip_href(base_dir: str, href: str) -> str:
    clean_href = urllib.parse.unquote(href.split("#", 1)[0].split("?", 1)[0]).replace("\\", "/")
    if base_dir:
        return posixpath.normpath(posixpath.join(base_dir, clean_href))
    return posixpath.normpath(clean_href)


def _detect_magic_format(header: bytes) -> Optional[str]:
    if header.startswith(b"%PDF-"):
        return "PDF"
    if header.startswith(b"Rar!\x1a\x07"):
        return "RAR"
    if header.startswith(b"7z\xbc\xaf\x27\x1c"):
        return "7Z"
    if len(header) >= 68 and header[60:68] == b"BOOKMOBI":
        return "MOBI/AZW"
    stripped = header.lstrip().lower()
    if stripped.startswith((b"<!doctype html", b"<html", b"<?xml")):
        return "HTML/XML"
    return None


def _detect_image_magic(data: bytes) -> Optional[str]:
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data.startswith(b"BM"):
        return "bmp"
    if data.startswith((b"II*\x00", b"MM\x00*")):
        return "tiff"
    head = data[:256].lstrip().lower()
    if b"<svg" in head:
        return "svg"
    return None


def _is_valid_isbn(raw: str) -> Tuple[bool, Optional[str]]:
    """Valida dígito de control de ISBN-10 o ISBN-13 si parece un ISBN."""
    text = (raw or "").strip()
    m13 = re.search(r"(97[89][-\s]?(?:\d[-\s]?){9}\d)", text)
    if m13:
        digits = re.sub(r"[^0-9]", "", m13.group(1))
        if len(digits) == 13:
            total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(digits[:12]))
            check = (10 - (total % 10)) % 10
            return (check == int(digits[12])), digits
    m10 = re.search(r"(?:isbn[:\s-]*)?((?:\d[-\s]?){9}[\dXx])\b", text, re.I)
    if m10 and ("isbn" in text.lower() or re.fullmatch(r"[\dX\-\s]{10,17}", text, re.I)):
        digits = re.sub(r"[^0-9X]", "", m10.group(1).upper())
        if len(digits) == 10:
            total = sum((10 if d == "X" else int(d)) * (10 - i) for i, d in enumerate(digits))
            return (total % 11 == 0), digits
    return True, None


def _is_valid_iso_date(date_str: str) -> bool:
    s = (date_str or "").strip()
    if not s:
        return True
    if s.startswith("0101-01-01") or s.startswith("0000") or "-00" in s:
        return False
    return bool(re.match(r"^\d{4}(?:-\d{2}(?:-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?)?)?$", s))


def _detect_text_language(text: str) -> Optional[str]:
    words = re.findall(r"[a-záéíóúüñàèìòùç]{2,}", text.lower())
    if len(words) < 80:
        return None
    sample = words[:2500]
    scores: Dict[str, int] = {}
    for lang, sw in LANG_STOPWORDS.items():
        scores[lang] = sum(1 for w in sample if w in sw)
    best_lang, best_score = max(scores.items(), key=lambda kv: kv[1])
    if best_score < max(12, int(len(sample) * 0.04)):
        return None
    # Evitar ambigüedades leves entre idiomas ibéricos cercanos salvo ventaja clara
    sorted_scores = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    if len(sorted_scores) > 1 and sorted_scores[1][1] > 0:
        ratio = best_score / sorted_scores[1][1]
        if ratio < 1.25 and {best_lang, sorted_scores[1][0]} <= {"es", "gl", "pt", "ca"}:
            return None
    return best_lang


def _norm_lang_code(lang: str) -> str:
    base = re.split(r"[-_]", (lang or "").strip().lower())[0]
    mapping = {"spa": "es", "eng": "en", "fra": "fr", "fre": "fr", "cat": "ca",
               "glg": "gl", "por": "pt", "ita": "it", "deu": "de", "ger": "de"}
    return mapping.get(base, base)


def _is_solid_image(im: "Image.Image") -> bool:
    try:
        work = im
        if work.mode == "P" and "transparency" in work.info:
            work = work.convert("RGBA")
        if work.mode == "RGBA":
            extrema = work.getextrema()
            if extrema[3] == (0, 0):
                return True
        gray = work.convert("L")
        stat = ImageStat.Stat(gray)
        if stat.var and stat.var[0] < 0.8 and (stat.mean[0] >= 248 or stat.mean[0] <= 8):
            return True
    except Exception:
        pass
    return False


def _xml_parse_strict(data: bytes) -> Tuple[Optional[Any], Optional[str]]:
    if _LXML_AVAILABLE:
        try:
            parser = LET.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
            root = LET.fromstring(data, parser=parser)
            return root, None
        except Exception as e:
            return None, str(e)
    try:
        root = ET.fromstring(data)
        return root, None
    except Exception as e:
        return None, str(e)


def _xml_parse_tolerant(data: bytes) -> Optional[Any]:
    root, _ = _xml_parse_strict(data)
    if root is not None:
        return root
    # Fallback tolerante para rescatar metadatos aunque el XML esté roto
    cleaned = data.lstrip(b"\xef\xbb\xbf")
    if _LXML_AVAILABLE:
        try:
            parser = LET.XMLParser(recover=True, resolve_entities=False, no_network=True)
            return LET.fromstring(cleaned, parser=parser)
        except Exception:
            return None
    try:
        return ET.fromstring(cleaned)
    except Exception:
        return None


def _local_tag(elem: Any) -> str:
    tag = elem.tag
    if not isinstance(tag, str):
        return ""
    if "}" in tag:
        return tag.rsplit("}", 1)[1].lower()
    return tag.lower()


# =========================================================
# MOTOR PRINCIPAL DE AUDITORÍA DE UN EPUB
# =========================================================

def audit_single_epub(file_path_str: str, config: Dict[str, Any]) -> Dict[str, Any]:
    """
    Audita un único archivo EPUB en modo estrictamente SOLO LECTURA.
    Retorna un diccionario serializable a JSON con:
      - file_path, file_name, size_bytes, issues: [{code, detail}], meta: {...}
    """
    path = Path(file_path_str)
    profile = config.get("profile", "deep")
    max_chapter_bytes = int(config.get("max_chapter_kb", 300)) * 1024
    max_img_w = int(config.get("max_image_width_px", 2000))
    max_img_bytes = int(config.get("max_image_size_kb", 1500)) * 1024
    min_cover_w = int(config.get("min_cover_width_px", 300))
    min_book_words = int(config.get("min_book_words", 300))
    max_xhtml_sample = int(config.get("max_xhtml_sample_per_book", 60))
    max_img_sample = int(config.get("max_images_check_per_book", 80))

    issues: List[Dict[str, str]] = []
    seen_codes: Set[str] = set()

    def add_issue(code: str, detail: str, allow_multi: bool = False) -> None:
        if not allow_multi and code in seen_codes:
            return
        seen_codes.add(code)
        issues.append({"code": code, "detail": detail[:240]})

    meta: Dict[str, Any] = {
        "title": "",
        "authors": [],
        "file_as": "",
        "language": "",
        "detected_language": "",
        "epub_version": "",
        "series": "",
        "series_index": "",
        "isbn": "",
        "epl_id": "",
        "epl_rev": "",
        "subjects_count": 0,
        "has_cover": False,
        "xhtml_count": 0,
        "image_count": 0,
        "max_chapter_kb": 0.0,
        "word_count_est": 0,
        "is_fixed_layout": False,
        "content_fingerprint": "",
    }

    # Extraer ID y revisión ePubLibre del nombre de archivo
    m_epl = EPL_ID_RE.search(path.name)
    if m_epl:
        meta["epl_id"] = m_epl.group(1)
    m_rev = EPL_REV_RE.search(path.name)
    if m_rev:
        meta["epl_rev"] = m_rev.group(1).strip()

    # ---------------------------------------------------------
    # 1. VERIFICACIÓN FÍSICA Y CONTENEDOR ZIP
    # ---------------------------------------------------------
    try:
        size_bytes = path.stat().st_size
    except OSError as e:
        add_issue("ZIP-001", f"No se puede acceder al archivo: {e}")
        return {"file_path": str(path), "file_name": path.name, "size_bytes": 0, "issues": issues, "meta": meta}

    if size_bytes == 0:
        add_issue("ZIP-001", "Archivo vacío (0 bytes).")
        return {"file_path": str(path), "file_name": path.name, "size_bytes": 0, "issues": issues, "meta": meta}

    try:
        with open(path, "rb") as fh:
            magic_head = fh.read(128)
    except OSError as e:
        add_issue("ZIP-001", f"Error leyendo archivo: {e}")
        return {"file_path": str(path), "file_name": path.name, "size_bytes": size_bytes, "issues": issues, "meta": meta}

    disguised = _detect_magic_format(magic_head)
    if disguised:
        add_issue("ZIP-002", f"Cabecera real detectada: {disguised} (no es un ZIP/EPUB).")
        return {"file_path": str(path), "file_name": path.name, "size_bytes": size_bytes, "issues": issues, "meta": meta}

    try:
        zf = zipfile.ZipFile(path, "r")
    except (zipfile.BadZipFile, OSError) as e:
        add_issue("ZIP-001", f"Archivo ZIP corrupto: {e}")
        return {"file_path": str(path), "file_name": path.name, "size_bytes": size_bytes, "issues": issues, "meta": meta}

    with zf:
        infolist = zf.infolist()
        if not infolist:
            add_issue("ZIP-001", "Archivo ZIP sin ninguna entrada.")
            return {"file_path": str(path), "file_name": path.name, "size_bytes": size_bytes, "issues": issues, "meta": meta}

        # Nombres, duplicados, rutas inválidas, basura SO y compresión
        name_counts: Dict[str, int] = {}
        invalid_paths: List[str] = []
        junk_entries: List[str] = []
        bad_comp_entries: List[str] = []
        file_infos: Dict[str, zipfile.ZipInfo] = {}
        lower_to_exact: Dict[str, str] = {}

        for info in infolist:
            fname = info.filename
            name_counts[fname] = name_counts.get(fname, 0) + 1
            if not fname.endswith("/"):
                file_infos[fname] = info
                lower_to_exact[fname.lower()] = fname

            if "\\" in fname or fname.startswith("/") or ".." in fname.split("/"):
                invalid_paths.append(fname)

            low = fname.lower()
            if any(p in low for p in OS_JUNK_PATTERNS) or low.endswith(".bak"):
                junk_entries.append(fname)

            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                bad_comp_entries.append(f"{fname} (tipo={info.compress_type})")

        dup_zip = [k for k, v in name_counts.items() if v > 1]
        if dup_zip:
            add_issue("ZIP-008", f"{len(dup_zip)} entrada(s) duplicada(s) en ZIP (ej. {dup_zip[0]})")
        if invalid_paths:
            add_issue("ZIP-007", f"{len(invalid_paths)} ruta(s) ZIP inválida(s) (ej. {invalid_paths[0]})")
        if junk_entries:
            add_issue("ZIP-009", f"{len(junk_entries)} archivo(s) basura SO/editor (ej. {junk_entries[0]})")
        if bad_comp_entries:
            add_issue("ZIP-010", f"Compresión no estándar: {bad_comp_entries[0]}")

        # Comprobar mimetype
        if "mimetype" not in file_infos:
            add_issue("ZIP-003", "Falta el archivo 'mimetype' en la raíz del ZIP.")
        else:
            try:
                mt_bytes = zf.read("mimetype")
                if mt_bytes != b"application/epub+zip":
                    preview = mt_bytes.decode("utf-8", errors="replace").strip()[:40]
                    add_issue("ZIP-003", f"Contenido de mimetype inválido: '{preview}'")
            except Exception as e:
                add_issue("ZIP-003", f"Error leyendo mimetype: {e}")

            first_info = infolist[0]
            mt_info = file_infos["mimetype"]
            mt_problems = []
            if first_info.filename != "mimetype":
                mt_problems.append(f"no es la primera entrada (primera: {first_info.filename})")
            if mt_info.compress_type != zipfile.ZIP_STORED:
                mt_problems.append("está comprimido (debe ser STORED)")
            if mt_problems:
                add_issue("ZIP-004", "; ".join(mt_problems))

        # Comprobar DRM / encryption.xml
        obfuscated_fonts: Set[str] = set()
        if "META-INF/encryption.xml" in file_infos:
            try:
                enc_data = zf.read("META-INF/encryption.xml")
                enc_root = _xml_parse_tolerant(enc_data)
                real_drm_uris: List[str] = []
                if enc_root is not None:
                    for enc_el in enc_root.iter():
                        if _local_tag(enc_el) == "encrypteddata":
                            alg = ""
                            uri = ""
                            for sub in enc_el.iter():
                                lt = _local_tag(sub)
                                if lt == "encryptionmethod":
                                    alg = sub.attrib.get("Algorithm", "")
                                elif lt == "cipherreference":
                                    uri = urllib.parse.unquote(sub.attrib.get("URI", ""))
                            if alg in FONT_OBFUSCATION_ALGS:
                                if uri:
                                    obfuscated_fonts.add(uri)
                            else:
                                real_drm_uris.append(uri or alg or "desconocido")
                if real_drm_uris:
                    add_issue("ZIP-006", f"Contenido cifrado/DRM detectado ({len(real_drm_uris)} recursos, ej. {real_drm_uris[0]})")
            except Exception as e:
                add_issue("ZIP-006", f"META-INF/encryption.xml ilegible: {e}")

        # Comprobar META-INF/container.xml y localizar OPF
        opf_rel: Optional[str] = None
        if "META-INF/container.xml" not in file_infos:
            add_issue("ZIP-005", "Falta META-INF/container.xml.")
        else:
            try:
                c_bytes = zf.read("META-INF/container.xml")
                c_root, c_err = _xml_parse_strict(c_bytes)
                if c_err:
                    add_issue("ZIP-005", f"XML inválido en container.xml: {c_err[:120]}")
                    c_root = _xml_parse_tolerant(c_bytes)
                if c_root is not None:
                    for elem in c_root.iter():
                        if _local_tag(elem) == "rootfile":
                            opf_rel = elem.attrib.get("full-path", "").replace("\\", "/")
                            if opf_rel:
                                break
                if not opf_rel:
                    add_issue("ZIP-005", "container.xml no declara ningún rootfile full-path.")
                elif opf_rel not in file_infos:
                    if opf_rel.lower() in lower_to_exact:
                        add_issue("ZIP-005", f"Ruta OPF en container.xml difiere en mayúsculas: '{opf_rel}' vs '{lower_to_exact[opf_rel.lower()]}'")
                        opf_rel = lower_to_exact[opf_rel.lower()]
                    else:
                        add_issue("ZIP-005", f"container.xml apunta a OPF inexistente: '{opf_rel}'")
                        opf_rel = None
            except Exception as e:
                add_issue("ZIP-005", f"Error leyendo container.xml: {e}")

        # Rescate de OPF si container.xml falló
        if not opf_rel:
            for fname in file_infos:
                if fname.lower().endswith(".opf"):
                    opf_rel = fname
                    break

        if not opf_rel or opf_rel not in file_infos:
            add_issue("OPF-001", "No se encontró ningún archivo .opf válido dentro del EPUB.")
            return {"file_path": str(path), "file_name": path.name, "size_bytes": size_bytes, "issues": issues, "meta": meta}

        # ---------------------------------------------------------
        # 2. PAQUETE OPF, MANIFIESTO, SPINE Y METADATOS
        # ---------------------------------------------------------
        opf_dir = posixpath.dirname(opf_rel)
        try:
            opf_bytes = zf.read(opf_rel)
        except Exception as e:
            add_issue("ZIP-001", f"Error descomprimiendo OPF '{opf_rel}': {e}")
            return {"file_path": str(path), "file_name": path.name, "size_bytes": size_bytes, "issues": issues, "meta": meta}

        opf_root, opf_err = _xml_parse_strict(opf_bytes)
        if opf_err:
            add_issue("OPF-001", f"OPF mal formado: {opf_err[:140]}")
            opf_root = _xml_parse_tolerant(opf_bytes)

        if opf_root is None:
            return {"file_path": str(path), "file_name": path.name, "size_bytes": size_bytes, "issues": issues, "meta": meta}

        epub_ver = (opf_root.attrib.get("version") or "").strip()
        meta["epub_version"] = epub_ver
        is_epub3 = epub_ver.startswith("3")
        unique_id_ref = (opf_root.attrib.get("unique-identifier") or "").strip()

        # Recorrer secciones OPF
        manifest_items: Dict[str, Dict[str, str]] = {}
        manifest_paths: Set[str] = set()
        duplicate_ids: List[str] = []
        invalid_ids: List[str] = []
        missing_manifest_files: List[str] = []
        case_mismatch_files: List[str] = []
        bad_mimes: List[str] = []

        spine_idrefs: List[str] = []
        spine_toc_attr = ""
        guide_broken: List[str] = []

        titles: List[str] = []
        creators: List[Tuple[str, str, str]] = []  # (text, file-as, role)
        languages: List[str] = []
        identifiers: Dict[str, str] = {}
        all_identifiers: List[str] = []
        descriptions: List[str] = []
        subjects: List[str] = []
        dates: List[str] = []
        publishers: List[str] = []
        rights_list: List[str] = []
        meta_cover_id = ""
        has_dcterms_modified = False
        has_nav_prop = False
        has_cover_prop = False
        cover_image_paths: Set[str] = set()
        nav_zip_path: Optional[str] = None
        ncx_zip_path: Optional[str] = None
        series_name = ""
        series_index = ""
        id_valid_re = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-:]*$")

        for elem in opf_root.iter():
            lt = _local_tag(elem)
            if lt == "title":
                txt = (elem.text or "").strip()
                if txt:
                    titles.append(txt)
            elif lt == "creator":
                txt = (elem.text or "").strip()
                file_as = ""
                role = ""
                for ak, av in elem.attrib.items():
                    ak_l = ak.lower()
                    if ak_l.endswith("file-as"):
                        file_as = av.strip()
                    elif ak_l.endswith("role"):
                        role = av.strip().lower()
                if txt:
                    creators.append((txt, file_as, role))
            elif lt == "language":
                txt = (elem.text or "").strip()
                if txt:
                    languages.append(txt)
            elif lt == "identifier":
                txt = (elem.text or "").strip()
                el_id = elem.attrib.get("id", "").strip()
                if txt:
                    all_identifiers.append(txt)
                if el_id:
                    identifiers[el_id] = txt
            elif lt == "description":
                txt = (elem.text or "").strip()
                if txt:
                    descriptions.append(txt)
            elif lt == "subject":
                txt = (elem.text or "").strip()
                if txt:
                    subjects.append(txt)
            elif lt == "date":
                txt = (elem.text or "").strip()
                if txt:
                    dates.append(txt)
            elif lt == "publisher":
                txt = (elem.text or "").strip()
                if txt:
                    publishers.append(txt)
            elif lt == "rights":
                txt = (elem.text or "").strip()
                if txt:
                    rights_list.append(txt)
            elif lt == "meta":
                m_name = elem.attrib.get("name", "").strip().lower()
                m_content = elem.attrib.get("content", "").strip()
                m_prop = elem.attrib.get("property", "").strip().lower()
                m_txt = (elem.text or "").strip()
                if m_name == "cover" and m_content:
                    meta_cover_id = m_content
                elif m_name == "calibre:series" and m_content:
                    series_name = m_content
                elif m_name == "calibre:series_index" and m_content:
                    series_index = m_content
                elif m_prop == "belongs-to-collection" and m_txt:
                    series_name = m_txt
                elif m_prop == "group-position" and m_txt:
                    series_index = m_txt
                elif m_prop == "dcterms:modified" and m_txt:
                    has_dcterms_modified = True
                elif m_prop == "rendition:layout" and m_txt.lower() == "pre-paginated":
                    meta["is_fixed_layout"] = True
                elif m_name == "fixed-layout" and m_content.lower() == "true":
                    meta["is_fixed_layout"] = True
            elif lt == "item":
                item_id = elem.attrib.get("id", "").strip()
                href = elem.attrib.get("href", "").strip()
                mtype = elem.attrib.get("media-type", "").strip().lower()
                props = elem.attrib.get("properties", "").strip().lower()
                if not item_id or not id_valid_re.match(item_id):
                    invalid_ids.append(item_id or "<vacío>")
                if item_id in manifest_items:
                    duplicate_ids.append(item_id)

                zpath = _norm_zip_href(opf_dir, href) if href else ""
                manifest_items[item_id] = {
                    "id": item_id,
                    "href": href,
                    "zpath": zpath,
                    "media_type": mtype,
                    "properties": props,
                }
                if zpath:
                    manifest_paths.add(zpath)
                    if zpath not in file_infos:
                        if zpath.lower() in lower_to_exact:
                            case_mismatch_files.append(f"{href} != {lower_to_exact[zpath.lower()]}")
                        else:
                            missing_manifest_files.append(href)
                    ext = posixpath.splitext(zpath)[1].lower()
                    if ext in EXPECTED_MIME_BY_EXT and mtype and mtype not in EXPECTED_MIME_BY_EXT[ext]:
                        bad_mimes.append(f"{href} ({mtype})")
                    if "nav" in props.split():
                        has_nav_prop = True
                        nav_zip_path = zpath
                    if "cover-image" in props.split():
                        has_cover_prop = True
                        cover_image_paths.add(zpath)
                    if mtype == "application/x-dtbncx+xml" or ext == ".ncx":
                        ncx_zip_path = zpath
            elif lt == "spine":
                spine_toc_attr = elem.attrib.get("toc", "").strip()
            elif lt == "itemref":
                idref = elem.attrib.get("idref", "").strip()
                if idref:
                    spine_idrefs.append(idref)
            elif lt == "reference":
                ref_href = elem.attrib.get("href", "").strip()
                if ref_href:
                    rz = _norm_zip_href(opf_dir, ref_href)
                    if rz not in file_infos:
                        guide_broken.append(ref_href)

        # Evaluar reglas OPF
        if is_epub3:
            v3_issues = []
            if not has_dcterms_modified:
                v3_issues.append("falta dcterms:modified")
            if not has_nav_prop:
                v3_issues.append("falta documento properties='nav'")
            if v3_issues:
                add_issue("OPF-002", f"EPUB 3 incompleto: {', '.join(v3_issues)}")
        elif epub_ver.startswith("2"):
            if has_nav_prop or has_cover_prop:
                add_issue("OPF-002", "OPF versión 2.0 contiene propiedades exclusivas de EPUB 3 (nav/cover-image).")
        elif not epub_ver:
            add_issue("OPF-002", "Falta atributo version en <package>.")

        if missing_manifest_files or case_mismatch_files:
            parts = []
            if missing_manifest_files:
                parts.append(f"{len(missing_manifest_files)} faltante(s) (ej. {missing_manifest_files[0]})")
            if case_mismatch_files:
                parts.append(f"{len(case_mismatch_files)} desajuste(s) mayúsculas (ej. {case_mismatch_files[0]})")
            add_issue("OPF-003", "; ".join(parts))

        # Archivos huérfanos en ZIP (excluyendo mimetype, META-INF/*, OPF y basura ya reportada)
        orphans = []
        for fname in file_infos:
            low = fname.lower()
            if fname == "mimetype" or fname == opf_rel or low.startswith("meta-inf/"):
                continue
            if any(p in low for p in OS_JUNK_PATTERNS) or low.endswith(".bak"):
                continue
            if fname not in manifest_paths:
                orphans.append(fname)
        if orphans:
            add_issue("OPF-004", f"{len(orphans)} archivo(s) en ZIP sin declarar en manifest (ej. {orphans[0]})")

        # Spine
        if not spine_idrefs:
            add_issue("OPF-005", "El <spine> está vacío.")
        else:
            broken_refs = [r for r in spine_idrefs if r not in manifest_items]
            dup_refs = len(spine_idrefs) != len(set(spine_idrefs))
            non_xhtml = [
                r for r in spine_idrefs
                if r in manifest_items and manifest_items[r]["media_type"] not in ("application/xhtml+xml", "text/html", "image/svg+xml", "")
            ]
            if broken_refs or dup_refs or non_xhtml:
                parts = []
                if broken_refs:
                    parts.append(f"{len(broken_refs)} idref rotos (ej. {broken_refs[0]})")
                if dup_refs:
                    parts.append("idref duplicados")
                if non_xhtml:
                    parts.append(f"{len(non_xhtml)} idref no-XHTML")
                add_issue("OPF-005", "; ".join(parts))

        spine_set = set(spine_idrefs)
        xhtml_not_in_spine = [
            it["href"] for iid, it in manifest_items.items()
            if iid not in spine_set
            and it["media_type"] in ("application/xhtml+xml", "text/html")
            and "nav" not in it["properties"].split()
        ]
        if xhtml_not_in_spine:
            add_issue("OPF-006", f"{len(xhtml_not_in_spine)} documento(s) XHTML fuera del spine (ej. {xhtml_not_in_spine[0]})")

        if bad_mimes:
            add_issue("OPF-007", f"{len(bad_mimes)} media-type(s) incoherentes (ej. {bad_mimes[0]})")

        if not unique_id_ref or unique_id_ref not in identifiers or not identifiers.get(unique_id_ref):
            add_issue("OPF-008", f"unique-identifier='{unique_id_ref}' no enlaza a un <dc:identifier> válido.")

        if duplicate_ids or invalid_ids:
            parts = []
            if duplicate_ids:
                parts.append(f"{len(duplicate_ids)} ID(s) duplicados (ej. {duplicate_ids[0]})")
            if invalid_ids:
                parts.append(f"{len(invalid_ids)} ID(s) inválidos XML (ej. {invalid_ids[0]})")
            add_issue("OPF-009", "; ".join(parts))

        if guide_broken:
            add_issue("OPF-010", f"{len(guide_broken)} referencia(s) rota(s) en <guide> (ej. {guide_broken[0]})")

        if meta["is_fixed_layout"]:
            add_issue("OPF-011", "Maquetación fija (rendition:layout=pre-paginated).")

        # Detectar posible orden alfabético roto en <spine> (ej. cap1, cap10, cap11, cap2)
        if len(spine_idrefs) >= 10:
            spine_bases = [
                posixpath.splitext(posixpath.basename(manifest_items[r]["href"]))[0].lower()
                for r in spine_idrefs
                if r in manifest_items
            ]
            numbered = []
            for bname in spine_bases:
                m_num = re.match(r"^([a-z_\-]+?)(\d+)$", bname)
                if m_num:
                    numbered.append((m_num.group(1), int(m_num.group(2)), m_num.group(2)))
            if len(numbered) >= 10:
                prefixes = [x[0] for x in numbered]
                top_pref = max(set(prefixes), key=prefixes.count)
                seq = [x[1] for x in numbered if x[0] == top_pref]
                seq_raw = [x[2] for x in numbered if x[0] == top_pref]
                if len(seq) >= 10 and seq != sorted(seq) and seq_raw == sorted(seq_raw):
                    add_issue("OPF-012", f"Orden lexicográfico roto en spine para '{top_pref}N' (ej. {top_pref}{seq[0]}, {top_pref}{seq[1]}...).")

        # Coherencia de fuentes ofuscadas
        if obfuscated_fonts:
            missing_obf = [u for u in obfuscated_fonts if u not in file_infos]
            if missing_obf or not unique_id_ref or unique_id_ref not in identifiers:
                add_issue("CSS-006", "Fuentes ofuscadas en encryption.xml pero faltan archivos o unique-identifier válido.")

        # ---------------------------------------------------------
        # 3. METADATOS Y CONVENCIONES EPUBLIBRE
        # ---------------------------------------------------------
        main_title = titles[0] if titles else ""
        meta["title"] = main_title
        meta["series"] = series_name
        meta["series_index"] = series_index

        if not main_title or main_title.lower() in BAD_TITLE_VALUES or re.search(r"\.(?:epub|pdf|doc|docx|rtf|txt)$", main_title, re.I) or main_title.lower().startswith("microsoft word"):
            add_issue("META-001", f"Título ausente o sospechoso: '{main_title or '<vacío>'}'")
        else:
            letters_t = [ch for ch in main_title if ch.isalpha()]
            if len(letters_t) >= 6 and (all(ch.isupper() for ch in letters_t) or all(ch.islower() for ch in letters_t)):
                add_issue("META-015", f"dc:title en todo mayúsculas/minúsculas: '{main_title[:60]}'")

        # Autores principales (filtrar roles no-autor si existen otros)
        primary_creators = [c for c in creators if c[2] in ("", "aut")] or creators
        author_names = [c[0] for c in primary_creators]
        meta["authors"] = author_names
        main_author = author_names[0] if author_names else ""
        main_file_as = primary_creators[0][1] if primary_creators else ""
        meta["file_as"] = main_file_as

        if not main_author or main_author.lower() in BAD_AUTHOR_VALUES:
            add_issue("META-002", f"Autor ausente o genérico: '{main_author or '<vacío>'}'")
        else:
            norm_auth = _strip_accents_alnum(main_author)
            if norm_auth in COLLECTIVE_AUTHOR_VARIANTS and main_author != "VV.AA.":
                add_issue("META-003", f"Autoría colectiva no unificada: '{main_author}' (recomendado 'VV.AA.')")
            elif main_author != "VV.AA.":
                letters_a = [ch for ch in main_author if ch.isalpha()]
                if len(letters_a) >= 6 and (all(ch.isupper() for ch in letters_a) or all(ch.islower() for ch in letters_a)):
                    add_issue("META-015", f"dc:creator en todo mayúsculas/minúsculas: '{main_author[:60]}'")

            if len(primary_creators) > 1 or re.search(r"\s(?:&|;|/)\s", main_author):
                add_issue("META-004", f"Múltiples autores detectados: '{' & '.join(author_names)[:100]}'")

            if not main_file_as:
                add_issue("META-005", f"Falta atributo opf:file-as para '{main_author}'.")
            else:
                # Comprobar que comparten al menos una palabra significativa
                w_auth = set(re.findall(r"[a-z0-9]{2,}", _strip_accents_alnum(main_author.replace(" ", " "))))
                norm_a_tokens = set(re.findall(r"[a-z0-9]{2,}", unicodedata.normalize("NFKD", main_author).encode("ascii", "ignore").decode("ascii").lower()))
                norm_f_tokens = set(re.findall(r"[a-z0-9]{2,}", unicodedata.normalize("NFKD", main_file_as).encode("ascii", "ignore").decode("ascii").lower()))
                if norm_a_tokens and norm_f_tokens and not (norm_a_tokens & norm_f_tokens):
                    add_issue("META-005", f"opf:file-as='{main_file_as}' no coincide con dc:creator='{main_author}'")

        # Idioma OPF
        main_lang = languages[0] if languages else ""
        meta["language"] = main_lang
        lang_base = re.split(r"[-_]", main_lang.lower())[0] if main_lang else ""
        if not main_lang or lang_base not in VALID_ISO_639_BASE:
            add_issue("META-006", f"dc:language ausente o no estándar ISO-639: '{main_lang or '<vacío>'}'")

        # Saga incrustada en título o nombre sin metadato de serie
        if not series_name:
            if SERIES_IN_TITLE_RE.match(main_title) or re.search(r"\[[^\]]+\s+\d+(?:\.\d+)?\]", path.stem):
                add_issue("META-008", "Saga detectada en título/archivo pero sin calibre:series ni belongs-to-collection.")

        # Sinopsis
        if not descriptions:
            add_issue("META-009", "Falta <dc:description> (sinopsis).")
        else:
            desc_joined = "\n".join(descriptions)
            if MOJIBAKE_RE.search(desc_joined):
                add_issue("META-009", "Sinopsis contiene mojibake o caracteres corruptos.")
            elif len(re.sub(r"<[^>]+>", "", desc_joined).strip()) < 20:
                add_issue("META-009", "Sinopsis demasiado corta o vacía tras limpiar HTML.")

        # Géneros / subjects
        if not subjects:
            add_issue("META-010", "Falta <dc:subject> (afecta la clasificación automática en EPUBbiblio).")
        else:
            subj_issues = []
            if any(re.search(r"[,;/|]", s) for s in subjects):
                subj_issues.append("etiquetas concatenadas en un único dc:subject")
            low_subjs = {s.lower().strip() for s in subjects}
            if low_subjs & ENGLISH_SUBJECTS and _norm_lang_code(main_lang) == "es":
                subj_issues.append("géneros en inglés en libro en español")
            if subj_issues:
                add_issue("META-010", "; ".join(subj_issues))
        meta["subjects_count"] = len(subjects)

        # Fecha
        for dt in dates:
            if not _is_valid_iso_date(dt):
                add_issue("META-011", f"Fecha no estándar en dc:date: '{dt}'")
                break

        # ISBN
        for ident in all_identifiers:
            ok_isbn, clean_isbn = _is_valid_isbn(ident)
            if clean_isbn:
                meta["isbn"] = clean_isbn
                if not ok_isbn:
                    add_issue("META-012", f"ISBN con dígito de control inválido: '{ident}'")
                break

        # Spam en metadatos
        meta_blob = " ".join(publishers + rights_list + descriptions)
        for sp in SPAM_PATTERNS:
            m_sp = sp.search(meta_blob)
            if m_sp:
                add_issue("META-013", f"Posible spam/web externa en metadatos: '{m_sp.group(0)}'")
                break

        # Coherencia nombre de archivo ↔ metadatos OPF
        if main_title and main_author and " - " in path.stem:
            fn_clean = re.sub(r"[\[\(].*?[\]\)]", "", path.stem).strip()
            fn_words = set(re.findall(r"[a-z0-9]{3,}", unicodedata.normalize("NFKD", fn_clean).encode("ascii", "ignore").decode("ascii").lower()))
            op_words = set(re.findall(r"[a-z0-9]{3,}", unicodedata.normalize("NFKD", f"{main_author} {main_title}").encode("ascii", "ignore").decode("ascii").lower()))
            if len(fn_words) >= 2 and len(op_words) >= 2 and not (fn_words & op_words):
                add_issue("META-014", f"Nombre '{path.stem[:60]}' no coincide con OPF ('{main_author} - {main_title}'[:60])")

        # ---------------------------------------------------------
        # 4. PORTADA EN OPF
        # ---------------------------------------------------------
        if meta_cover_id:
            if meta_cover_id in manifest_items:
                c_item = manifest_items[meta_cover_id]
                if c_item["media_type"].startswith("image/"):
                    cover_image_paths.add(c_item["zpath"])
                else:
                    add_issue("IMG-001", f"<meta name='cover'> apunta a '{meta_cover_id}' ({c_item['media_type']}) en vez de una imagen.")
            else:
                add_issue("IMG-001", f"<meta name='cover' content='{meta_cover_id}'> apunta a un ID inexistente.")

        valid_cover_paths = [p for p in cover_image_paths if p in file_infos]
        if valid_cover_paths:
            meta["has_cover"] = True
        else:
            # Comprobar si hay imagen con 'cover'/'portada' en nombre pero sin declarar
            undeclared_cov = [
                it["zpath"] for it in manifest_items.values()
                if it["media_type"].startswith("image/") and any(k in it["zpath"].lower() for k in ("cover", "portada", "cubierta"))
            ]
            if undeclared_cov:
                add_issue("IMG-001", f"Existe imagen '{undeclared_cov[0]}' pero no está declarada en OPF (cover / cover-image).")
            else:
                add_issue("IMG-001", "No se encontró ninguna portada declarada en el OPF.")

        # ---------------------------------------------------------
        # 5. TABLA DE CONTENIDOS (NCX Y NAV)
        # ---------------------------------------------------------
        ncx_entries: List[Tuple[str, str]] = []  # (label, zpath#frag)
        nav_entries: List[Tuple[str, str]] = []
        toc_broken_files: List[str] = []
        toc_anchors_to_check: Dict[str, Set[str]] = {}  # zpath -> {frag_ids}

        if not ncx_zip_path and not nav_zip_path:
            add_issue("TOC-001", "El libro no contiene toc.ncx ni documento de navegación nav.")
        elif spine_toc_attr and spine_toc_attr not in manifest_items:
            add_issue("TOC-001", f"<spine toc='{spine_toc_attr}'> apunta a un ID inexistente.")

        if ncx_zip_path and ncx_zip_path in file_infos:
            try:
                ncx_bytes = zf.read(ncx_zip_path)
                ncx_root, ncx_err = _xml_parse_strict(ncx_bytes)
                if ncx_err:
                    add_issue("TOC-001", f"toc.ncx mal formado: {ncx_err[:120]}")
                    ncx_root = _xml_parse_tolerant(ncx_bytes)
                if ncx_root is not None:
                    ncx_dir = posixpath.dirname(ncx_zip_path)
                    ncx_uid = ""
                    play_orders: List[int] = []
                    bad_play_order = False
                    for el in ncx_root.iter():
                        lt = _local_tag(el)
                        if lt == "meta" and el.attrib.get("name", "").lower() == "dtb:uid":
                            ncx_uid = el.attrib.get("content", "").strip()
                        elif lt == "navpoint":
                            po = el.attrib.get("playOrder", "").strip()
                            if po.isdigit():
                                play_orders.append(int(po))
                            elif po:
                                bad_play_order = True
                            label_txt = ""
                            src_val = ""
                            for sub in el:
                                slt = _local_tag(sub)
                                if slt == "navlabel":
                                    for t in sub:
                                        if _local_tag(t) == "text":
                                            label_txt = (t.text or "").strip()
                                elif slt == "content":
                                    src_val = sub.attrib.get("src", "").strip()
                            if src_val:
                                base_part, _, frag = src_val.partition("#")
                                tz = _norm_zip_href(ncx_dir, base_part)
                                ncx_entries.append((label_txt, tz))
                                if tz not in file_infos:
                                    toc_broken_files.append(src_val)
                                elif frag:
                                    toc_anchors_to_check.setdefault(tz, set()).add(urllib.parse.unquote(frag))

                    opf_uid_val = identifiers.get(unique_id_ref, "")
                    if ncx_uid and opf_uid_val and ncx_uid != opf_uid_val:
                        add_issue("TOC-002", f"dtb:uid='{ncx_uid}' != OPF unique-identifier='{opf_uid_val}'")
                    if bad_play_order or (play_orders and (len(play_orders) != len(set(play_orders)) or play_orders != sorted(play_orders))):
                        add_issue("TOC-005", "Valores playOrder duplicados, desordenados o inválidos en toc.ncx.")
            except Exception as e:
                add_issue("TOC-001", f"Error leyendo toc.ncx: {e}")

        if nav_zip_path and nav_zip_path in file_infos:
            try:
                nav_bytes = zf.read(nav_zip_path)
                nav_root = _xml_parse_tolerant(nav_bytes)
                if nav_root is not None:
                    nav_dir = posixpath.dirname(nav_zip_path)
                    for el in nav_root.iter():
                        if _local_tag(el) == "a":
                            href = el.attrib.get("href", "").strip()
                            if href and not href.startswith(("http://", "https://", "mailto:")):
                                base_part, _, frag = href.partition("#")
                                tz = _norm_zip_href(nav_dir, base_part) if base_part else nav_zip_path
                                lbl = "".join(el.itertext()).strip()
                                nav_entries.append((lbl, tz))
                                if tz not in file_infos:
                                    toc_broken_files.append(href)
                                elif frag:
                                    toc_anchors_to_check.setdefault(tz, set()).add(urllib.parse.unquote(frag))
            except Exception as e:
                add_issue("TOC-001", f"Error leyendo nav.xhtml: {e}")

        if toc_broken_files:
            add_issue("TOC-003", f"{len(toc_broken_files)} entrada(s) del TOC apuntan a archivos inexistentes (ej. {toc_broken_files[0]})")

        primary_toc = nav_entries if (is_epub3 and nav_entries) else (ncx_entries or nav_entries)
        if primary_toc:
            if len(primary_toc) <= 1 and len(spine_idrefs) >= 4:
                add_issue("TOC-004", f"Índice con solo {len(primary_toc)} entrada para {len(spine_idrefs)} documentos en spine.")
            else:
                generic_re = re.compile(r"^(?:section\d+|index_split_\d+|chapter_?\d+\.x?html|sin t[ií]tulo|untitled)$", re.I)
                gen_hits = [lbl for lbl, _ in primary_toc if not lbl or generic_re.match(lbl.strip())]
                if len(gen_hits) >= max(2, len(primary_toc) // 2):
                    add_issue("TOC-004", f"{len(gen_hits)}/{len(primary_toc)} entradas del TOC tienen títulos vacíos o genéricos.")

        if ncx_entries and nav_entries:
            diff_ratio = abs(len(ncx_entries) - len(nav_entries)) / max(len(ncx_entries), len(nav_entries))
            if diff_ratio > 0.25 and abs(len(ncx_entries) - len(nav_entries)) >= 3:
                add_issue("TOC-006", f"NCX ({len(ncx_entries)} entradas) y NAV ({len(nav_entries)} entradas) desincronizados.")

        # ---------------------------------------------------------
        # 6. TAMAÑO DE CAPÍTULOS (INCLUSO EN PERFIL FAST)
        # ---------------------------------------------------------
        spine_zpaths: List[str] = []
        for idref in spine_idrefs:
            it = manifest_items.get(idref)
            if it and it["zpath"] in file_infos:
                spine_zpaths.append(it["zpath"])

        meta["xhtml_count"] = len(spine_zpaths)
        oversized_chapters: List[str] = []
        max_chap_size = 0
        for zp in spine_zpaths:
            fsize = file_infos[zp].file_size
            if fsize > max_chap_size:
                max_chap_size = fsize
            if fsize > max_chapter_bytes:
                oversized_chapters.append(f"{posixpath.basename(zp)} ({fsize // 1024} KB)")
        meta["max_chapter_kb"] = round(max_chap_size / 1024.0, 1)
        if oversized_chapters:
            add_issue("TXT-004", f"{len(oversized_chapters)} capítulo(s) >{max_chapter_bytes // 1024} KB (ej. {oversized_chapters[0]})")

        # Contar imágenes
        all_image_zpaths = [
            fname for fname in file_infos
            if posixpath.splitext(fname)[1].lower() in IMAGE_EXTS
            and not any(p in fname.lower() for p in OS_JUNK_PATTERNS)
        ]
        meta["image_count"] = len(all_image_zpaths)

        # Si el perfil es FAST, terminamos aquí (ultrarrápido!)
        if profile == "fast":
            return {"file_path": str(path), "file_name": path.name, "size_bytes": size_bytes, "issues": issues, "meta": meta}

        # ---------------------------------------------------------
        # 7. INSPECCIÓN PROFUNDA (DEEP): XHTML, TEXTO, ENLACES, IMÁGENES, CSS
        # ---------------------------------------------------------
        malformed_xhtml: List[str] = []
        html4_entity_files: List[str] = []
        mojibake_files: List[str] = []
        empty_pages: List[str] = []
        broken_img_refs: List[str] = []
        remote_refs: List[str] = []
        active_content_hits: List[str] = []
        missing_css_refs: List[str] = []
        spam_text_hits: List[str] = []
        internal_links_to_check: List[Tuple[str, str, str]] = []  # (src_file, target_zpath, frag)
        ids_by_file: Dict[str, Set[str]] = {}
        cover_refs_in_first_two: List[Set[str]] = []
        svg_cover_issues: List[str] = []

        text_samples: List[str] = []
        narrative_chunks: List[str] = []
        total_words = 0
        hyphen_breaks = 0
        total_paragraphs = 0
        short_unpunctuated_p = 0
        wall_paragraphs = 0
        short_dash_dialogues = 0
        em_dash_dialogues = 0
        seen_chapter_hashes: Dict[str, str] = {}
        duplicate_chapters: List[str] = []
        sample_preview_found = False

        # Auditar los primeros/distribuidos capítulos hasta max_xhtml_sample
        xhtml_to_scan = spine_zpaths
        if len(xhtml_to_scan) > max_xhtml_sample:
            step = len(xhtml_to_scan) / max_xhtml_sample
            xhtml_to_scan = [xhtml_to_scan[int(i * step)] for i in range(max_xhtml_sample)]
            # Asegurar primeros 3 (portada, sinopsis, inicio) siempre incluidos
            for head_p in spine_zpaths[:3]:
                if head_p not in xhtml_to_scan:
                    xhtml_to_scan.insert(0, head_p)

        # También incluir archivos referenciados en TOC con anclas
        for tz in toc_anchors_to_check:
            if tz in file_infos and tz not in xhtml_to_scan and len(xhtml_to_scan) < max_xhtml_sample + 15:
                xhtml_to_scan.append(tz)

        for idx_x, zp in enumerate(xhtml_to_scan):
            try:
                raw_bytes = zf.read(zp)
            except Exception:
                add_issue("ZIP-001", f"No se pudo descomprimir '{zp}' (CRC corrupto).")
                continue

            # Decodificación y mojibake/control chars
            try:
                text_str = raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                mojibake_files.append(f"{posixpath.basename(zp)} (no UTF-8)")
                text_str = raw_bytes.decode("latin-1", errors="replace")

            if MOJIBAKE_RE.search(text_str) or ILLEGAL_XML_CTRL_RE.search(text_str) or "\ufeff" in text_str[1:]:
                mojibake_files.append(posixpath.basename(zp))

            # Entidades HTML4 en EPUB 3 sin DOCTYPE con DTD
            if is_epub3 and "<!ENTITY" not in text_str and "DTD XHTML" not in text_str:
                if HTML4_NAMED_ENTITIES_RE.search(text_str):
                    html4_entity_files.append(posixpath.basename(zp))

            # Validación XML estricta (si no falla solo por entidades HTML4 conocidas en EPUB 2)
            xroot, xerr = _xml_parse_strict(raw_bytes)
            if xerr:
                if not (not is_epub3 and "undefined entity" in xerr.lower()):
                    malformed_xhtml.append(f"{posixpath.basename(zp)}: {xerr[:60]}")
                xroot = _xml_parse_tolerant(raw_bytes)

            if xroot is None:
                continue

            # Extraer IDs definidos en este archivo
            file_ids: Set[str] = set()
            page_dir = posixpath.dirname(zp)
            page_imgs: List[str] = []
            has_svg_or_table = False
            body_text_parts: List[str] = []
            inline_style_count = 0
            calibre_class_count = 0

            in_body = False
            for el in xroot.iter():
                lt = _local_tag(el)
                el_id = el.attrib.get("id") or el.attrib.get("name")
                if el_id:
                    file_ids.add(el_id)

                if el.attrib.get("style"):
                    inline_style_count += 1
                cls_val = el.attrib.get("class", "")
                if "calibre" in cls_val or "MsoNormal" in cls_val:
                    calibre_class_count += 1

                if lt == "body":
                    in_body = True
                    body_text_parts.append("".join(el.itertext()))
                elif lt == "link":
                    rel = el.attrib.get("rel", "").lower()
                    href = el.attrib.get("href", "").strip()
                    if "stylesheet" in rel and href:
                        if href.startswith(("http://", "https://")):
                            remote_refs.append(href)
                        else:
                            cz = _norm_zip_href(page_dir, href)
                            if cz not in file_infos:
                                missing_css_refs.append(f"{posixpath.basename(zp)} -> {href}")
                elif lt in ("script", "iframe", "object", "embed"):
                    active_content_hits.append(f"<{lt}> en {posixpath.basename(zp)}")
                elif lt == "img":
                    src = el.attrib.get("src", "").strip()
                    if src:
                        if src.startswith(("http://", "https://")):
                            remote_refs.append(src)
                        elif not src.startswith("data:"):
                            iz = _norm_zip_href(page_dir, src)
                            page_imgs.append(iz)
                            if iz not in file_infos:
                                broken_img_refs.append(f"{posixpath.basename(zp)} -> {src}")
                elif lt == "image":
                    src = ""
                    for ak, av in el.attrib.items():
                        if ak.lower().endswith("href"):
                            src = av.strip()
                            break
                    if src and not src.startswith("data:"):
                        if src.startswith(("http://", "https://")):
                            remote_refs.append(src)
                        else:
                            iz = _norm_zip_href(page_dir, src)
                            page_imgs.append(iz)
                            if iz not in file_infos:
                                broken_img_refs.append(f"{posixpath.basename(zp)} -> {src}")
                elif lt == "svg":
                    has_svg_or_table = True
                    # Comprobar SVG de portada (viewBox vs dimensiones reales)
                    if idx_x < 2:
                        vb = el.attrib.get("viewBox") or el.attrib.get("viewbox")
                        if vb and _PIL_AVAILABLE:
                            vb_nums = re.findall(r"\d+(?:\.\d+)?", vb)
                            if len(vb_nums) == 4:
                                vb_w, vb_h = float(vb_nums[2]), float(vb_nums[3])
                                for sub_i in el.iter():
                                    if _local_tag(sub_i) == "image":
                                        sub_src = ""
                                        for ak, av in sub_i.attrib.items():
                                            if ak.lower().endswith("href"):
                                                sub_src = av.strip()
                                                break
                                        if sub_src:
                                            iz = _norm_zip_href(page_dir, sub_src)
                                            if iz in file_infos:
                                                try:
                                                    with Image.open(io.BytesIO(zf.read(iz))) as cim:
                                                        cw, ch = cim.size
                                                    if vb_w > 0 and vb_h > 0 and (abs(vb_w - cw) / max(cw, 1) > 0.15 or abs(vb_h - ch) / max(ch, 1) > 0.15):
                                                        svg_cover_issues.append(f"viewBox {int(vb_w)}x{int(vb_h)} != imagen {cw}x{ch}")
                                                except Exception:
                                                    pass
                elif lt == "table":
                    has_svg_or_table = True
                elif lt == "a":
                    href = el.attrib.get("href", "").strip()
                    if href and not href.startswith(("http://", "https://", "mailto:", "tel:", "javascript:")):
                        base_part, _, frag = href.partition("#")
                        tz = _norm_zip_href(page_dir, base_part) if base_part else zp
                        if len(internal_links_to_check) < 400:
                            internal_links_to_check.append((posixpath.basename(zp), tz, urllib.parse.unquote(frag)))
                elif lt == "p" and in_body:
                    ptxt = "".join(el.itertext()).strip()
                    if ptxt:
                        total_paragraphs += 1
                        if len(ptxt) >= 6000:
                            wall_paragraphs += 1
                        if re.match(r"^(?:-\s|--)[A-ZÁÉÍÓÚÑ¿¡]", ptxt):
                            short_dash_dialogues += 1
                        elif ptxt.startswith(("—", "―")):
                            em_dash_dialogues += 1
                        if ptxt.endswith("-") and len(ptxt) > 15:
                            hyphen_breaks += 1
                        if 25 <= len(ptxt) <= 75 and ptxt[-1].islower():
                            short_unpunctuated_p += 1

            ids_by_file[zp] = file_ids

            if idx_x < 2:
                cover_refs_in_first_two.append(set(page_imgs))

            body_text = " ".join(body_text_parts)
            clean_txt = re.sub(r"[\s\xa0\u200b\u3000]+", " ", body_text).strip()
            words_here = len(clean_txt.split()) if clean_txt else 0
            total_words += words_here

            if len(text_samples) < 12 and words_here >= 30:
                text_samples.append(clean_txt[:1500])

            # Recoger texto narrativo principal (ignorando preliminares ePubLibre) para huella de contenido LIB-009
            low_b = posixpath.basename(zp).lower()
            is_prelim = any(k in low_b for k in ("cover", "portada", "cubierta", "sinopsis", "info", "credito", "titulo", "autor", "toc", "nav", "indice"))
            if not is_prelim and words_here >= 120 and len(narrative_chunks) < 3:
                narrative_chunks.append(clean_txt[:2200])

            # Detectar capítulos duplicados idénticos dentro del mismo EPUB (TXT-011)
            if len(clean_txt) >= 500:
                norm_chap = re.sub(r"[^a-z0-9]", "", _strip_accents_alnum(clean_txt))
                if len(norm_chap) >= 400:
                    ch_hash = hashlib.sha1(norm_chap.encode("ascii")).hexdigest()
                    if ch_hash in seen_chapter_hashes:
                        duplicate_chapters.append(f"{posixpath.basename(zp)} == {seen_chapter_hashes[ch_hash]}")
                    else:
                        seen_chapter_hashes[ch_hash] = posixpath.basename(zp)

            # Detectar spam/muestra en texto
            if idx_x < 5 or idx_x >= len(xhtml_to_scan) - 2:
                for sp in SPAM_PATTERNS:
                    m_sp = sp.search(clean_txt)
                    if m_sp:
                        spam_text_hits.append(f"{posixpath.basename(zp)}: '{m_sp.group(0)}'")
                        break
                for smp in SAMPLE_PREVIEW_PATTERNS:
                    if smp.search(clean_txt):
                        sample_preview_found = True
                        break

            # Página vacía (protegiendo portada y nav)
            is_cover_page = any(k in posixpath.basename(zp).lower() for k in ("cover", "portada", "cubierta")) or bool(set(page_imgs) & cover_image_paths)
            is_nav_page = (zp == nav_zip_path) or ("toc" in posixpath.basename(zp).lower())
            if not is_cover_page and not is_nav_page:
                if words_here == 0 and not page_imgs and not has_svg_or_table:
                    empty_pages.append(posixpath.basename(zp))

            if inline_style_count >= 120 or calibre_class_count >= 250:
                add_issue("CSS-003", f"Bloat de estilos en {posixpath.basename(zp)} (inline={inline_style_count}, calibre/Word={calibre_class_count})")

        # Escalar estimación de palabras si hubo muestreo
        if xhtml_to_scan and len(spine_zpaths) > len(xhtml_to_scan):
            total_words = int(total_words * (len(spine_zpaths) / len(xhtml_to_scan)))
        meta["word_count_est"] = total_words

        # Portada duplicada en las dos primeras páginas del spine
        if len(cover_refs_in_first_two) == 2 and cover_image_paths:
            shared_cov = cover_refs_in_first_two[0] & cover_refs_in_first_two[1] & cover_image_paths
            if shared_cov:
                add_issue("IMG-002", f"La portada '{posixpath.basename(next(iter(shared_cov)))}' se repite en las 2 primeras páginas.")

        if svg_cover_issues:
            add_issue("IMG-004", svg_cover_issues[0])

        # Validar anclas TOC y enlaces internos
        broken_toc_anchors = []
        for tz, frags in toc_anchors_to_check.items():
            if tz in ids_by_file:
                missing_f = frags - ids_by_file[tz]
                for mf in missing_f:
                    broken_toc_anchors.append(f"{posixpath.basename(tz)}#{mf}")
        if broken_toc_anchors:
            add_issue("TOC-003", f"{len(broken_toc_anchors)} ancla(s) del TOC inexistentes (ej. {broken_toc_anchors[0]})")

        broken_internal_links = []
        for src_f, tz, frag in internal_links_to_check:
            if tz not in file_infos:
                broken_internal_links.append(f"{src_f} -> {tz}")
            elif frag and tz in ids_by_file and frag not in ids_by_file[tz]:
                broken_internal_links.append(f"{src_f} -> {posixpath.basename(tz)}#{frag}")
        if broken_internal_links:
            add_issue("TXT-008", f"{len(broken_internal_links)} enlace(s)/nota(s) internos rotos (ej. {broken_internal_links[0]})")

        # Evaluar hallazgos de texto
        if malformed_xhtml:
            add_issue("TXT-001", f"{len(malformed_xhtml)} XHTML mal formado(s) (ej. {malformed_xhtml[0]})")
        if html4_entity_files:
            add_issue("TXT-002", f"{len(html4_entity_files)} XHTML con entidades HTML4 sin DTD en EPUB 3 (ej. {html4_entity_files[0]})")
        if mojibake_files:
            add_issue("TXT-003", f"Mojibake/codificación corrupta en {len(mojibake_files)} archivo(s) (ej. {mojibake_files[0]})")
        if empty_pages:
            add_issue("TXT-005", f"{len(empty_pages)} página(s) vacía(s) en el spine (ej. {empty_pages[0]})")
        if broken_img_refs:
            add_issue("IMG-009", f"{len(broken_img_refs)} referencia(s) de imagen rota(s) (ej. {broken_img_refs[0]})")
        if remote_refs:
            add_issue("IMG-009", f"Recurso remoto http(s):// detectado: {remote_refs[0][:80]}")
            add_issue("TXT-009", f"Recurso remoto prohibido: {remote_refs[0][:80]}")
        if active_content_hits:
            add_issue("TXT-009", f"{len(active_content_hits)} elemento(s) activo(s) prohibido(s) (ej. {active_content_hits[0]})")
        if missing_css_refs:
            add_issue("CSS-001", f"{len(missing_css_refs)} enlace(s) CSS roto(s) (ej. {missing_css_refs[0]})")
        if spam_text_hits:
            add_issue("TXT-010", f"Spam/web ajena en texto ({spam_text_hits[0]})")

        # Idioma real del texto vs dc:language + artefactos OCR/PDF + libro truncado / solo imágenes
        joined_sample = " ".join(text_samples)
        if duplicate_chapters:
            add_issue("TXT-011", f"{len(duplicate_chapters)} capítulo(s) duplicado(s) en el spine (ej. {duplicate_chapters[0]})")

        if sample_preview_found:
            add_issue("TXT-007", "Detectado aviso de vista previa / muestra promocional en lugar de libro completo.")
        elif total_words < 250 and meta["image_count"] >= 15:
            add_issue("TXT-012", f"EPUB basado en imágenes ({meta['image_count']} imágenes, ~{total_words} palabras): cómic o PDF escaneado.")
        elif total_words < min_book_words and meta["image_count"] < 15:
            add_issue("TXT-007", f"Texto anomalamente corto (~{total_words} palabras, {meta['image_count']} imágenes).")

        # Huella de contenido real para detección de duplicados con distinto nombre/OPF (LIB-009)
        # Usa el primer bloque narrativo sustantivo para ser estable ante cambios de sinopsis/créditos/portada
        fp_source = narrative_chunks[0] if narrative_chunks else joined_sample
        if total_words >= 400 and len(fp_source) >= 900:
            fp_norm = _strip_accents_alnum(fp_source)[:1800]
            if len(fp_norm) >= 700:
                meta["content_fingerprint"] = hashlib.sha1(fp_norm.encode("ascii")).hexdigest()

        # Párrafos muro de texto o diálogos con guion corto (TXT-013)
        typo_signals = []
        if wall_paragraphs >= 1:
            typo_signals.append(f"{wall_paragraphs} párrafo(s) >6.000 caracteres sin saltos")
        if short_dash_dialogues >= 15 and short_dash_dialogues > em_dash_dialogues * 2:
            typo_signals.append(f"{short_dash_dialogues} diálogos iniciados con '-' en vez de raya '—'")
        if typo_signals:
            add_issue("TXT-013", "; ".join(typo_signals))

        detected_lang = _detect_text_language(joined_sample)
        if detected_lang:
            meta["detected_language"] = detected_lang
            declared_norm = _norm_lang_code(main_lang)
            if declared_norm and declared_norm in LANG_STOPWORDS and declared_norm != detected_lang:
                add_issue("META-007", f"dc:language='{main_lang}' pero el texto parece estar en '{detected_lang}'.")

        # Heurística de artefactos PDF/OCR
        ocr_signals = []
        if total_paragraphs >= 30:
            if (hyphen_breaks / total_paragraphs) > 0.08:
                ocr_signals.append(f"{hyphen_breaks} párrafos cortados con guion final")
            if (short_unpunctuated_p / total_paragraphs) > 0.45:
                ocr_signals.append("alto ratio de saltos de línea rígidos a mitad de frase")
        if detected_lang == "es" and len(joined_sample) >= 1200:
            accent_cnt = len(re.findall(r"[áéíóúñÁÉÍÓÚÑ]", joined_sample))
            if accent_cnt / len(joined_sample) < 0.002:
                ocr_signals.append("texto en español prácticamente sin tildes ni ñ")
        if ocr_signals:
            add_issue("TXT-006", "; ".join(ocr_signals))

        # ---------------------------------------------------------
        # 8. INSPECCIÓN DE IMÁGENES (PILLOW + MAGIC BYTES)
        # ---------------------------------------------------------
        cmyk_imgs: List[str] = []
        corrupt_imgs: List[str] = []
        wrong_ext_imgs: List[str] = []
        oversized_or_solid_imgs: List[str] = []

        imgs_to_check = all_image_zpaths[:max_img_sample]
        # Asegurar que las portadas siempre se revisan
        for cp in valid_cover_paths:
            if cp not in imgs_to_check:
                imgs_to_check.insert(0, cp)

        for iz in imgs_to_check:
            ext = posixpath.splitext(iz)[1].lower()
            is_cov = iz in cover_image_paths
            try:
                img_bytes = zf.read(iz)
            except Exception:
                corrupt_imgs.append(posixpath.basename(iz))
                continue

            magic = _detect_image_magic(img_bytes[:256])
            if magic and ext in RASTER_EXTS:
                expected_magic = "jpeg" if ext in (".jpg", ".jpeg") else ext.lstrip(".")
                if expected_magic == "tif":
                    expected_magic = "tiff"
                if magic != expected_magic:
                    wrong_ext_imgs.append(f"{posixpath.basename(iz)} (real: {magic})")

            if ext == ".svg" or not _PIL_AVAILABLE:
                continue

            try:
                with Image.open(io.BytesIO(img_bytes)) as im:
                    im.load()
                    w, h = im.size
                    if im.mode == "CMYK":
                        cmyk_imgs.append(posixpath.basename(iz))
                    if is_cov:
                        if w < min_cover_w or _is_solid_image(im):
                            add_issue("IMG-003", f"Portada '{posixpath.basename(iz)}' deficiente ({w}x{h} px o sólida).")
                        elif h > 0:
                            ratio = w / float(h)
                            if ratio > 0.95 or ratio < 0.45:
                                add_issue("IMG-010", f"Portada '{posixpath.basename(iz)}' con aspecto anómalo ({w}x{h}, ratio {ratio:.2f}).")
                    else:
                        if w > max_img_w or len(img_bytes) > max_img_bytes:
                            oversized_or_solid_imgs.append(f"{posixpath.basename(iz)} ({w}x{h}, {len(img_bytes)//1024} KB)")
                        elif _is_solid_image(im) and w >= 50 and h >= 50:
                            oversized_or_solid_imgs.append(f"{posixpath.basename(iz)} (imagen sólida blanca/negra)")
            except (UnidentifiedImageError, OSError, Exception):
                corrupt_imgs.append(posixpath.basename(iz))

        if cmyk_imgs:
            add_issue("IMG-005", f"{len(cmyk_imgs)} imagen(es) en CMYK (ej. {cmyk_imgs[0]})")
        if corrupt_imgs:
            add_issue("IMG-006", f"{len(corrupt_imgs)} imagen(es) corrupta(s) o ilegibles (ej. {corrupt_imgs[0]})")
        if wrong_ext_imgs:
            add_issue("IMG-007", f"{len(wrong_ext_imgs)} imagen(es) con extensión falsa (ej. {wrong_ext_imgs[0]})")
        if oversized_or_solid_imgs:
            add_issue("IMG-008", f"{len(oversized_or_solid_imgs)} imagen(es) pesadas/sólidas (ej. {oversized_or_solid_imgs[0]})")

        # ---------------------------------------------------------
        # 9. INSPECCIÓN DE CSS Y FUENTES
        # ---------------------------------------------------------
        css_files = [f for f in file_infos if f.lower().endswith(".css")]
        font_files = {f for f in file_infos if posixpath.splitext(f)[1].lower() in FONT_EXTS}
        referenced_fonts: Set[str] = set()
        missing_fonts: List[str] = []
        css_problems: List[str] = []

        for cf in css_files:
            try:
                css_txt = zf.read(cf).decode("utf-8", errors="replace")
            except Exception:
                continue
            css_dir = posixpath.dirname(cf)

            if re.search(r"@import\s+url\(['\"]?https?://", css_txt, re.I):
                add_issue("TXT-009", f"@import remoto en {posixpath.basename(cf)}")

            # Detectar propiedades destructivas para e-readers / modo oscuro
            if re.search(r"(?:^|[{;\s])(?:color|background-color)\s*:\s*(?:#000(?:000)?|#fff(?:fff)?|black|white|rgb\(\s*(?:0\s*,\s*0\s*,\s*0|255\s*,\s*255\s*,\s*255)\s*\))", css_txt, re.I):
                css_problems.append(f"colores fijos blanco/negro en {posixpath.basename(cf)}")
            if re.search(r"position\s*:\s*(?:fixed|absolute)", css_txt, re.I):
                css_problems.append(f"position:fixed/absolute en {posixpath.basename(cf)}")

            # Analizar @font-face url(...)
            for m_url in re.finditer(r"url\(\s*['\"]?([^)'\"]+)['\"]?\s*\)", css_txt, re.I):
                u = m_url.group(1).strip()
                if u.startswith(("data:", "http://", "https://")):
                    continue
                if posixpath.splitext(u.split("?")[0])[1].lower() in FONT_EXTS:
                    fz = _norm_zip_href(css_dir, u)
                    referenced_fonts.add(fz)
                    if fz not in file_infos:
                        missing_fonts.append(f"{posixpath.basename(cf)} -> {u}")

        if css_problems:
            add_issue("CSS-002", "; ".join(css_problems[:2]))
        if missing_fonts:
            add_issue("CSS-004", f"{len(missing_fonts)} fuente(s) de @font-face faltante(s) (ej. {missing_fonts[0]})")
        unused_fonts = [f for f in font_files if f not in referenced_fonts]
        if unused_fonts:
            add_issue("CSS-005", f"{len(unused_fonts)} fuente(s) embebida(s) sin usar en CSS (ej. {posixpath.basename(unused_fonts[0])})")

    return {
        "file_path": str(path),
        "file_name": path.name,
        "size_bytes": size_bytes,
        "issues": issues,
        "meta": meta,
    }
