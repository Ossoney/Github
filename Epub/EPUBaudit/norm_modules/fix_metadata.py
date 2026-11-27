"""
Normalizador Nivel 2 (Metadatos OPF y Convenciones ePubLibre).
Cubre: META-001, META-002 (reconstrucción desde nombre de archivo e intercambio invertido),
       META-003 (VV.AA.), META-005 (opf:file-as con apellidos hispanos/partículas/coautores),
       META-006/007 (dc:language ISO + detección real), META-008 (sagas calibre:series),
       META-009/013 (sinopsis limpia/sin spam), META-010 (dc:subject separados y español),
       META-011 (fechas 0101-01-01).
"""

import posixpath
import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import lxml.etree as LET

from audit_modules.epub_checks import (
    BAD_AUTHOR_VALUES,
    BAD_TITLE_VALUES,
    COLLECTIVE_AUTHOR_VARIANTS,
    EPL_ID_RE,
    EPL_REV_RE,
    SERIES_IN_TITLE_RE,
    SPAM_PATTERNS,
    VALID_ISO_639_BASE,
    _detect_text_language,
    _is_valid_iso_date,
    _local_tag,
    _norm_lang_code,
    _strip_accents_alnum,
)
from .fix_container_opf import DC_NS, OPF_NS, EpubPackage, _xml_parse_recover

SURNAME_PARTICLES = {
    "de", "del", "la", "las", "los", "el", "da", "das", "do", "dos",
    "di", "du", "des", "le", "van", "von", "der", "den", "ter", "ten",
    "san", "santa", "santo", "st", "st.", "mac", "mc", "o'", "al",
}

LANGUAGE_NAME_TO_ISO = {
    "español": "es", "espanol": "es", "castellano": "es", "spanish": "es", "spa": "es", "es-es": "es",
    "inglés": "en", "ingles": "en", "english": "en", "eng": "en", "en-us": "en", "en-gb": "en",
    "catalán": "ca", "catalan": "ca", "català": "ca", "cat": "ca",
    "gallego": "gl", "galego": "gl", "glg": "gl",
    "francés": "fr", "frances": "fr", "french": "fr", "fra": "fr", "fre": "fr",
    "portugués": "pt", "portugues": "pt", "portuguese": "pt", "por": "pt",
    "italiano": "it", "italian": "it", "ita": "it",
    "alemán": "de", "aleman": "de", "german": "de", "deu": "de", "ger": "de",
}

SUBJECT_EN_TO_ES = {
    "fiction": "Ficción",
    "nonfiction": "No ficción",
    "non-fiction": "No ficción",
    "science fiction": "Ciencia ficción",
    "sci-fi": "Ciencia ficción",
    "fantasy": "Fantasía",
    "mystery": "Misterio",
    "thriller": "Thriller",
    "suspense": "Suspense",
    "romance": "Romántica",
    "horror": "Terror",
    "history": "Historia",
    "historical fiction": "Histórico",
    "biography": "Biografía",
    "self-help": "Autoayuda",
    "young adult": "Juvenil",
    "juvenile fiction": "Infantil y juvenil",
    "detective": "Policial",
    "essays": "Ensayo",
    "poetry": "Poesía",
    "drama": "Drama",
    "humor": "Humor",
    "adventure": "Aventuras",
    "short stories": "Relatos",
    "philosophy": "Filosofía",
    "psychology": "Psicología",
    "general": "",
}

JUNK_SUBJECTS = {"epublibre", "epl", "calibre", "r1.0", "r1.1", "r1.2", "r1.3", "r1.4", "epub"}

# Mojibake básico compartido (reutilizado en L2 para metadatos)
MOJIBAKE_MAP = [
    ("Ã¡", "á"), ("Ã©", "é"), ("Ã\xad", "í"), ("Ã­", "í"), ("Ã³", "ó"), ("Ãº", "ú"),
    ("Ã\xa0", "à"), ("Ã¨", "è"), ("Ã¬", "ì"), ("Ã²", "ò"), ("Ã¹", "ù"),
    ("Ã¤", "ä"), ("Ã«", "ë"), ("Ã¯", "ï"), ("Ã¶", "ö"), ("Ã¼", "ü"),
    ("Ã¢", "â"), ("Ãª", "ê"), ("Ã®", "î"), ("Ã´", "ô"), ("Ã»", "û"),
    ("Ã\x81", "Á"), ("Ã\x89", "É"), ("Ã\x8d", "Í"), ("Ã\x93", "Ó"), ("Ã\x9a", "Ú"),
    ("Ã±", "ñ"), ("Ã\x91", "Ñ"), ("Ã§", "ç"), ("Ã\x87", "Ç"),
    ("Â¿", "¿"), ("Â¡", "¡"), ("Â«", "«"), ("Â»", "»"),
    ("â€“", "–"), ("â€”", "—"), ("â€˜", "‘"), ("â€™", "’"),
    ("â€œ", "“"), ("â€\x9d", "”"), ("â€¦", "…"),
    ("Â ", " "), ("Â·", "·"), ("Â°", "°"),
]


def repair_mojibake_str(text: str) -> str:
    if not text:
        return text
    out = text
    if "Ã" in out or "Â" in out or "â€" in out:
        for bad, good in MOJIBAKE_MAP:
            out = out.replace(bad, good)
    out = out.replace("\ufeff", "")
    return out


def is_collective_author(name: str) -> bool:
    if not name:
        return False
    return _strip_accents_alnum(name) in COLLECTIVE_AUTHOR_VARIANTS


def clean_author_underscores(name: str) -> str:
    """
    Repara guiones bajos en nombres de autor procedentes de metadatos sucios:
      - 'O_Leary' / 'D_Argyre' -> "O'Leary" / "D'Argyre"
      - 'Joe_Haldeman' / 'Gregory_Benford' -> 'Joe Haldeman' / 'Gregory Benford'
    """
    if not name or "_" not in name:
        return name
    # Inicial irlandesa/francesa con guion bajo en vez de apóstrofo: O_Leary, O_Donnell, D_Argyre
    s = re.sub(r"\b([OD])_([A-ZÁÉÍÓÚÑ])", r"\1'\2", name)
    # Resto de guiones bajos -> espacio
    s = s.replace("_", " ")
    return " ".join(s.split()).strip()


def split_coauthors_raw(raw: str) -> List[str]:
    """Divide una cadena de coautores por '&' o ';' respetando comas de 'Apellido, Nombre'."""
    if not raw:
        return []
    parts = [clean_author_underscores(p).strip(" ,;") for p in re.split(r"\s*(?:&|;)\s*", raw) if p.strip(" ,;")]
    return parts


def single_author_to_file_as(name: str, file_as_hint: str = "") -> str:
    """
    Convierte un autor individual a 'Apellido(s), Nombre' de forma inteligente:
    - Respeta 'VV.AA.'
    - Limpia guiones bajos ('Joe_Haldeman' -> 'Haldeman, Joe', 'O_Leary' -> "O'Leary")
    - Si ya tiene coma limpia (ej. 'Calvo Poyato, José'), la preserva tal cual
    - Si file_as_hint ya tiene coma y coincide con los mismos tokens, preserva la división
      de apellidos pero proyectando las tildes/ñ del OPF (`name`)
    - Respeta partículas ('de la Cruz', 'del Valle-Inclán', 'Le Guin', 'van der Rohe')
    """
    clean = clean_author_underscores(" ".join((name or "").split())).strip(" ,;")
    if not clean:
        return ""
    if is_collective_author(clean):
        return "VV.AA."
    if "," in clean:
        surn, giv = [p.strip(" ,") for p in clean.split(",", 1)]
        return f"{surn}, {giv}" if giv else surn

    # Si tenemos una pista ya formateada 'Apellido1 Apellido2, Nombre' con los mismos tokens,
    # preservamos su división de apellidos PERO conservando las tildes/ñ del OPF (`clean`).
    hint_clean = clean_author_underscores(file_as_hint or "").strip(" ,;")
    if hint_clean and "," in hint_clean and "&" not in hint_clean:
        def _ascii_key(tok: str) -> str:
            return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", tok).encode("ascii", "ignore").decode("ascii").lower())

        clean_words = re.findall(r"[^\s,]+", clean)
        hint_words = re.findall(r"[^\s,]+", hint_clean)
        t1 = sorted(_ascii_key(w) for w in clean_words if _ascii_key(w))
        t2 = sorted(_ascii_key(w) for w in hint_words if _ascii_key(w))
        if t1 and t1 == t2:
            accent_map: Dict[str, str] = {}
            for w in clean_words:
                k = _ascii_key(w)
                if k and (k not in accent_map or w != w.encode("ascii", "ignore").decode("ascii")):
                    accent_map[k] = w

            def _project_part(part_str: str) -> str:
                return " ".join(accent_map.get(_ascii_key(w), w) for w in part_str.split())

            surn_h, giv_h = [p.strip(" ,") for p in hint_clean.split(",", 1)]
            return f"{_project_part(surn_h)}, {_project_part(giv_h)}".strip(", ")

    parts = clean.split()
    if len(parts) <= 1:
        return clean

    # Retroceder incluyendo partículas que precedan al apellido (ej. 'Úrsula K. Le Guin', 'Ramón del Valle-Inclán')
    idx = len(parts) - 1
    while idx > 1 and parts[idx - 1].lower() in SURNAME_PARTICLES:
        idx -= 1
    surname = " ".join(parts[idx:])
    given = " ".join(parts[:idx])
    return f"{surname}, {given}" if given else surname


def file_as_to_display(file_as: str) -> str:
    """
    Convierte 'Apellido, Nombre' -> 'Nombre Apellido' (mantiene 'VV.AA.').
    Maneja correctamente coautores ('Brown, Fredric & Reynolds, Mack' -> 'Fredric Brown & Mack Reynolds').
    """
    pieces = split_coauthors_raw(file_as)
    if not pieces:
        return ""
    converted = []
    for piece in pieces:
        if is_collective_author(piece):
            converted.append("VV.AA.")
        elif "," in piece:
            surname, given = [p.strip(" ,") for p in piece.split(",", 1)]
            converted.append(f"{given} {surname}".strip() if given else surname)
        else:
            converted.append(piece)
    return " & ".join(converted)


def format_authors_file_as(authors: List[str], hint_file_as: str = "") -> str:
    """Formatea uno o varios coautores en formato file-as ('Apellido, Nombre & Apellido2, Nombre2')."""
    expanded: List[str] = []
    for a in authors:
        expanded.extend(split_coauthors_raw(a))
    if not expanded:
        return ""
    hint_parts = split_coauthors_raw(hint_file_as) if hint_file_as else []
    if len(expanded) == 1:
        return single_author_to_file_as(expanded[0], hint_parts[0] if len(hint_parts) == 1 else "")
    res = []
    for idx, auth in enumerate(expanded):
        h = hint_parts[idx] if idx < len(hint_parts) else ""
        res.append(single_author_to_file_as(auth, h))
    return " & ".join(res)


_TITLE_LEAD_WORDS = {
    "el", "la", "los", "las", "un", "una", "unos", "unas", "the", "a", "an",
    "mi", "mis", "tu", "tus", "su", "sus", "nuestro", "nuestra",
    "quien", "quién", "que", "qué", "como", "cómo", "donde", "dónde", "cuando", "cuándo",
    "uso", "viaje", "historia", "cuentos", "relatos", "mundos", "desierto", "ciudad",
    "noche", "dia", "día", "tiempo", "muerte", "vida", "guerra", "casa", "hombre",
    "mujer", "mundo", "tierra", "estrella", "planeta", "imperio", "reino", "sombra",
    "puerta", "camino", "sangre", "fuego", "hielo", "viento", "mar", "sol", "luna",
    "reconquistar", "regreso", "retorno", "crónicas", "cronicas", "memorias",
}
_TITLE_CONNECTORS_RE = re.compile(
    r"\b(?:de la|de los|de las|del|en el|en la|en los|en las|para el|para la|por el|por la|sobre el|sobre la|contra el|contra la|hacia el|hacia la|y el|y la|y los|y las|of the|in the|to the)\b",
    re.I,
)


def _score_title_vs_person(text: str) -> Tuple[int, int]:
    """
    Devuelve (title_score, person_score) para detectar cuando dc:title y dc:creator
    fueron intercambiados por error al importar el EPUB.
    """
    clean = re.sub(r"^\s*\[[^\]]+\]\s*", "", (text or "").strip())
    clean = clean_author_underscores(clean).strip()
    if not clean:
        return (0, 0)

    t_score = 0
    p_score = 0

    # Formato explícito 'Apellido, Nombre' (ej. 'Greenland, Colin') -> fuertemente persona
    if re.match(r"^[A-ZÁÉÍÓÚÑ][a-záéíóúñ'\-]+(?:\s+[A-ZÁÉÍÓÚÑ][a-záéíóúñ'\-]+)?,\s+[A-ZÁÉÍÓÚÑ]", clean):
        p_score += 5

    words = clean.split()
    first_low = words[0].lower().strip("¿¡\"'«(") if words else ""

    if first_low in _TITLE_LEAD_WORDS:
        t_score += 4
    if _TITLE_CONNECTORS_RE.search(clean) and first_low not in ("de", "del", "la", "le", "van", "von"):
        t_score += 3
    if any(ch in clean for ch in "?!¿¡:;()"):
        t_score += 3
    if re.search(r"\d", clean):
        t_score += 2
    # Palabra en minúscula distinta de partícula de apellido (ej. 'niebla y cenizas')
    non_part_lower = [w for w in words[1:] if w[0].islower() and w.lower() not in SURNAME_PARTICLES]
    if non_part_lower:
        t_score += 3
    if len(words) == 1 and first_low in _TITLE_LEAD_WORDS:
        t_score += 3

    # Señales de nombre de persona: inicial intermedia ('Clifford D. Simak', 'Robert A', 'J. R. R. Tolkien')
    if re.search(r"\b[A-Z]\.(?:\s|$)", clean) or re.match(r"^[A-ZÁÉÍÓÚÑ][a-záéíóúñ]+\s+[A-Z]$", clean):
        p_score += 4
    # 2 a 3 palabras todas capitalizadas sin conectores de título ni artículos
    if 2 <= len(words) <= 3 and all(w[0].isupper() for w in words) and t_score == 0:
        p_score += 2
    if len(words) >= 5 and "," not in clean and "&" not in clean:
        t_score += 2

    return (t_score, p_score)


def _should_swap_title_and_creator(
    cur_title: str,
    cur_author: str,
    creators_count: int,
    fn_info: Dict[str, str],
) -> bool:
    """Determina con alta precisión si dc:title y dc:creator[0] están intercambiados en el OPF."""
    if not cur_title or not cur_author:
        return False
    if is_collective_author(cur_author):
        return False

    clean_ct = re.sub(r"^\s*\[[^\]]+\]\s*", "", cur_title).strip()
    t_title, p_title = _score_title_vs_person(clean_ct)
    t_auth, p_auth = _score_title_vs_person(cur_author)

    # Guardia anti-falsos-positivos: si el OPF ya parece claramente correcto
    # (el título parece título y el autor parece persona), JAMÁS intercambiar.
    if t_title > p_title and p_auth > t_auth:
        return False

    # 1. Comprobación contra nombre de archivo SOLO cuando el archivo declara explícitamente
    #    'Apellido, Nombre - Título' (con coma inequívoca en el autor del archivo)
    if fn_info["author_raw"] and fn_info["title_raw"] and "," in fn_info["author_raw"]:
        w_ct = sorted(re.findall(r"[a-z0-9]+", unicodedata.normalize("NFKD", clean_ct).encode("ascii", "ignore").decode("ascii").lower()))
        w_ca = sorted(re.findall(r"[a-z0-9]+", unicodedata.normalize("NFKD", cur_author).encode("ascii", "ignore").decode("ascii").lower()))
        w_fa = sorted(re.findall(r"[a-z0-9]+", unicodedata.normalize("NFKD", fn_info["author_raw"]).encode("ascii", "ignore").decode("ascii").lower()))
        w_ft = sorted(re.findall(r"[a-z0-9]+", unicodedata.normalize("NFKD", fn_info["title_raw"]).encode("ascii", "ignore").decode("ascii").lower()))
        if w_ct and w_ca and w_ct == w_fa and w_ca == w_ft and w_ct != w_ca:
            return True

    # 2. Heurística estructural (captura casos donde TANTO el archivo como el OPF vienen invertidos)
    # Si cur_title parece persona (p_title >= 2 y t_title == 0) y cur_author parece título (t_auth >= 3 y p_auth == 0)
    if p_title >= 2 and t_title == 0 and t_auth >= 3 and p_auth == 0:
        return True
    # Si hay coautores (ej. ['Mundos en el Abismo', 'Javier Redal']) y el primero es título mientras cur_title es persona
    if creators_count >= 2 and p_title >= 2 and t_title == 0 and t_auth >= 2:
        return True
    # Si cur_title tiene formato explícito 'Apellido, Nombre' (p_title >= 5) y cur_author NO tiene coma
    if p_title >= 5 and "," not in cur_author and p_auth == 0:
        return True

    return False


def parse_filename_components(file_path: Path) -> Dict[str, str]:
    """
    Extrae de un nombre de archivo ePubLibre/colección:
      author_raw, title_raw, series_name, series_index, epl_id, epl_rev, device_suffix, extra_tags
    """
    stem = file_path.stem.strip()
    device_suffix = ""
    m_dev = re.search(r"(_X[34]p?)$", stem, re.I)
    if m_dev:
        device_suffix = m_dev.group(1)
        stem = stem[: m_dev.start()].strip()

    # ID ePubLibre y revisión
    epl_id = ""
    m_id = EPL_ID_RE.search(file_path.name)
    if m_id:
        epl_id = m_id.group(1)

    epl_rev = ""
    m_rev = EPL_REV_RE.search(stem)
    if m_rev:
        epl_rev = m_rev.group(1).strip()

    # Quitar prefijos numéricos / colección al inicio: "[ 04] ", "[ SF 07] ", "101. ", "1. "
    working = re.sub(r"^\s*\[\s*(?:SF\s*)?\d+\s*\]\s*", "", stem, flags=re.I)
    working = re.sub(r"^\s*\d{1,3}\.\s*", "", working)

    # Extraer saga [Saga NN] o (Saga NN) si aparece antes del título
    series_name = ""
    series_index = ""
    m_ser = re.search(r"[\[\(]([^\]\)\d][^\[\]\(\)]*?)\s+(\d+(?:\.\d+)?)[\]\)]", working)
    if m_ser and not re.match(r"^(?:r|rev|v|ver)\d", m_ser.group(1), re.I):
        cand_ser = m_ser.group(1).strip()
        if not re.match(r"^(?:trad|ed|edic|vol|tomo)", cand_ser, re.I) and len(cand_ser) >= 3:
            series_name = cand_ser
            series_index = m_ser.group(2).strip()

    # Quitar [ID], (rX.Y...), [Saga NN] para aislar Autor - Título
    clean = working
    if epl_id:
        clean = re.sub(rf"\s*\[{re.escape(epl_id)}\]\s*", " ", clean)
    clean = re.sub(r"[\(\[]\s*r\d+(?:\.\d+)+(?:\s+[^\)\]]{1,25})?\s*[\)\]]", " ", clean, flags=re.I)
    if series_name and series_index:
        clean = re.sub(
            rf"[\[\(]\s*{re.escape(series_name)}\s+{re.escape(series_index)}\s*[\]\)]",
            " ",
            clean,
            flags=re.I,
        )
    clean = " ".join(clean.split()).strip()

    author_raw = ""
    title_raw = clean
    if " - " in clean:
        parts = [p.strip() for p in clean.split(" - ") if p.strip()]
        if len(parts) >= 3 and "," in parts[1] and "," not in parts[0]:
            # "Premio Hugo 1953 - Bester, Alfred - El hombre demolido"
            author_raw = parts[1]
            title_raw = " - ".join(parts[2:])
        elif len(parts) >= 2:
            p0, p1 = parts[0], " - ".join(parts[1:])
            if ("," in p1 and "," not in p0 and " - " not in p1) or is_collective_author(p1):
                author_raw = p1
                title_raw = p0
            elif "," not in p0 and "," not in p1 and " - " not in p1:
                t0, ps0 = _score_title_vs_person(p0)
                t1, ps1 = _score_title_vs_person(p1)
                if t0 >= 3 and ps0 == 0 and ps1 >= 2 and t1 == 0:
                    author_raw = p1
                    title_raw = p0
                else:
                    author_raw = p0
                    title_raw = p1
            else:
                author_raw = p0
                title_raw = p1

    # Reparar ¿ huérfano en título reconstruido si venía de Windows
    if "¿" in title_raw and "?" not in title_raw:
        title_raw = title_raw + "?"
    if "¡" in title_raw and "!" not in title_raw:
        title_raw = title_raw + "!"

    return {
        "author_raw": author_raw.strip(),
        "title_raw": title_raw.strip(),
        "series_name": series_name,
        "series_index": series_index,
        "epl_id": epl_id,
        "epl_rev": epl_rev,
        "device_suffix": device_suffix,
    }


def _sample_book_text(pkg: EpubPackage) -> str:
    manifest_by_id = {it.attrib.get("id", ""): it for it in pkg.get_manifest_items()}
    chunks: List[str] = []
    for ref in pkg.get_spine_itemrefs()[:8]:
        it = manifest_by_id.get(ref.attrib.get("idref", ""))
        if it is None:
            continue
        zp = pkg.resolve_href(pkg.opf_dir, it.attrib.get("href", ""))
        if zp not in pkg.files:
            continue
        root = _xml_parse_recover(pkg.files[zp])
        if root is None:
            continue
        txt = " ".join("".join(root.itertext()).split())
        if len(txt) > 100:
            chunks.append(txt[:2000])
        if len(chunks) >= 4:
            break
    return " ".join(chunks)


ACRONYMS_PRESERVE = {
    "SPQR", "ADN", "ARN", "CIA", "FBI", "NASA", "ONU", "OVNI", "URSS",
    "USA", "EEUU", "EE.UU.", "UE", "OTAN", "KGB", "BBC", "TV", "IA", "AI",
    "PDF", "EPUB", "VV.AA.", "AA.VV.", "I", "II", "III", "IV", "V", "VI",
    "VII", "VIII", "IX", "X", "XI", "XII", "XIII", "XIV", "XV", "XVI",
    "XVII", "XVIII", "XIX", "XX", "XXI",
}


def normalize_all_caps_title(title: str) -> str:
    """
    Si un título está íntegramente en MAYÚSCULAS o minúsculas (>=6 letras),
    lo convierte a estilo oración español preservando siglas y números romanos.
    """
    clean = " ".join((title or "").split()).strip()
    letters = [c for c in clean if c.isalpha()]
    if len(letters) < 6:
        return clean
    if not (all(c.isupper() for c in letters) or all(c.islower() for c in letters)):
        return clean

    words = clean.split()
    out = []
    capitalize_next = True
    for w in words:
        stripped = w.strip("¿¡«»\"'()[].,:;!?-")
        if stripped.upper() in ACRONYMS_PRESERVE:
            out.append(w.upper())
            capitalize_next = w.endswith((":", ".", "?", "!"))
            continue
        low = w.lower()
        if capitalize_next:
            # Capitalizar la primera letra alfabética (respetando '¿', '¡', '«')
            chars = list(low)
            for i, ch in enumerate(chars):
                if ch.isalpha():
                    chars[i] = ch.upper()
                    break
            out.append("".join(chars))
        else:
            out.append(low)
        capitalize_next = w.endswith((":", ".", "?", "!"))
    return " ".join(out)


def normalize_all_caps_author(author: str) -> str:
    """Normaliza autores en TODO MAYÚSCULAS o todo minúsculas respetando partículas y VV.AA."""
    clean = " ".join((author or "").split()).strip()
    if is_collective_author(clean):
        return "VV.AA."
    letters = [c for c in clean if c.isalpha()]
    if len(letters) < 6:
        return clean
    if not (all(c.isupper() for c in letters) or all(c.islower() for c in letters)):
        return clean

    parts = clean.split()
    out = []
    for idx, w in enumerate(parts):
        if idx > 0 and w.lower() in SURNAME_PARTICLES and not w.endswith("."):
            out.append(w.lower())
        elif re.match(r"^[a-zA-Z]\.$", w):
            out.append(w.upper())
        elif "-" in w:
            out.append("-".join(sub.capitalize() for sub in w.split("-")))
        elif "'" in w or "’" in w:
            sep = "'" if "'" in w else "’"
            out.append(sep.join(sub.capitalize() for sub in w.split(sep)))
        else:
            out.append(w.capitalize())
    return " ".join(out)


def _rescue_from_internal_epl_pages(pkg: EpubPackage) -> Dict[str, Any]:
    """
    Rescate 100% offline desde páginas internas estándar de ePubLibre:
      - sinopsis.xhtml / resumen.xhtml / contraportada.xhtml -> description
      - info.xhtml / creditos.xhtml -> year, subjects
    """
    rescued: Dict[str, Any] = {}
    for zpath, data in pkg.files.items():
        low_base = posixpath.basename(zpath).lower()
        if not low_base.endswith((".xhtml", ".html", ".htm")):
            continue

        if not rescued.get("description") and any(k in low_base for k in ("sinopsis", "resumen", "contraportada", "blurb")):
            root = _xml_parse_recover(data)
            if root is not None:
                paras = []
                for el in root.iter():
                    if _local_tag(el) in ("p", "div"):
                        # Evitar contenedores con hijos <p> para no duplicar texto
                        if _local_tag(el) == "div" and any(_local_tag(ch) == "p" for ch in el):
                            continue
                        txt = " ".join("".join(el.itertext()).split()).strip()
                        if txt and txt.lower() not in ("sinopsis", "resumen", "contraportada") and len(txt) >= 25:
                            paras.append(txt)
                if paras:
                    desc = "\n".join(paras)[:1800]
                    if len(desc) >= 40:
                        rescued["description"] = desc

        if any(k in low_base for k in ("info", "credito", "colofon", "legal")):
            root = _xml_parse_recover(data)
            if root is not None:
                full_txt = " ".join("".join(root.itertext()).split())
                if not rescued.get("year"):
                    m_yr = re.search(
                        r"(?:año(?:\s+de\s+publicaci[oó]n)?|publicaci[oó]n\s+original|fecha\s+original|©)\s*[:\-]?\s*(\d{4})\b",
                        full_txt,
                        re.I,
                    )
                    if m_yr:
                        yr = int(m_yr.group(1))
                        if 1450 <= yr <= 2030:
                            rescued["year"] = str(yr)
                if not rescued.get("subjects"):
                    m_gen = re.search(r"g[eé]neros?\s*[:\-]\s*([^\n\r|]{3,80})", full_txt, re.I)
                    if m_gen:
                        cand = [g.strip(" .;") for g in re.split(r"[,;/]", m_gen.group(1)) if g.strip(" .;")]
                        cand = [g for g in cand if len(g) <= 30 and not re.search(r"\d{3,}", g)]
                        if cand:
                            rescued["subjects"] = cand[:5]
    return rescued


def apply_level2_metadata(pkg: EpubPackage, online_data: Optional[Dict[str, Any]] = None) -> None:
    """Aplica la normalización de metadatos y estándares ePubLibre (Nivel 2)."""
    if pkg.opf_root is None:
        return
    meta_el = pkg.find_opf_section("metadata")
    if meta_el is None:
        return
    ns = pkg.opf_ns_prefix()
    fn_info = parse_filename_components(pkg.source_path)

    # Localizar elementos existentes
    title_els = [el for el in meta_el if _local_tag(el) == "title"]
    creator_els = [el for el in meta_el if _local_tag(el) == "creator"]
    lang_els = [el for el in meta_el if _local_tag(el) == "language"]
    desc_els = [el for el in meta_el if _local_tag(el) == "description"]
    subj_els = [el for el in meta_el if _local_tag(el) == "subject"]
    date_els = [el for el in meta_el if _local_tag(el) == "date"]
    pub_els = [el for el in meta_el if _local_tag(el) in ("publisher", "rights")]

    cur_title = (title_els[0].text or "").strip() if title_els else ""
    cur_author = (creator_els[0].text or "").strip() if creator_els else ""

    # 1. Detectar título y autor INTERCAMBIADOS en el OPF (ej. Greenland, Colin - Reconquistar Plenty,
    #    La Autopista de la Eternidad - Clifford D. Simak, Mundos en el Abismo - Juan Miguel Aguilera)
    if _should_swap_title_and_creator(cur_title, cur_author, len(creator_els), fn_info):
        clean_new_author = re.sub(r"^\s*\[[^\]]+\]\s*", "", cur_title).strip()
        clean_new_title = cur_author.strip()
        title_els[0].text = clean_new_title
        disp_new_auth = file_as_to_display(clean_new_author)
        creator_els[0].text = disp_new_auth
        if not pkg.is_epub3:
            creator_els[0].set(f"{{{OPF_NS}}}file-as", format_authors_file_as([clean_new_author]))
        cur_title, cur_author = clean_new_title, disp_new_auth
        pkg.record_change(f"META-001/002: Corregidos dc:title='{cur_title}' y dc:creator='{cur_author}' intercambiados en OPF")

    # 2. Reconstruir dc:title si ausente o basura (META-001)
    bad_title = (
        not cur_title
        or cur_title.lower() in BAD_TITLE_VALUES
        or bool(re.search(r"\.(?:epub|pdf|doc|docx|rtf|txt)$", cur_title, re.I))
        or cur_title.lower().startswith("microsoft word")
    )
    if bad_title and fn_info["title_raw"]:
        reconstructed_title = fn_info["title_raw"]
        if title_els:
            title_els[0].text = reconstructed_title
        else:
            t_el = LET.SubElement(meta_el, f"{{{DC_NS}}}title")
            t_el.text = reconstructed_title
            title_els = [t_el]
        cur_title = reconstructed_title
        pkg.record_change(f"META-001: Reconstruido dc:title='{cur_title}' desde el nombre de archivo")
    elif cur_title:
        fixed_t = repair_mojibake_str(cur_title)
        if fixed_t != cur_title:
            title_els[0].text = fixed_t
            cur_title = fixed_t
            pkg.record_change("META-001: Reparado mojibake en dc:title")

    # 3. Reconstruir dc:creator si ausente o basura (META-002)
    bad_author = not cur_author or cur_author.lower() in BAD_AUTHOR_VALUES
    if bad_author and fn_info["author_raw"]:
        hint_fa = fn_info["author_raw"]
        if is_collective_author(hint_fa):
            coauthor_pieces = ["VV.AA."]
        else:
            coauthor_pieces = split_coauthors_raw(hint_fa) or [hint_fa]

        # Limpiar elementos vacíos previos y crear un <dc:creator> limpio por cada coautor
        for old_c in list(creator_els):
            meta_el.remove(old_c)
        creator_els = []
        created_labels = []
        for piece in coauthor_pieces:
            disp_a = "VV.AA." if is_collective_author(piece) else file_as_to_display(piece)
            fa_a = "VV.AA." if is_collective_author(piece) else single_author_to_file_as(disp_a, piece)
            c_el = LET.SubElement(meta_el, f"{{{DC_NS}}}creator")
            c_el.text = disp_a
            if not pkg.is_epub3:
                c_el.set(f"{{{OPF_NS}}}role", "aut")
                c_el.set(f"{{{OPF_NS}}}file-as", fa_a)
            creator_els.append(c_el)
            created_labels.append(disp_a)
        cur_author = created_labels[0] if created_labels else ""
        pkg.record_change(f"META-002: Reconstruido dc:creator='{' & '.join(created_labels)}' desde archivo")

    # 4. Unificar autoría colectiva (META-003), limpiar guiones bajos y normalizar opf:file-as (META-005)
    for c_el in creator_els:
        raw_c = (c_el.text or "").strip()
        c_txt = clean_author_underscores(repair_mojibake_str(raw_c)).strip(" ,;")
        if not c_txt:
            continue
        if is_collective_author(c_txt):
            changed_col = (raw_c != "VV.AA.")
            c_el.text = "VV.AA."
            if not pkg.is_epub3:
                old_fa = c_el.attrib.get(f"{{{OPF_NS}}}file-as", "")
                if old_fa != "VV.AA.":
                    c_el.set(f"{{{OPF_NS}}}file-as", "VV.AA.")
                    changed_col = True
            if changed_col:
                pkg.record_change(f"META-003: Unificada autoría colectiva '{raw_c}' -> 'VV.AA.'")
        else:
            if c_txt != raw_c:
                c_el.text = c_txt
                pkg.record_change(f"META-002: Saneado dc:creator '{raw_c}' -> '{c_txt}'")
            if not pkg.is_epub3:
                cur_fa = c_el.attrib.get(f"{{{OPF_NS}}}file-as", "").strip()
                # Validar que el file-as actual corresponde a este autor, no tiene comas corruptas ni guiones bajos
                fa_invalid = (
                    not cur_fa
                    or cur_fa.endswith(",")
                    or cur_fa.startswith(",")
                    or ",," in cur_fa
                    or "_" in cur_fa
                    or (" " in c_txt and "," not in cur_fa and not is_collective_author(cur_fa))
                )
                if cur_fa and not fa_invalid:
                    t_c = set(re.findall(r"[a-z0-9]{2,}", unicodedata.normalize("NFKD", c_txt).encode("ascii", "ignore").decode("ascii").lower()))
                    t_f = set(re.findall(r"[a-z0-9]{2,}", unicodedata.normalize("NFKD", cur_fa).encode("ascii", "ignore").decode("ascii").lower()))
                    if t_c and t_f and not (t_c & t_f):
                        fa_invalid = True
                if fa_invalid:
                    new_fa = format_authors_file_as([c_txt], fn_info["author_raw"])
                    if new_fa:
                        c_el.set(f"{{{OPF_NS}}}file-as", new_fa)
                        pkg.record_change(f"META-005: Establecido opf:file-as='{new_fa}'")

    # 5. Idioma dc:language (META-006 y META-007)
    cur_lang = (lang_els[0].text or "").strip() if lang_els else ""
    cur_lang_low = cur_lang.lower()
    lang_base = re.split(r"[-_]", cur_lang_low)[0] if cur_lang_low else ""
    detected_lang = _detect_text_language(_sample_book_text(pkg))

    target_lang = ""
    if not cur_lang or lang_base not in VALID_ISO_639_BASE:
        if cur_lang_low in LANGUAGE_NAME_TO_ISO:
            target_lang = LANGUAGE_NAME_TO_ISO[cur_lang_low]
        elif detected_lang:
            target_lang = detected_lang
        else:
            target_lang = "es"
        if lang_els:
            lang_els[0].text = target_lang
        else:
            l_el = LET.SubElement(meta_el, f"{{{DC_NS}}}language")
            l_el.text = target_lang
            lang_els = [l_el]
        pkg.record_change(f"META-006: Normalizado dc:language '{cur_lang or '<vacío>'}' -> '{target_lang}'")
    elif detected_lang and _norm_lang_code(cur_lang) != detected_lang:
        lang_els[0].text = detected_lang
        pkg.record_change(f"META-007: Corregido dc:language contradictorio '{cur_lang}' -> '{detected_lang}' (detectado en texto)")

    final_lang_norm = _norm_lang_code((lang_els[0].text or "es") if lang_els else "es")

    # 6. Sagas en título/archivo -> calibre:series / belongs-to-collection (META-008)
    has_series = any(
        _local_tag(el) == "meta" and (
            el.attrib.get("name", "").lower() == "calibre:series"
            or el.attrib.get("property", "").lower() == "belongs-to-collection"
        )
        for el in meta_el
    )
    if not has_series:
        s_name = fn_info["series_name"]
        s_idx = fn_info["series_index"]
        m_ts = SERIES_IN_TITLE_RE.match(cur_title)
        if m_ts:
            m_inner = re.match(r"^(.+?)\s+(\d+(?:\.\d+)?)$", m_ts.group(1).strip())
            if m_inner:
                s_name = m_inner.group(1).strip()
                s_idx = m_inner.group(2).strip()
                clean_t = m_ts.group(2).strip()
                if title_els and clean_t:
                    title_els[0].text = clean_t
                    cur_title = clean_t
        if s_name:
            m1 = LET.SubElement(meta_el, f"{ns}meta")
            m1.set("name", "calibre:series")
            m1.set("content", s_name)
            if s_idx:
                m2 = LET.SubElement(meta_el, f"{ns}meta")
                m2.set("name", "calibre:series_index")
                m2.set("content", s_idx)
            if pkg.is_epub3:
                cid = "series-col-1"
                mc = LET.SubElement(meta_el, f"{ns}meta")
                mc.set("property", "belongs-to-collection")
                mc.set("id", cid)
                mc.text = s_name
                if s_idx:
                    mp = LET.SubElement(meta_el, f"{ns}meta")
                    mp.set("refines", f"#{cid}")
                    mp.set("property", "group-position")
                    mp.text = s_idx
            pkg.record_change(f"META-008: Añadido metadato de serie '{s_name} #{s_idx or '1'}'")

    # 7. Géneros dc:subject: separar concatenados y normalizar inglés -> español (META-010)
    if subj_els:
        raw_subjs = [(el.text or "").strip() for el in subj_els]
        normalized_subjs: List[str] = []
        seen_norm_s = set()
        changed_subjs = False
        for rs in raw_subjs:
            parts = [p.strip() for p in re.split(r"[,;/|]", repair_mojibake_str(rs)) if p.strip()]
            if len(parts) > 1:
                changed_subjs = True
            for p in parts:
                pl = p.lower()
                if pl in JUNK_SUBJECTS:
                    changed_subjs = True
                    continue
                if final_lang_norm == "es" and pl in SUBJECT_EN_TO_ES:
                    mapped = SUBJECT_EN_TO_ES[pl]
                    if not mapped:
                        changed_subjs = True
                        continue
                    if mapped != p:
                        changed_subjs = True
                        p = mapped
                key = _strip_accents_alnum(p)
                if key and key not in seen_norm_s:
                    seen_norm_s.add(key)
                    normalized_subjs.append(p)
                else:
                    changed_subjs = True

        if changed_subjs and normalized_subjs:
            for el in subj_els:
                meta_el.remove(el)
            for s_val in normalized_subjs:
                se = LET.SubElement(meta_el, f"{{{DC_NS}}}subject")
                se.text = s_val
            pkg.record_change(f"META-010: Normalizados {len(normalized_subjs)} géneros <dc:subject>")

    # 8. Limpiar fechas ficticias 0101-01-01 (META-011)
    for d_el in list(date_els):
        dt = (d_el.text or "").strip()
        if dt and not _is_valid_iso_date(dt):
            if dt.startswith("0101-01-01") or dt.startswith("0000"):
                meta_el.remove(d_el)
                pkg.record_change(f"META-011: Eliminada fecha ficticia dc:date='{dt}'")

    # 9. Reparar mojibake y spam en dc:description / dc:publisher / dc:rights (META-009, META-013)
    for d_el in desc_els:
        orig_d = d_el.text or ""
        new_d = repair_mojibake_str(orig_d)
        for sp in SPAM_PATTERNS:
            new_d = sp.sub("", new_d)
        if new_d != orig_d:
            d_el.text = new_d.strip()
            pkg.record_change("META-009/013: Limpiado mojibake/spam en dc:description")

    for p_el in list(pub_els):
        ptxt = p_el.text or ""
        if any(sp.search(ptxt) for sp in SPAM_PATTERNS):
            meta_el.remove(p_el)
            pkg.record_change(f"META-013: Eliminado spam de portal externo en <dc:{_local_tag(p_el)}>")

    # 10. Normalizar TODO MAYÚSCULAS / todo minúsculas en título y autor (META-015)
    if title_els and (title_els[0].text or "").strip():
        t_orig = title_els[0].text.strip()
        t_fixed = normalize_all_caps_title(t_orig)
        if t_fixed != t_orig:
            title_els[0].text = t_fixed
            pkg.record_change(f"META-015: Normalizadas mayúsculas/minúsculas en dc:title ('{t_orig[:40]}' -> '{t_fixed[:40]}')")

    for c_el in creator_els:
        c_orig = (c_el.text or "").strip()
        if c_orig:
            c_fixed = normalize_all_caps_author(c_orig)
            if c_fixed != c_orig:
                c_el.text = c_fixed
                if not pkg.is_epub3:
                    c_el.set(f"{{{OPF_NS}}}file-as", single_author_to_file_as(c_fixed))
                pkg.record_change(f"META-015: Normalizadas mayúsculas/minúsculas en dc:creator ('{c_orig}' -> '{c_fixed}')")

    # 11. Rescate interno 100% offline desde sinopsis.xhtml / info.xhtml de ePubLibre
    #     y complemento opcional con enriquecimiento online (Bloque 3: Open Library / Google Books)
    need_desc = not any((d.text or "").strip() for d in desc_els)
    need_subjs = not any((s.text or "").strip() for s in meta_el if _local_tag(s) == "subject")
    need_date = not any((d.text or "").strip() for d in meta_el if _local_tag(d) == "date")
    need_isbn = not any(
        re.search(r"97[89]\d{10}", re.sub(r"[^0-9]", "", (el.text or "")))
        for el in meta_el
        if _local_tag(el) == "identifier"
    )

    if need_desc or need_subjs or need_date:
        rescued = _rescue_from_internal_epl_pages(pkg)
        if need_desc and rescued.get("description"):
            d_new = LET.SubElement(meta_el, f"{{{DC_NS}}}description")
            d_new.text = rescued["description"]
            need_desc = False
            pkg.record_change("META-009: Rescatada sinopsis <dc:description> desde página interna (sinopsis.xhtml)")
        if need_date and rescued.get("year"):
            dt_new = LET.SubElement(meta_el, f"{{{DC_NS}}}date")
            dt_new.text = rescued["year"]
            need_date = False
            pkg.record_change(f"META-011: Rescatado año dc:date='{rescued['year']}' desde info.xhtml")
        if need_subjs and rescued.get("subjects"):
            for s_val in rescued["subjects"]:
                se = LET.SubElement(meta_el, f"{{{DC_NS}}}subject")
                se.text = s_val
            need_subjs = False
            pkg.record_change(f"META-010: Rescatados {len(rescued['subjects'])} género(s) desde info.xhtml")

    if online_data:
        src_lbl = online_data.get("source", "online")
        if need_desc and online_data.get("description"):
            d_new = LET.SubElement(meta_el, f"{{{DC_NS}}}description")
            d_new.text = online_data["description"]
            pkg.record_change(f"META-009 [ONLINE:{src_lbl}]: Añadida sinopsis <dc:description>")
        if need_subjs and online_data.get("subjects"):
            for s_val in online_data["subjects"]:
                se = LET.SubElement(meta_el, f"{{{DC_NS}}}subject")
                se.text = s_val
            pkg.record_change(f"META-010 [ONLINE:{src_lbl}]: Añadidos {len(online_data['subjects'])} géneros <dc:subject>")
        if need_date and online_data.get("year"):
            dt_new = LET.SubElement(meta_el, f"{{{DC_NS}}}date")
            dt_new.text = str(online_data["year"])
            pkg.record_change(f"META-011 [ONLINE:{src_lbl}]: Añadido año dc:date='{online_data['year']}'")
        if need_isbn and online_data.get("isbn"):
            id_new = LET.SubElement(meta_el, f"{{{DC_NS}}}identifier")
            if not pkg.is_epub3:
                id_new.set(f"{{{OPF_NS}}}scheme", "ISBN")
            id_new.text = f"urn:isbn:{online_data['isbn']}"
            pkg.record_change(f"META-012 [ONLINE:{src_lbl}]: Añadido ISBN {online_data['isbn']}")
