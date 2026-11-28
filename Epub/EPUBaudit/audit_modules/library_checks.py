"""
Auditoría a nivel de BIBLIOTECA / CATÁLOGO (100% SOLO LECTURA).
Opera sobre los resultados ya extraídos por epub_checks sin reabrir los EPUBs
(salvo para calcular SHA-256 únicamente en pares con exactamente el mismo tamaño en bytes).

Detecta:
  - LIB-001: Nombre de archivo fuera del estándar canónico
  - LIB-002: Nombre de archivo invertido (Título - Autor)
  - LIB-003: Defectos tipográficos en nombre (signos ¿/¡ huérfanos, etiquetas duplicadas, espacios dobles)
  - LIB-004: Nombre de archivo ASCII (sin tildes/ñ) frente a OPF con diacríticos
  - LIB-005: Ruta completa demasiado larga para Windows (>255 caracteres)
  - LIB-006: Etiquetas de idioma extranjero ([EN], [FR], [CA], [GL], ...)
  - LIB-007: Duplicados binarios exactos (SHA-256)
  - LIB-008: Duplicados de obra y múltiples revisiones ePubLibre ([ID] r1.0 vs r1.4 vs invertidos)
"""

import hashlib
import re
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

# Acepta "Apellido, Nombre - Título.epub" (incluyendo guiones intra-palabra como Jean-Pierre o Valle-Inclán) y "VV.AA. - Título.epub"
CANONICAL_NAME_RE = re.compile(r"^(?:.+?,\s*.+?|VV\.AA\.)\s+-\s+.+\.epub$", re.IGNORECASE)
LANG_TAG_RE = re.compile(r"[\[\(]([a-zA-Z]{2,3})[\]\)]")
ROMAN_WHITELIST = {"II", "III", "IV", "VI", "VII", "VIII", "IX", "X", "XI", "XII"}
FOREIGN_LANG_CODES = {
    "EN", "ENG", "FR", "FRA", "IT", "ITA", "PT", "POR", "DE", "GER", "DEU",
    "RU", "RUS", "GL", "GLG", "EU", "EUS", "CA", "CAT", "ZH", "CHI", "JA", "JPN",
    "KO", "KOR", "PL", "POL", "NL", "NLD", "SV", "SWE", "DA", "DAN", "FI", "FIN",
    "TR", "TUR", "AR", "ARA", "HE", "HEB", "EL", "ELL",
}
TRANSLATOR_RE = re.compile(r"[\(\[]\s*trad\.?\s+([^\)\]]+)[\)\]]", re.I)
VOLUME_RE = re.compile(r"\b(?:vol(?:umen)?|tomo|parte|libro|book)\s*\.?\s*(\d+|[ivxlc]+)\b", re.I)


def _norm_ascii(text: str) -> str:
    return unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii").lower()


def _words_sorted(text: str) -> str:
    clean = re.sub(r"[\(\[].*?[\)\]]", " ", text or "")
    words = sorted(re.findall(r"[a-z0-9]+", _norm_ascii(clean)))
    return " ".join(words)


def _strip_tags_canonical(text: str) -> str:
    clean = re.sub(r"[\(\[].*?[\)\]]", " ", text or "")
    return re.sub(r"[^a-z0-9]", "", _norm_ascii(clean))


def _parse_rev_tuple(rev_str: str) -> Tuple[int, ...]:
    m = re.search(r"(\d+(?:\.\d+)*)", rev_str or "")
    if not m:
        return (-1,)
    try:
        return tuple(int(p) for p in m.group(1).split("."))
    except ValueError:
        return (-1,)


def _sha256_file(path_str: str) -> Optional[str]:
    h = hashlib.sha256()
    try:
        with open(path_str, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _add_issue(book: Dict[str, Any], code: str, detail: str) -> None:
    if any(i["code"] == code for i in book["issues"]):
        return
    book["issues"].append({"code": code, "detail": detail[:240]})


def run_library_checks(
    books: List[Dict[str, Any]],
    config: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Ejecuta comprobaciones globales de biblioteca, añade hallazgos LIB-* a cada libro
    y devuelve un resumen estructurado de grupos de duplicados para el informe.
    """
    max_path_len = int(config.get("max_windows_path_len", 255))
    compute_binary_dupes = config.get("profile", "deep") == "deep"

    # ---------------------------------------------------------
    # 1. REGLAS DE NOMBRES, RUTAS E IDIOMAS POR ARCHIVO
    # ---------------------------------------------------------
    epl_id_groups: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    sym_groups: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
    size_groups: Dict[int, List[Dict[str, Any]]] = defaultdict(list)

    for book in books:
        fpath = book["file_path"]
        fname = book["file_name"]
        stem = Path(fname).stem
        meta = book.get("meta", {})
        size_b = int(book.get("size_bytes", 0))

        if size_b > 0:
            size_groups[size_b].append(book)

        # LIB-005: Ruta larga Windows
        if len(fpath) > max_path_len:
            _add_issue(book, "LIB-005", f"Ruta de {len(fpath)} caracteres (límite seguro: {max_path_len}).")

        # LIB-006: Etiqueta de idioma extranjero
        lang_hits = []
        for m in LANG_TAG_RE.finditer(fname):
            code = m.group(1).upper()
            if code not in ROMAN_WHITELIST and code in FOREIGN_LANG_CODES:
                lang_hits.append(m.group(0))
        if lang_hits:
            _add_issue(book, "LIB-006", f"Etiqueta(s) de idioma extranjero: {', '.join(lang_hits)}")

        # LIB-003: Defectos tipográficos en nombre de archivo
        typo_issues = []
        if "¿" in stem and "?" not in stem:
            typo_issues.append("signo '¿' huérfano (sin '?' final)")
        if "¡" in stem and "!" not in stem:
            typo_issues.append("signo '¡' huérfano (sin '!' final)")
        if "  " in stem:
            typo_issues.append("espacios dobles")
        # Etiquetas duplicadas entre paréntesis/corchetes: ej. (trad. X) (trad. X)
        tags = re.findall(r"[\(\[][^\)\]]{3,}[\)\]]", stem)
        seen_norm_tags: Set[str] = set()
        for t in tags:
            nt = _strip_tags_canonical(t[1:-1])
            if nt and nt in seen_norm_tags:
                typo_issues.append(f"etiqueta duplicada {t}")
                break
            if nt:
                seen_norm_tags.add(nt)
        if typo_issues:
            _add_issue(book, "LIB-003", "; ".join(typo_issues))

        # LIB-001: Nombre fuera del estándar canónico
        clean_for_pattern = re.sub(r"^\s*\[[^\]]+\]\s*", "", fname)
        if not CANONICAL_NAME_RE.match(clean_for_pattern):
            _add_issue(book, "LIB-001", f"Nombre no canónico: '{fname}'")

        # LIB-002: Nombre invertido (Título - Autor)
        base_no_tags = re.sub(r"[\(\[].*?[\)\]]", "", stem).strip()
        base_no_tags = re.sub(r"_X[34]p?$", "", base_no_tags, flags=re.I).strip()
        if " - " in base_no_tags:
            split_parts = [p.strip() for p in base_no_tags.split(" - ") if p.strip()]
            if len(split_parts) >= 3 and "," in split_parts[1] and "," not in split_parts[0]:
                # Formato "Prefijo/Premio/Año - Apellido, Nombre - Título" -> no está invertido
                part_a = split_parts[1]
                part_b = " - ".join(split_parts[2:])
            elif len(split_parts) >= 2:
                part_a = split_parts[0]
                part_b = " - ".join(split_parts[1:])
            else:
                part_a, part_b = "", ""

            is_inverted = False
            reason = ""
            opf_title = meta.get("title", "")
            opf_authors = meta.get("authors") or []
            opf_author = opf_authors[0] if opf_authors else ""

            if part_a and part_b:
                if opf_title and opf_author:
                    wa, wb = _words_sorted(part_a), _words_sorted(part_b)
                    wt, wau = _words_sorted(opf_title), _words_sorted(opf_author)
                    if wa and wb and wa == wt and wb == wau and wa != wau:
                        is_inverted = True
                        reason = "confirmado por metadatos OPF"
                if not is_inverted:
                    if "," in part_b and "," not in part_a and " - " not in part_b:
                        is_inverted = True
                        reason = "formato 'Título - Apellido, Nombre'"
                    elif _strip_tags_canonical(part_b) in ("vvaa", "aavv", "variosautores"):
                        is_inverted = True
                        reason = "autor colectivo a la derecha"

                if is_inverted:
                    _add_issue(book, "LIB-002", f"Posible nombre invertido ({reason}): '{part_a} - {part_b}'")

                # Indexar para búsqueda simétrica de duplicados
                wa, wb = _words_sorted(part_a), _words_sorted(part_b)
                if wa and wb:
                    sym_key = tuple(sorted([wa, wb]))
                    sym_groups[sym_key].append(book)

        # LIB-004: Nombre de archivo sin tildes/ñ frente a OPF con diacríticos
        opf_text = f"{' '.join(meta.get('authors') or [])} {meta.get('title', '')}"
        has_diacritics_opf = bool(re.search(r"[áéíóúüñÁÉÍÓÚÜÑ]", opf_text))
        has_diacritics_fn = bool(re.search(r"[áéíóúüñÁÉÍÓÚÜÑ]", stem))
        if has_diacritics_opf and not has_diacritics_fn:
            _add_issue(book, "LIB-004", "El nombre en disco omite tildes/ñ que sí existen en el OPF.")

        # Indexar por ID ePubLibre
        epl_id = meta.get("epl_id", "")
        if epl_id:
            epl_id_groups[epl_id].append(book)

    # ---------------------------------------------------------
    # 2. DUPLICADOS BINARIOS EXACTOS (SHA-256 SOLO EN MISMO TAMAÑO)
    # ---------------------------------------------------------
    exact_dupe_groups: List[Dict[str, Any]] = []
    if compute_binary_dupes:
        for size_b, candidates in size_groups.items():
            if len(candidates) < 2:
                continue
            by_hash: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
            for b in candidates:
                digest = _sha256_file(b["file_path"])
                if digest:
                    by_hash[digest].append(b)
            for digest, grp in by_hash.items():
                if len(grp) > 1:
                    exact_dupe_groups.append({
                        "type": "EXACTO_SHA256",
                        "key": digest[:16],
                        "count": len(grp),
                        "size_bytes": size_b,
                        "files": [g["file_path"] for g in grp],
                    })
                    for g in grp:
                        _add_issue(g, "LIB-007", f"Idéntico byte a byte a otros {len(grp) - 1} archivo(s) (SHA256:{digest[:10]}).")

    # ---------------------------------------------------------
    # 3. DUPLICADOS POR ID EPUBLIBRE (MÚLTIPLES REVISIONES)
    # ---------------------------------------------------------
    work_dupe_groups: List[Dict[str, Any]] = []
    already_grouped_paths: Set[str] = set()

    for epl_id, grp in epl_id_groups.items():
        if len(grp) < 2:
            continue
        sorted_grp = sorted(grp, key=lambda b: _parse_rev_tuple(b.get("meta", {}).get("epl_rev", "")), reverse=True)
        best = sorted_grp[0]
        revs = [b.get("meta", {}).get("epl_rev") or "sin rev" for b in sorted_grp]
        work_dupe_groups.append({
            "type": "EPUBLIBRE_ID",
            "key": f"[{epl_id}]",
            "count": len(sorted_grp),
            "suggested_keep": best["file_name"],
            "revisions": revs,
            "files": [g["file_path"] for g in sorted_grp],
        })
        for g in sorted_grp:
            already_grouped_paths.add(g["file_path"])
            _add_issue(
                g,
                "LIB-008",
                f"Mismo ID ePubLibre [{epl_id}] ({len(sorted_grp)} copias; revisiones: {', '.join(revs[:4])}; sugerida: {best['file_name']})",
            )

    # ---------------------------------------------------------
    # 4. DUPLICADOS DE OBRA POR HUELLA SIMÉTRICA (AUTOR ↔ TÍTULO)
    # ---------------------------------------------------------
    for sym_key, grp in sym_groups.items():
        if len(grp) < 2:
            continue
        # Evitar repetir grupos ya cubiertos completamente por el mismo ID EPL
        if all(g["file_path"] in already_grouped_paths for g in grp):
            continue

        # Distinguir traducciones distintas o volúmenes distintos para advertirlo
        translators = {
            _strip_tags_canonical(m.group(1))
            for g in grp
            for m in [TRANSLATOR_RE.search(g["file_name"])]
            if m
        }
        volumes = {
            m.group(1).lower()
            for g in grp
            for m in [VOLUME_RE.search(g["file_name"])]
            if m
        }
        if len(volumes) > 1:
            # Son volúmenes distintos (ej. Vol. 1 vs Vol. 2) -> no son duplicados
            continue

        note = "posibles traducciones distintas" if len(translators) > 1 else "misma obra"
        work_dupe_groups.append({
            "type": "OBRA_SIMETRICA",
            "key": f"{sym_key[0]} | {sym_key[1]}",
            "count": len(grp),
            "note": note,
            "files": [g["file_path"] for g in grp],
        })
        for g in grp:
            _add_issue(g, "LIB-008", f"Posible obra duplicada ({note}, {len(grp)} archivos en grupo).")

    # ---------------------------------------------------------
    # 5. DUPLICADOS POR HUELLA DE CONTENIDO REAL (LIB-009)
    # ---------------------------------------------------------
    fp_groups: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for b in books:
        fp = (b.get("meta") or {}).get("content_fingerprint", "")
        if fp:
            fp_groups[fp].append(b)

    content_dupe_groups: List[Dict[str, Any]] = []
    exact_pairs = {tuple(sorted(g["files"])) for g in exact_dupe_groups}
    for fp, grp in fp_groups.items():
        if len(grp) < 2:
            continue
        if tuple(sorted(g["file_path"] for g in grp)) in exact_pairs:
            continue
        content_dupe_groups.append({
            "type": "CONTENIDO_TEXTO",
            "key": fp[:16],
            "count": len(grp),
            "note": "mismo texto interior (posible título/autor distinto)",
            "files": [g["file_path"] for g in grp],
        })
        for g in grp:
            _add_issue(g, "LIB-009", f"Mismo texto interior que otros {len(grp) - 1} libro(s) (huella:{fp[:10]}).")

    # ---------------------------------------------------------
    # 6. VARIANTES DE AUTOR Y ETIQUETAS BASURA (LIB-010)
    # ---------------------------------------------------------
    dirty_tag_re = re.compile(
        r"\(\s*Spanish\s+Edition\s*\)|\[\s*FondoCulturaEcon[oó]mica\s*\]|\(\s*compressed\s*\)|\(\s*Edici[oó]n\s+en\s+espa[nñ]ol\s*\)",
        re.IGNORECASE,
    )
    author_variants_map: Dict[str, Dict[str, List[Dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for b in books:
        fname = b.get("file_name") or ""
        if dirty_tag_re.search(fname):
            _add_issue(b, "LIB-010", "Etiqueta editorial basura en nombre de archivo (ej. (Spanish Edition), [FondoCulturaEconómica]).")
        if " - " in fname:
            left = fname.split(" - ", 1)[0].strip()
            auth = re.sub(r"^(?:[\[\(][^\]\)]+[\]\)]\s*)+", "", left).strip()
            if auth and len(auth) >= 3:
                akey = re.sub(
                    r"[^a-z]",
                    "",
                    unicodedata.normalize("NFKD", auth).encode("ascii", "ignore").decode("ascii").lower(),
                )
                if akey:
                    author_variants_map[akey][auth].append(b)

    for akey, variants_dict in author_variants_map.items():
        if len(variants_dict) <= 1:
            continue
        # Elegir variante mayoritaria (o 'VV.AA.') como referencia para señalar las minoritarias
        canon = "VV.AA." if "VV.AA." in variants_dict else max(variants_dict.items(), key=lambda kv: (len(kv[1]), sum(1 for c in kv[0] if c.isalpha() and ord(c) > 127)))[0]
        for v_name, v_books in variants_dict.items():
            if v_name != canon:
                for b in v_books:
                    _add_issue(b, "LIB-010", f"Variante de autor '{v_name}' (unificar con '{canon}').")

    return {
        "exact_duplicate_groups": exact_dupe_groups,
        "work_duplicate_groups": work_dupe_groups + content_dupe_groups,
    }
