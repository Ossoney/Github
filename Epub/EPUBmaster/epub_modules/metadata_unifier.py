"""
Módulo Unificador de Metadatos Internos OPF (Géneros, Series, file-as, Idioma y Fechas)
para EPUBmaster.

Unifica en content.opf sin modificar el texto del libro:
  1. Géneros (<dc:subject>):
     - Mapeo canónico hacia la taxonomía ePubLibre (p. ej. 'Ciencia Ficción', 'Ciencia-Ficción',
       'Ci-Fi', 'Sci-Fi' -> 'Ciencia ficción'; 'Policíaco'/'Policíaca' -> 'Policial';
       'Thriller'/'Suspense' -> 'Intriga'; etiquetas en inglés -> español; elimina basura 'spanish').
     - Unificación por consenso mayoritario para cualquier otra variante de tildes/mayúsculas.
     - Deduplicación manteniendo orden.
  2. Series (calibre:series / EPUB 3 belongs-to-collection):
     - Agrupa variantes de la misma serie (guiones/dos puntos/tildes/mayúsculas) y aplica la
       forma canónica mayoritaria con mejor ortografía.
  3. Higiene OPF complementaria:
     - Rellena opf:file-as faltante en <dc:creator> a partir de 'Apellido, Nombre'.
     - Elimina fechas basura (0101-*, 0000-*, 9999-*, 101-*).
     - Corrige <dc:language> cuando no es 'es' pero el texto real verificado es español.
"""

import html
import os
import re
import shutil
import sqlite3
import time
import unicodedata
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, Union

from .audit_bridge import detect_real_epub_language
from .catalog import CATALOG_DB_NAME
from .utils import (
    find_epub_files,
    load_config,
    logger,
    print_progress,
    safe_replace,
)

# Mapa canónico normalizado (clave ASCII minúsculas sin puntuación) -> etiqueta ePubLibre limpia
GENRE_CANONICAL_MAP: Dict[str, str] = {
    "cienciaficcion": "Ciencia ficción",
    "cifi": "Ciencia ficción",
    "scifi": "Ciencia ficción",
    "sciencefiction": "Ciencia ficción",
    "ficcioncientifica": "Ciencia ficción",
    "policiaco": "Policial",
    "policiaca": "Policial",
    "novelapolicial": "Policial",
    "novelapoliciaca": "Policial",
    "mysterydetective": "Policial",
    "mystery": "Policial",
    "detective": "Policial",
    "thriller": "Intriga",
    "suspense": "Intriga",
    "fantasia": "Fantástico",
    "fantastico": "Fantástico",
    "fantasy": "Fantástico",
    "romantico": "Romántico",
    "romantica": "Romántico",
    "romance": "Romántico",
    "historico": "Histórico",
    "novelahistorica": "Histórico",
    "history": "Historia",
    "divulgacion": "Divulgación",
    "noficcion": "No ficción",
    "nonfiction": "No ficción",
    "biographyautobiography": "Biografía",
    "biography": "Biografía",
    "biografia": "Biografía",
    "medical": "Medicina",
    "medicina": "Medicina",
    "religion": "Religión",
    "philosophy": "Filosofía",
    "filosofia": "Filosofía",
    "poetry": "Poesía",
    "poesia": "Poesía",
    "psychology": "Psicología",
    "psicologia": "Psicología",
    "horror": "Terror",
    "terror": "Terror",
    "infantlyjuvenil": "Infantil y juvenil",
    "infantilyjuvenil": "Infantil y juvenil",
    "novelacontemporanea": "Novela contemporánea",
    "narrativa": "Narrativa",
    "hermeneutics": "Hermenéutica",
    "politicalideologies": "Ciencias políticas",
}

JUNK_SUBJECT_KEYS: Set[str] = {
    "spanish", "espanol", "epublibre", "ebook", "singenero", "general", "fiction", "novel",
}

BAD_DATE_RE = re.compile(r"^(?:0000|0101|9999|101)-")
DOUBLE_ENTITY_RE = re.compile(r"&(?:amp|quot|apos|lt|gt|nbsp|#\d+|#x[0-9a-fA-F]+);")
HTML_TAG_STRIP_RE = re.compile(r"<[^>]+>")
COLLECTIVE_META_RE = re.compile(
    r"^(?:aa\.?\s*vv\.?|vv\.?\s*aa\.?|vv\.,?\s*aa\.?|aa\.,?\s*vv\.?|"
    r"varios(?:\s+autores)?|autores\s+varios|various(?:\s+authors)?|colectivo)$",
    re.IGNORECASE,
)


def _norm_key(text: str) -> str:
    if not text:
        return ""
    s = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]", "", s)


def _clean_tag_edges(tag: str) -> str:
    return re.sub(r"\s+", " ", tag.strip().strip("[]().,;:")).strip()


def _pick_best_variant(counts: Counter, prefer_hyphen: bool = False) -> str:
    """Elige la grafía canónica más limpia entre variantes con la misma clave normalizada."""
    max_cnt = max(counts.values()) if counts else 1

    def _score(item: Tuple[str, int]) -> Tuple[Any, ...]:
        val, cnt = item
        alpha = [c for c in val if c.isalpha()]
        all_caps_or_low = int(len(alpha) >= 4 and (val.isupper() or val.islower()))
        starts_bad_caps = int(bool(re.match(r"^[A-ZÁÉÍÓÚÑ]{2,}\s+[a-záéíóúñ]", val)))  # ej. 'EL séptimo'
        has_edge_junk = int(val != _clean_tag_edges(val))
        accents = sum(1 for c in val if c.isalpha() and ord(c) > 127)
        hyphen_bonus = int(prefer_hyphen and " - " in val)
        strong_maj = int(cnt == max_cnt and cnt >= 5 and all_caps_or_low == 0 and has_edge_junk == 0)
        return (
            -has_edge_junk,
            -all_caps_or_low,
            -starts_bad_caps,
            1 if accents > 0 else 0,
            strong_maj,
            hyphen_bonus,
            cnt,
            len(val),
        )

    return max(counts.items(), key=_score)[0]


def _author_to_file_as(author_name: str, filename: str = "") -> str:
    """Obtiene 'Apellido, Nombre' desde el nombre de archivo o invirtiendo 'Nombre Apellido'."""
    if filename and " - " in filename:
        left = filename.split(" - ", 1)[0].strip()
        if left and ("," in left or left == "VV.AA."):
            return left
    clean = re.sub(r"\s+", " ", (author_name or "").strip())
    if not clean:
        return ""
    if clean.upper() in ("VV.AA.", "VARIOS AUTORES", "VVAA"):
        return "VV.AA."
    if "," in clean or "&" in clean:
        return clean
    parts = clean.split()
    if len(parts) == 2:
        return f"{parts[1]}, {parts[0]}"
    if len(parts) >= 3:
        return f"{parts[-1]}, {' '.join(parts[:-1])}"
    return clean


def _patch_opf_bytes(
    opf_bytes: bytes,
    filename: str,
    subject_map: Dict[str, str],
    series_map: Dict[str, str],
    fix_file_as: bool = True,
    fix_bad_dates: bool = True,
    forced_lang: Optional[str] = None,
) -> Tuple[bytes, List[str]]:
    """
    Aplica las mejoras de metadatos directamente sobre el XML del OPF preservando estructura
    y namespaces originales mediante sustituciones quirúrgicas y seguras.
    """
    try:
        opf_text = opf_bytes.decode("utf-8")
    except UnicodeDecodeError:
        opf_text = opf_bytes.decode("latin-1", errors="replace")

    orig_text = opf_text
    changes: List[str] = []

    # 1. Unificar y deduplicar <dc:subject>
    seen_subj_keys: Set[str] = set()
    subj_changed = False

    def _replace_subject(m: re.Match) -> str:
        nonlocal subj_changed
        open_tag, inner, close_tag = m.group(1), m.group(2), m.group(3)
        raw = inner.strip()
        if not raw:
            subj_changed = True
            return ""
        cleaned = _clean_tag_edges(raw)
        k = _norm_key(cleaned)
        if not k or k in JUNK_SUBJECT_KEYS:
            subj_changed = True
            return ""
        canon = GENRE_CANONICAL_MAP.get(k) or subject_map.get(k) or cleaned
        ck = _norm_key(canon)
        if ck in seen_subj_keys:
            subj_changed = True
            return ""
        seen_subj_keys.add(ck)
        if canon != raw:
            subj_changed = True
            return f"{open_tag}{canon}{close_tag}"
        return m.group(0)

    opf_text = re.sub(
        r"(<(?:[a-zA-Z0-9_-]+:)?subject\b[^>]*>)(.*?)(</(?:[a-zA-Z0-9_-]+:)?subject>)",
        _replace_subject,
        opf_text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if subj_changed:
        changes.append("géneros unificados")

    # 2. Unificar serie en <meta name="calibre:series" content="..."> y EPUB 3 belongs-to-collection
    series_changed = False

    def _replace_calibre_series(m: re.Match) -> str:
        nonlocal series_changed
        full = m.group(0)
        cm = re.search(r'(\bcontent\s*=\s*["\'])([^"\']*)(["\'])', full, re.IGNORECASE)
        if not cm:
            return full
        raw_ser = cm.group(2).strip()
        k = _norm_key(raw_ser)
        canon_ser = series_map.get(k)
        if canon_ser and canon_ser != raw_ser:
            series_changed = True
            return full[:cm.start(2)] + canon_ser + full[cm.end(2):]
        return full

    opf_text = re.sub(
        r'<meta\b[^>]*\bname\s*=\s*["\']calibre:series["\'][^>]*/?>',
        _replace_calibre_series,
        opf_text,
        flags=re.IGNORECASE,
    )

    def _replace_epub3_series(m: re.Match) -> str:
        nonlocal series_changed
        open_t, raw_ser, close_t = m.group(1), m.group(2).strip(), m.group(3)
        k = _norm_key(raw_ser)
        canon_ser = series_map.get(k)
        if canon_ser and canon_ser != raw_ser:
            series_changed = True
            return f"{open_t}{canon_ser}{close_t}"
        return m.group(0)

    opf_text = re.sub(
        r'(<meta\b[^>]*\bproperty\s*=\s*["\']belongs-to-collection["\'][^>]*>)(.*?)(</meta>)',
        _replace_epub3_series,
        opf_text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if series_changed:
        changes.append("serie unificada")

    # 3. Rellenar opf:file-as ausente en <dc:creator> (solo si el OPF declara xmlns:opf)
    if fix_file_as and "xmlns:opf=" in opf_text:
        file_as_added = False

        def _add_file_as(m: re.Match) -> str:
            nonlocal file_as_added
            open_t, inner, close_t = m.group(1), m.group(2), m.group(3)
            if "file-as=" in open_t.lower():
                return m.group(0)
            fa = _author_to_file_as(inner.strip(), filename=filename)
            if not fa:
                return m.group(0)
            fa_esc = fa.replace("&", "&amp;").replace('"', "&quot;")
            file_as_added = True
            return f'{open_t[:-1]} opf:file-as="{fa_esc}">{inner}{close_t}'

        opf_text = re.sub(
            r"(<(?:[a-zA-Z0-9_-]+:)?creator\b[^>]*>)(.*?)(</(?:[a-zA-Z0-9_-]+:)?creator>)",
            _add_file_as,
            opf_text,
            count=1,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if file_as_added:
            changes.append("opf:file-as añadido")

    # 3b. Unificar cualquier variante colectiva ('AA. VV.', 'Varios autores', etc.) a 'VV.AA.' en creator y file-as
    vvaa_fixed = False

    def _fix_vvaa_file_as(m: re.Match) -> str:
        nonlocal vvaa_fixed
        val = m.group(2).strip()
        if val != "VV.AA." and COLLECTIVE_META_RE.match(val):
            vvaa_fixed = True
            return f"{m.group(1)}VV.AA.{m.group(3)}"
        return m.group(0)

    opf_text = re.sub(
        r'(\b(?:opf:)?file-as\s*=\s*["\'])([^"\']*)(["\'])',
        _fix_vvaa_file_as,
        opf_text,
        flags=re.IGNORECASE,
    )

    def _fix_vvaa_creator(m: re.Match) -> str:
        nonlocal vvaa_fixed
        val = m.group(2).strip()
        if val != "VV.AA." and COLLECTIVE_META_RE.match(val):
            vvaa_fixed = True
            return f"{m.group(1)}VV.AA.{m.group(3)}"
        return m.group(0)

    opf_text = re.sub(
        r"(<(?:[a-zA-Z0-9_-]+:)?creator\b[^>]*>)(.*?)(</(?:[a-zA-Z0-9_-]+:)?creator>)",
        _fix_vvaa_creator,
        opf_text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if vvaa_fixed:
        changes.append("autor colectivo -> VV.AA.")

    # 3c. Decodificar entidades HTML doblemente escapadas en <dc:description> (&quot;, &amp;amp;, &#243;, etc.)
    desc_cleaned = False

    def _clean_description(m: re.Match) -> str:
        nonlocal desc_cleaned
        open_t, raw_inner, close_t = m.group(1), m.group(2), m.group(3)
        if not DOUBLE_ENTITY_RE.search(raw_inner):
            return m.group(0)
        # Decodificar hasta 2 niveles (ej. &amp;quot; -> &quot; -> ")
        un1 = html.unescape(raw_inner)
        un2 = html.unescape(un1)
        plain = HTML_TAG_STRIP_RE.sub(" ", un2)
        plain = re.sub(r"\s+", " ", plain).strip()
        if not plain:
            return m.group(0)
        re_esc = html.escape(plain, quote=False)
        if re_esc != raw_inner.strip():
            desc_cleaned = True
            return f"{open_t}{re_esc}{close_t}"
        return m.group(0)

    opf_text = re.sub(
        r"(<(?:[a-zA-Z0-9_-]+:)?description\b[^>]*>)(.*?)(</(?:[a-zA-Z0-9_-]+:)?description>)",
        _clean_description,
        opf_text,
        count=1,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if desc_cleaned:
        changes.append("sinopsis limpia (entidades HTML)")

    # 4. Limpiar fechas basura (0101-*, 0000-*, 9999-*, 101-*)
    if fix_bad_dates:
        date_removed = False

        def _check_date(m: re.Match) -> str:
            nonlocal date_removed
            if BAD_DATE_RE.match(m.group(2).strip()):
                date_removed = True
                return ""
            return m.group(0)

        opf_text = re.sub(
            r"\s*(<(?:[a-zA-Z0-9_-]+:)?date\b[^>]*>)(.*?)(</(?:[a-zA-Z0-9_-]+:)?date>)",
            _check_date,
            opf_text,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if date_removed:
            changes.append("fecha basura eliminada")

    # 5. Corregir <dc:language> si se verificó español real
    if forced_lang:
        lang_fixed = False

        def _fix_lang(m: re.Match) -> str:
            nonlocal lang_fixed
            if m.group(2).strip().lower() != forced_lang.lower():
                lang_fixed = True
                return f"{m.group(1)}{forced_lang}{m.group(3)}"
            return m.group(0)

        opf_text = re.sub(
            r"(<(?:[a-zA-Z0-9_-]+:)?language\b[^>]*>)(.*?)(</(?:[a-zA-Z0-9_-]+:)?language>)",
            _fix_lang,
            opf_text,
            count=1,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if lang_fixed:
            changes.append(f"idioma -> {forced_lang}")

    if opf_text == orig_text:
        return opf_bytes, []

    # Validar XML bien formado antes de devolver cambios
    try:
        ET.fromstring(opf_text.encode("utf-8"))
    except ET.ParseError:
        return opf_bytes, []

    return opf_text.encode("utf-8"), changes


def _update_single_epub_opf(
    epub_path: Path,
    subject_map: Dict[str, str],
    series_map: Dict[str, str],
    fix_file_as: bool = True,
    fix_bad_dates: bool = True,
    check_lang: bool = False,
    root_dir: Optional[Path] = None,
    backup_originals: bool = False,
    dry_run: bool = False,
) -> Tuple[str, str, List[str], Optional[str]]:
    """Actualiza únicamente el content.opf de un EPUB de forma atómica preservando el resto intacto."""
    forced_lang = None
    if check_lang:
        real_lang = detect_real_epub_language(epub_path)
        if real_lang and real_lang.lower().startswith("es"):
            forced_lang = "es"

    tmp_path = epub_path.with_suffix(".mopt")
    try:
        with zipfile.ZipFile(epub_path, "r") as zin:
            names = zin.namelist()
            names_low = {n.lower(): n for n in names}
            if "meta-inf/rights.xml" in names_low:
                return ("skip", epub_path.name, [], None)

            opf_rel = None
            try:
                croot = ET.fromstring(zin.read("META-INF/container.xml"))
                for el in croot.iter():
                    if el.tag.endswith("rootfile"):
                        opf_rel = el.attrib.get("full-path")
                        if opf_rel:
                            break
            except Exception:
                pass
            if not opf_rel:
                for n in names:
                    if n.lower().endswith(".opf"):
                        opf_rel = n
                        break
            if not opf_rel or opf_rel not in names:
                return ("skip", epub_path.name, [], None)

            old_opf = zin.read(opf_rel)
            new_opf, changes = _patch_opf_bytes(
                old_opf,
                filename=epub_path.name,
                subject_map=subject_map,
                series_map=series_map,
                fix_file_as=fix_file_as,
                fix_bad_dates=fix_bad_dates,
                forced_lang=forced_lang,
            )
            if not changes:
                return ("skip", epub_path.name, [], None)

            if dry_run:
                return ("ok", epub_path.name, changes, None)

            with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as zout:
                if "mimetype" in names:
                    zout.writestr("mimetype", zin.read("mimetype"), compress_type=zipfile.ZIP_STORED)
                for item in zin.infolist():
                    if item.filename == "mimetype":
                        continue
                    if item.filename == opf_rel:
                        zout.writestr(item.filename, new_opf, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
                    else:
                        zout.writestr(item, zin.read(item))

        if backup_originals and root_dir:
            try:
                rel_b = epub_path.resolve().relative_to(root_dir.resolve())
                b_dest = root_dir / "ORIGINAL" / rel_b
                if not b_dest.exists():
                    b_dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(str(epub_path), str(b_dest))
            except Exception:
                pass

        safe_replace(tmp_path, epub_path)
        return ("ok", epub_path.name, changes, None)
    except Exception as e:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except Exception:
                pass
        return ("err", epub_path.name, [], str(e))


class MetadataUnifierModule:
    """Planifica y aplica unificación de géneros, series, file-as, fechas e idiomas OPF."""

    def build_maps_from_catalog(self, folder: Path) -> Optional[Tuple[Dict[str, str], Dict[str, str], List[Tuple[Path, bool]]]]:
        """
        Si existe catalogo_biblioteca.sqlite actualizado, calcula los mapas canónicos y la lista
        exacta de archivos a modificar en <2 segundos sin abrir 76.000 ZIPs.
        """
        db_file = folder / CATALOG_DB_NAME
        if not db_file.is_file():
            return None
        conn = sqlite3.connect(str(db_file))
        try:
            rows = conn.execute(
                "SELECT rel_path, subjects, series, author, sort_author, pub_date, language, description FROM books"
            ).fetchall()
        except Exception:
            conn.close()
            return None
        conn.close()

        subj_groups: Dict[str, Counter] = defaultdict(Counter)
        ser_groups: Dict[str, Counter] = defaultdict(Counter)
        for _, subjs, ser, _, _, _, _, _ in rows:
            if subjs:
                for t in [x.strip() for x in subjs.split(",") if x.strip()]:
                    k = _norm_key(_clean_tag_edges(t))
                    if k and k not in JUNK_SUBJECT_KEYS:
                        subj_groups[k][t] += 1
            if ser:
                k = _norm_key(ser)
                if k:
                    ser_groups[k][ser] += 1

        subject_map: Dict[str, str] = {}
        for k, cnts in subj_groups.items():
            if k in GENRE_CANONICAL_MAP:
                subject_map[k] = GENRE_CANONICAL_MAP[k]
            elif len(cnts) > 1:
                subject_map[k] = _pick_best_variant(cnts, prefer_hyphen=False)

        series_map: Dict[str, str] = {}
        for k, cnts in ser_groups.items():
            if len(cnts) > 1:
                series_map[k] = _pick_best_variant(cnts, prefer_hyphen=True)

        candidates: List[Tuple[Path, bool]] = []
        for rel_path, subjs, ser, auth, sort_auth, pub_date, lang, desc in rows:
            needs = False
            check_lang = False
            if desc and DOUBLE_ENTITY_RE.search(desc):
                needs = True
            if (auth and auth.strip() != "VV.AA." and COLLECTIVE_META_RE.match(auth.strip())) or (
                sort_auth and sort_auth.strip() != "VV.AA." and COLLECTIVE_META_RE.match(sort_auth.strip())
            ):
                needs = True
            if subjs:
                seen_k: Set[str] = set()
                for t in [x.strip() for x in subjs.split(",") if x.strip()]:
                    cl = _clean_tag_edges(t)
                    k = _norm_key(cl)
                    if not k or k in JUNK_SUBJECT_KEYS:
                        needs = True
                        break
                    canon = GENRE_CANONICAL_MAP.get(k) or subject_map.get(k) or cl
                    ck = _norm_key(canon)
                    if canon != t or ck in seen_k:
                        needs = True
                        break
                    seen_k.add(ck)
            if not needs and ser:
                k = _norm_key(ser)
                if k in series_map and series_map[k] != ser:
                    needs = True
            if not needs and not sort_auth:
                needs = True
            if not needs and pub_date and BAD_DATE_RE.match(pub_date.strip()):
                needs = True
            if lang and not lang.lower().startswith(("es", "spa", "gl", "glg")):
                if not re.search(r"[\[\(]\s*(?:GL|GLG)\s*[\]\)]", rel_path, re.I):
                    needs = True
                    check_lang = True

            if needs:
                fp = folder / rel_path
                if fp.is_file():
                    candidates.append((fp, check_lang))

        return subject_map, series_map, candidates

    def run(
        self,
        folder_path: Union[str, Path],
        dry_run: bool = False,
        recursive: Optional[bool] = None,
        backup_originals: bool = False,
    ) -> Dict[str, Any]:
        t0 = time.time()
        cfg = load_config()
        is_rec = recursive if recursive is not None else cfg.get("recursive_scan", False)
        folder = Path(folder_path).resolve()

        plan = self.build_maps_from_catalog(folder)
        if plan is not None:
            subject_map, series_map, candidates = plan
        else:
            epubs = find_epub_files(folder, recursive=is_rec)
            subject_map = dict(GENRE_CANONICAL_MAP)
            series_map = {}
            candidates = [(p, False) for p in epubs]

        if not candidates:
            print("✓ Metadatos OPF (géneros, series, file-as, fechas) ya unificados.")
            return {"ok": 0, "skip": 0, "err": 0, "elapsed_s": time.time() - t0}

        total = len(candidates)
        print(f"Unificando metadatos OPF (géneros, series, file-as, fechas, idioma) en {total:,} candidatos...")

        ok = skip = err = 0
        reason_counts: Counter = Counter()
        workers = min(16, max(4, (os.cpu_count() or 4) * 2))
        done = 0

        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = [
                ex.submit(
                    _update_single_epub_opf,
                    fp,
                    subject_map,
                    series_map,
                    True,
                    True,
                    chk_lang,
                    folder,
                    backup_originals,
                    dry_run,
                )
                for fp, chk_lang in candidates
            ]
            for fut in as_completed(futs):
                done += 1
                st, fn, changes, errmsg = fut.result()
                if st == "ok":
                    ok += 1
                    for c in changes:
                        reason_counts[c] += 1
                elif st == "skip":
                    skip += 1
                else:
                    err += 1
                    logger.log(f"[MetadataUnifier] Error {fn}: {errmsg}")
                if done % 100 == 0 or done == total:
                    print_progress(done, total, prefix="Metadatos OPF:", suffix=f"ok={ok} err={err}")

        elapsed = time.time() - t0
        prefix_lbl = "[SIMULACIÓN] " if dry_run else ""
        print(
            f"✓ {prefix_lbl}Unificación OPF completada en {elapsed:.1f}s: "
            f"{ok:,} actualizados | {skip:,} sin cambios | {err:,} errores."
        )
        if reason_counts:
            for r, c in reason_counts.most_common():
                print(f"    · {r}: {c:,}")

        return {
            "ok": ok,
            "skip": skip,
            "err": err,
            "reasons": dict(reason_counts),
            "elapsed_s": elapsed,
        }
