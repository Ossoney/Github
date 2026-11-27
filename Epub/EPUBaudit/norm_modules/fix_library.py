"""
Normalizador Nivel 4 (Renombrado Inteligente ePubLibre v2 y Deduplicación Segura).
Preset por defecto: 'epublibre_full':
    Apellido, Nombre - [Saga NN] Título [ID] (rX.Y).epub
    VV.AA. - [Saga NN] Título [ID] (rX.Y).epub
También soporta preset 'clean' ('Apellido, Nombre - Título.epub').

Corrige todos los fallos históricos de renombrado detectados en los logs reales:
  - Preserva 2 apellidos hispanos (Calvo Poyato, José) y partículas (del Valle-Inclán, Le Guin)
  - Formatea correctamente coautores (Barker, J. D. & Patterson, James)
  - Unifica AA. VV., Varios, Vv. Aa. -> VV.AA.
  - Conserva guiones intra-palabra (Brewer-Giorgio, Entre-lugares)
  - Elimina signos '¿'/'¡' huérfanos en Windows (al suprimir '?')
  - Deduplica etiquetas entre paréntesis como (trad. X) (trad. X)
  - Restaura tildes/ñ desde OPF y recorta rutas > 250 caracteres en Windows
"""

import re
import shutil
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from audit_modules.library_checks import _parse_rev_tuple, run_library_checks
from .fix_metadata import (
    format_authors_file_as,
    is_collective_author,
    parse_filename_components,
)
from .safe_io import backup_original_once

WINDOWS_ILLEGAL_RE = re.compile(r'[\\/:*?"<>|]')


def _sanitize_windows_segment(text: str, preserve_initial_dot: bool = False) -> str:
    """
    Limpia caracteres ilegales de Windows preservando guiones intra-palabra, tildes y ñ,
    y eliminando signos '¿'/'¡' huérfanos si su pareja de cierre desaparece.
    Si preserve_initial_dot=True (segmento autor, siempre seguido de ' - '), conserva
    puntos de iniciales y abreviaturas ('Clifford D.', 'J. R. R.', 'Jr.', 'VV.AA.').
    """
    if not text:
        return ""
    s = text
    # Si contiene '?' (ilegal en Windows), eliminar también el '¿' de apertura para no dejarlo huérfano
    if "?" in s or ("¿" in s and "?" not in s):
        s = s.replace("¿", "").replace("?", "")
    if "¡" in s and "!" not in s:
        s = s.replace("¡", "")
    # Reemplazar separadores ilegales de Windows por espacio
    s = WINDOWS_ILLEGAL_RE.sub(" ", s)
    # Normalizar guiones rodeados de espacios múltiples y espacios repetidos
    s = re.sub(r"\s+", " ", s).strip()
    if preserve_initial_dot:
        s = s.rstrip(", ")
        if s.endswith(".") and not re.search(r"(?:\b[A-ZÁÉÍÓÚÑ]|(?:Jr|Sr|AA))\.$", s):
            s = s.rstrip(". ")
    else:
        # Windows no permite punto o espacio al final; tampoco dejar comas colgantes
        s = s.rstrip(",. ")
    return s


def _deduplicate_paren_tags(title: str) -> str:
    """Elimina etiquetas entre paréntesis duplicadas (ej. '(trad. X) (trad. X)')."""
    seen = set()

    def _repl(m: re.Match) -> str:
        inner = m.group(1).strip()
        key = re.sub(
            r"[^a-z0-9]",
            "",
            unicodedata.normalize("NFKD", inner).encode("ascii", "ignore").decode("ascii").lower(),
        )
        if not key:
            return m.group(0)
        if key in seen:
            return ""
        seen.add(key)
        return m.group(0)

    out = re.sub(r"\(([^)]{2,})\)", _repl, title)
    return re.sub(r"\s{2,}", " ", out).strip()


def build_normalized_filename(
    file_path: Path,
    meta: Dict[str, Any],
    config: Dict[str, Any],
) -> Optional[str]:
    """
    Construye el nombre de archivo normalizado a partir de los metadatos OPF (ya saneados en L2)
    y la información ePubLibre extraída del nombre original.
    """
    norm_cfg = config.get("normalizer", {})
    preset = norm_cfg.get("filename_preset", "epublibre_full")
    preserve_dev = bool(norm_cfg.get("preserve_device_suffix", True))
    max_path_len = int(config.get("max_windows_path_len", 255))

    fn_info = parse_filename_components(file_path)

    # 1. Autor en formato Apellido(s), Nombre (o VV.AA.)
    authors = meta.get("authors") or []
    opf_file_as = (meta.get("file_as") or "").strip()
    if authors:
        if len(authors) == 1 and is_collective_author(authors[0]):
            author_str = "VV.AA."
        elif opf_file_as and len(authors) == 1 and ("," in opf_file_as or opf_file_as == "VV.AA."):
            author_str = opf_file_as
        else:
            author_str = format_authors_file_as(authors, fn_info["author_raw"])
    elif fn_info["author_raw"]:
        author_str = (
            "VV.AA."
            if is_collective_author(fn_info["author_raw"])
            else format_authors_file_as([fn_info["author_raw"]], fn_info["author_raw"])
        )
    else:
        return None

    # 2. Título limpio
    title_raw = (meta.get("title") or fn_info["title_raw"] or "").strip()
    if not title_raw:
        return None

    # Limpiar posible saga duplicada dentro del título si ya la pondremos en [Saga NN]
    series_name = (meta.get("series") or fn_info["series_name"] or "").strip()
    series_index = str(meta.get("series_index") or fn_info["series_index"] or "").strip()
    if series_name:
        title_raw = re.sub(
            rf"^\s*[\[\(]\s*{re.escape(series_name)}\s+{re.escape(series_index)}\s*[\]\)]\s*",
            "",
            title_raw,
            flags=re.I,
        ).strip()

    author_clean = _sanitize_windows_segment(author_str, preserve_initial_dot=True)
    # Conservar el punto final de "VV.AA."
    if is_collective_author(author_str):
        author_clean = "VV.AA."

    title_clean = _sanitize_windows_segment(_deduplicate_paren_tags(title_raw))
    if not author_clean or not title_clean:
        return None

    # 3. Ensamblar según preset
    epl_id = (meta.get("epl_id") or fn_info["epl_id"] or "").strip()
    epl_rev = (meta.get("epl_rev") or fn_info["epl_rev"] or "").strip()
    dev_suffix = fn_info["device_suffix"] if preserve_dev else ""

    if preset == "epublibre_full":
        series_tag = ""
        if series_name:
            s_clean = _sanitize_windows_segment(series_name)
            idx_fmt = series_index.strip()
            # Convertir floats enteros de Calibre ('1.0' -> '01', '12.0' -> '12') preservando medios ('7.5')
            if re.fullmatch(r"\d+\.0+", idx_fmt):
                idx_fmt = idx_fmt.split(".", 1)[0]
            if idx_fmt.isdigit() and len(idx_fmt) == 1:
                idx_fmt = f"0{idx_fmt}"
            series_tag = f"[{s_clean} {idx_fmt}] " if idx_fmt else f"[{s_clean}] "

        tail_parts = []
        if epl_id:
            tail_parts.append(f"[{epl_id}]")
        if epl_rev:
            tail_parts.append(f"({_sanitize_windows_segment(epl_rev)})")
        tail_str = (" " + " ".join(tail_parts)) if tail_parts else ""
        stem = f"{author_clean} - {series_tag}{title_clean}{tail_str}{dev_suffix}"
    else:
        stem = f"{author_clean} - {title_clean}{dev_suffix}"

    # 4. Control estricto de longitud de ruta Windows (LIB-005)
    parent_len = len(str(file_path.parent)) + 1
    max_name_len = max(60, max_path_len - parent_len - 5)  # 5 = '.epub'
    if len(stem) > max_name_len:
        # Recortar preservando autor + sufijo/ID si cabe
        suffix_keep = ""
        if preset == "epublibre_full":
            parts_keep = []
            if epl_id:
                parts_keep.append(f"[{epl_id}]")
            if epl_rev:
                parts_keep.append(f"({_sanitize_windows_segment(epl_rev)})")
            suffix_keep = (" " + " ".join(parts_keep) if parts_keep else "") + dev_suffix
        avail = max(25, max_name_len - len(suffix_keep))
        stem = stem[:avail].rstrip(" .-") + suffix_keep

    return stem + ".epub"


def apply_level4_library_normalization(
    books_post: List[Dict[str, Any]],
    library_root: Path,
    config: Dict[str, Any],
    mode: str = "in_place",
    out_dir: Optional[Path] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """
    Aplica el Nivel 4 sobre los archivos ya normalizados:
      1. Renombrado inteligente según preset (por defecto 'epublibre_full').
      2. Deduplicación segura (mueve a POSIBLES_DUPLICADOS/ duplicados exactos SHA-256
         y revisiones obsoletas del mismo ID ePubLibre; jamás borra nada).
    """
    norm_cfg = config.get("normalizer", {})
    backup_dir_name = norm_cfg.get("backup_dir_name", "ORIGINAL")
    dupes_dir_name = norm_cfg.get("dupes_dir_name", "POSIBLES_DUPLICADOS")
    do_dedupe = bool(norm_cfg.get("deduplicate_exact_and_epl", True))

    effective_root = out_dir.resolve() if (mode == "mirror" and out_dir) else library_root.resolve()
    dupes_dir = effective_root / dupes_dir_name

    renamed_entries: List[Dict[str, str]] = []
    dupes_moved: List[Dict[str, str]] = []

    # 1. Renombrado
    for book in books_post:
        if book.get("status") == "SKIPPED_DRM":
            continue
        cur_path = Path(book["final_path"])
        if not dry_run and not cur_path.exists():
            continue

        new_name = build_normalized_filename(cur_path, book.get("meta", {}), config)
        if not new_name or new_name == cur_path.name:
            continue

        target_path = cur_path.parent / new_name
        # Evitar colisión silenciosa si ya existe otro libro con exactamente ese nombre
        if not dry_run and target_path.exists() and target_path.resolve() != cur_path.resolve():
            continue

        renamed_entries.append({
            "from": str(cur_path),
            "to": str(target_path),
            "from_name": cur_path.name,
            "to_name": new_name,
        })

        if not dry_run:
            if mode == "in_place":
                # Respaldar original antes de renombrar si todavía no tenía backup en ORIGINAL/
                backup_original_once(Path(book["original_path"]), library_root, backup_dir_name)
            cur_path.rename(target_path)
            book["final_path"] = str(target_path)
            book["file_path"] = str(target_path)
            book["file_name"] = target_path.name
            book["changes"].append(f"LIB-001..004: Renombrado -> '{new_name}'")
        else:
            book["planned_final_path"] = str(target_path)
            book["changes"].append(f"[SIM] LIB-001..004: Renombraría -> '{new_name}'")

    # 2. Deduplicación segura (solo exactos SHA-256 y revisiones obsoletas del mismo ID EPL)
    if do_dedupe:
        audit_like = [
            {
                "file_path": b["final_path"],
                "file_name": Path(b["final_path"]).name,
                "size_bytes": b.get("size_bytes", 0),
                "issues": [],
                "meta": b.get("meta", {}),
            }
            for b in books_post
            if dry_run or Path(b["final_path"]).exists()
        ]
        dupes_info = run_library_checks(audit_like, config)
        moved_set = set()

        # 2a. Exactos SHA-256 -> conservar primero, mover resto a POSIBLES_DUPLICADOS/
        for grp in dupes_info.get("exact_duplicate_groups", []):
            files = sorted(grp["files"], key=lambda s: (len(s), s.lower()))
            keeper = files[0]
            for loser in files[1:]:
                if loser in moved_set:
                    continue
                moved_set.add(loser)
                dest = dupes_dir / Path(loser).name
                dupes_moved.append({
                    "reason": f"Duplicado binario exacto de {Path(keeper).name}",
                    "original_path": loser,
                    "moved_to": str(dest),
                })
                if not dry_run and Path(loser).exists():
                    dupes_dir.mkdir(parents=True, exist_ok=True)
                    if dest.exists():
                        dest = dupes_dir / f"{dest.stem}_dup{dest.suffix}"
                    shutil.move(loser, str(dest))

        # 2b. Mismo ID ePubLibre -> conservar revisión más alta, mover anteriores
        for grp in dupes_info.get("work_duplicate_groups", []):
            if grp.get("type") != "EPUBLIBRE_ID":
                continue
            files = grp["files"]
            revs = grp.get("revisions", [])
            paired = sorted(
                zip(files, revs),
                key=lambda x: _parse_rev_tuple(x[1]),
                reverse=True,
            )
            keeper_file, keeper_rev = paired[0]
            for loser_file, loser_rev in paired[1:]:
                if loser_file in moved_set:
                    continue
                moved_set.add(loser_file)
                dest = dupes_dir / Path(loser_file).name
                dupes_moved.append({
                    "reason": f"Revisión anterior {grp['key']} ({loser_rev} < {keeper_rev})",
                    "original_path": loser_file,
                    "moved_to": str(dest),
                })
                if not dry_run and Path(loser_file).exists():
                    dupes_dir.mkdir(parents=True, exist_ok=True)
                    if dest.exists():
                        dest = dupes_dir / f"{dest.stem}_oldrev{dest.suffix}"
                    shutil.move(loser_file, str(dest))

    return {
        "renamed": renamed_entries,
        "duplicates_moved": dupes_moved,
    }
