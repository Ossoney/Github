"""
Módulo Unificador de Autores y Limpiador de Etiquetas Basura para EPUBmaster.
Detecta variantes ortográficas, de tildes, mayúsculas o puntuación del mismo autor
(ej. 'VV.AA.' vs 'VV., AA.', 'Dick, Philip K.' vs 'Dick, Philip K', 'Cortázar, Julio' vs 'Cortazar, Julio'),
elige automáticamente la forma canónica correcta, limpia etiquetas basura heredadas
('(Spanish Edition)', '[FondoCulturaEconómica]', '(compressed)') y sincroniza
nombre de archivo + metadato OPF (<dc:creator> / opf:file-as) preservando subcarpetas.
"""

import os
import re
import shutil
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from .utils import (
    EXCLUDED_DIRS,
    ask_yes_no,
    find_epub_files,
    load_config,
    logger,
    metadata_cache,
    print_progress,
    update_epub_author_metadata,
)

CARPETA_ORIGINAL = "ORIGINAL"

DIRTY_FILENAME_TAG_RE = re.compile(
    r"\s*(?:"
    r"\(\s*Spanish\s+Edition\s*\)"
    r"|\[\s*FondoCulturaEcon[oó]mica\s*\]"
    r"|\(\s*compressed\s*\)"
    r"|\(\s*Edici[oó]n\s+en\s+espa[nñ]ol\s*\)"
    r")",
    re.IGNORECASE,
)


COLLECTIVE_AUTHOR_RE = re.compile(
    r"^(?:aa\.?\s*vv\.?|vv\.?\s*aa\.?|vv\.,?\s*aa\.?|aa\.,?\s*vv\.?|"
    r"varios(?:\s+autores)?|autores\s+varios|various(?:\s+authors)?|colectivo)$",
    re.IGNORECASE,
)


def author_canonical_key(author_str: str) -> str:
    """Clave normalizada sin tildes, puntuación ni espacios para agrupar variantes del mismo autor."""
    if not author_str:
        return ""
    if COLLECTIVE_AUTHOR_RE.match(author_str.strip()):
        return "vvaa"
    norm = unicodedata.normalize("NFKD", author_str).encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z]", "", norm)


def extract_prefix_author_title(filename: str) -> Tuple[str, str, str]:
    """
    Divide un nombre de archivo EPUB en (prefijos_coleccion, autor, resto_titulo_con_ext).
    Ej: '[Saga 01] Dick, Philip K - Ubik.epub' -> ('[Saga 01] ', 'Dick, Philip K', 'Ubik.epub')
    También repara prefijos con corchete sin cerrar antes del autor:
      '[Colección (Edit) Autor, Nombre - Título.epub' -> ('[Colección (Edit)] ', 'Autor, Nombre', 'Título.epub')
    Si no tiene separador ' - ', devuelve ('', '', filename).
    """
    if " - " not in filename:
        return "", "", filename
    # Caso especial: corchete '[' abierto sin cerrar antes de '(Editorial) Autor, Nombre - Título'
    if filename.startswith("[") and "]" not in filename.split(" - ", 1)[0]:
        m_unclosed = re.match(r"^(\[[^\]\(]+\([^\)]+\))\s+(.+?)\s+-\s+(.+)$", filename)
        if m_unclosed:
            fixed_pref = m_unclosed.group(1).strip() + "] "
            return fixed_pref, m_unclosed.group(2).strip(), m_unclosed.group(3)
    # Extraer primero cualquier prefijo [Serie ...] / (Col ...) aunque contenga ' - ' en su interior
    m_pref = re.match(r"^((?:[\[\(][^\]\)]+[\]\)]\s*)+)", filename)
    prefix = m_pref.group(1) if m_pref else ""
    rest = filename[len(prefix):]
    if " - " not in rest:
        return "", "", filename
    author, right = rest.split(" - ", 1)
    return prefix, author.strip(), right


def pick_canonical_author(variants: Counter) -> str:
    """
    Elige la grafía canónica más correcta entre varias variantes del mismo autor:
      - Prioriza siempre 'VV.AA.' para obras colectivas
      - Penaliza puntuación corrupta ('VV., AA.', comas/puntos y coma colgantes, comillas tipográficas ’)
      - Premia mayúsculas/tildes reales en letras, iniciales con punto ('H. P.', 'K.') y frecuencia mayoritaria
    """
    max_cnt = max(variants.values()) if variants else 1

    def _score(item: Tuple[str, int]) -> Tuple[Any, ...]:
        name, cnt = item
        if name == "VV.AA.":
            return (10, 0, 0, 0, 0, 0, 0, cnt, len(name))

        bad_punct = int(
            name.endswith((",", ";"))
            or bool(re.search(r"[A-Za-zÁÉÍÓÚÑáéíóúñ]{2}\.,", name))
            or "  " in name
            or " ." in name
            or "’" in name
            or "‘" in name
        )
        all_caps_or_low = int(
            len([c for c in name if c.isalpha()]) >= 6
            and (name.isupper() or name.islower())
        )
        has_comma = int("," in name)
        accented_letters = sum(1 for c in name if c.isalpha() and ord(c) > 127)
        good_init = len(re.findall(r"\b[A-ZÁÉÍÓÚÑ]\.(?:\s|$)", name))
        cramped_init = len(re.findall(r"\b[A-ZÁÉÍÓÚÑ]\.[A-ZÁÉÍÓÚÑ]\.", name))
        bare_init = len(re.findall(r"\b[A-ZÁÉÍÓÚÑ](?:\s|$)", name))
        init_score = good_init - bare_init - cramped_init

        # Si hay una mayoría abrumadora (>=3x la siguiente o >=5 libros), respeta el consenso mayoritario
        # salvo que tenga puntuación rota o sea todo mayúsculas/minúsculas.
        strong_majority = int(cnt == max_cnt and cnt >= 4 and bad_punct == 0 and all_caps_or_low == 0)

        return (
            0,
            -bad_punct,
            -all_caps_or_low,
            has_comma,
            strong_majority,
            1 if accented_letters > 0 else 0,
            init_score,
            cnt,
            len(name),
        )

    return max(variants.items(), key=_score)[0]


def clean_dirty_tags_in_filename(filename: str) -> str:
    """Elimina etiquetas basura editoriales del nombre de archivo sin romper extensión .epub."""
    if not filename.lower().endswith(".epub"):
        return filename
    stem = filename[:-5]
    cleaned = DIRTY_FILENAME_TAG_RE.sub("", stem)
    # Limpiar paréntesis/corchetes truncados al final si quedaron tras quitar '(compressed)' (ej. ' (r1')
    cleaned = re.sub(r"\s+\([a-zA-Z0-9.\-_]{1,6}$", "", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" .-")
    if not cleaned:
        return filename
    return cleaned + ".epub"


def author_file_as_to_display(file_as: str) -> str:
    """Convierte 'Apellido, Nombre' -> 'Nombre Apellido' para <dc:creator> (mantiene 'VV.AA.')."""
    if file_as == "VV.AA.":
        return "VV.AA."
    if "," in file_as and "&" not in file_as:
        surn, giv = [p.strip() for p in file_as.split(",", 1)]
        if giv:
            return f"{giv} {surn}"
    return file_as


class AuthorUnifierModule:
    """Detecta y unifica variantes de autor y limpia etiquetas editoriales basura en la biblioteca."""

    def plan_changes(
        self,
        epubs: List[Path],
        clean_dirty_tags: bool = True,
        move_series_prefix: bool = True,
    ) -> Dict[str, Any]:
        """
        Analiza todos los EPUBs (100% solo lectura sobre nombres) y construye el plan exacto:
          - variant_groups: lista de {'canonical', 'variants', 'affected_count'}
          - actions: lista de {'file', 'new_name', 'old_author', 'new_author', 'reasons'}
        """
        norm_to_variants: Dict[str, Counter] = defaultdict(Counter)
        parsed_cache: List[Tuple[Path, str, str, str]] = []

        for p in epubs:
            prefix, auth, right = extract_prefix_author_title(p.name)
            parsed_cache.append((p, prefix, auth, right))
            if auth and len(auth) >= 3:
                k = author_canonical_key(auth)
                if k:
                    norm_to_variants[k][auth] += 1

        # Mapa de variante -> forma canónica
        variant_to_canon: Dict[str, str] = {}
        variant_groups: List[Dict[str, Any]] = []
        for k, counts in norm_to_variants.items():
            if len(counts) <= 1:
                continue
            canon = pick_canonical_author(counts)
            affected = sum(c for n, c in counts.items() if n != canon)
            if affected > 0:
                variant_groups.append({
                    "key": k,
                    "canonical": canon,
                    "variants": dict(counts),
                    "affected_count": affected,
                })
                for n in counts:
                    if n != canon:
                        variant_to_canon[n] = canon

        variant_groups.sort(key=lambda g: g["affected_count"], reverse=True)

        actions: List[Dict[str, Any]] = []
        for p, prefix, auth, right in parsed_cache:
            reasons: List[str] = []
            cur_auth = auth
            new_auth = variant_to_canon.get(auth, auth) if auth else auth
            if new_auth != auth:
                reasons.append(f"autor '{auth}' -> '{new_auth}'")
                cur_auth = new_auth

            if auth and prefix and move_series_prefix:
                candidate_name = f"{cur_auth} - {prefix}{right}"
                reasons.append("prefijo [Serie] movido tras el autor")
            else:
                candidate_name = f"{prefix}{cur_auth} - {right}" if auth else p.name
            if clean_dirty_tags:
                cleaned_name = clean_dirty_tags_in_filename(candidate_name)
                if cleaned_name != candidate_name:
                    reasons.append("etiqueta basura eliminada")
                    candidate_name = cleaned_name

            if candidate_name != p.name:
                actions.append({
                    "file": p,
                    "new_name": candidate_name,
                    "old_author": auth,
                    "new_author": cur_auth if new_auth != auth else "",
                    "reasons": reasons,
                })

        return {
            "total_files": len(epubs),
            "variant_groups": variant_groups,
            "actions": actions,
        }

    def analyze(
        self,
        folder_path: Union[str, Path],
        recursive: Optional[bool] = None,
        epubs: Optional[List[Path]] = None,
    ) -> Dict[str, Any]:
        if epubs is None:
            cfg = load_config()
            is_rec = recursive if recursive is not None else cfg.get("recursive_scan", False)
            epubs = find_epub_files(folder_path, recursive=is_rec)
        plan = self.plan_changes(epubs, clean_dirty_tags=True)
        return {
            "total_files": plan["total_files"],
            "needs_action": len(plan["actions"]),
            "variant_groups": len(plan["variant_groups"]),
            "description": f"archivos con autor unificable ({len(plan['variant_groups'])} grupos) o etiquetas basura",
        }

    def run(
        self,
        folder_path: Union[str, Path],
        dry_run: bool = False,
        recursive: Optional[bool] = None,
        clean_dirty_tags: bool = True,
        sync_opf_author: bool = True,
        backup_originals: bool = True,
        auto_confirm: bool = False,
    ) -> Dict[str, Any]:
        cfg = load_config()
        is_rec = recursive if recursive is not None else cfg.get("recursive_scan", False)
        folder = Path(folder_path).resolve()
        epubs = find_epub_files(folder, recursive=is_rec)

        if not epubs:
            print("No se encontraron archivos EPUB en la carpeta.")
            return {"renamed": 0, "opf_updated": 0, "skipped_collision": 0, "errors": 0}

        plan = self.plan_changes(epubs, clean_dirty_tags=clean_dirty_tags)
        groups = plan["variant_groups"]
        actions = plan["actions"]

        print(f"\nAnálisis completado sobre {len(epubs):,} EPUBs:")
        print(f"  • Grupos de autores con variantes:  {len(groups):,}")
        print(f"  • Total archivos a corregir:        {len(actions):,}")

        if not actions:
            print("✓ No hay variantes de autor ni etiquetas basura pendientes.")
            return {"renamed": 0, "opf_updated": 0, "skipped_collision": 0, "errors": 0}

        if groups:
            print("\nPrincipales unificaciones de autor detectadas:")
            for g in groups[:15]:
                others = {k: v for k, v in g["variants"].items() if k != g["canonical"]}
                print(f"  • '{g['canonical']}' ({g['variants'][g['canonical']]})  ←  {others}")
            if len(groups) > 15:
                print(f"  ... y {len(groups) - 15} grupos más.")

        if dry_run:
            print(f"\n[SIMULACIÓN] Se renombrarían {len(actions):,} archivos (0 cambios aplicados).")
            for act in actions[:15]:
                print(f"  - {act['file'].name}\n    → {act['new_name']}")
            return {"renamed": 0, "would_rename": len(actions), "opf_updated": 0, "skipped_collision": 0, "errors": 0}

        if not auto_confirm and not ask_yes_no(f"\n¿Aplicar unificación y limpieza sobre estos {len(actions):,} archivos?"):
            print("Operación cancelada por el usuario.")
            return {"renamed": 0, "opf_updated": 0, "skipped_collision": 0, "errors": 0}

        original_path = folder / CARPETA_ORIGINAL
        renamed = 0
        opf_updated = 0
        skipped_collision = 0
        errors = 0
        journal_entries: List[Dict[str, str]] = []

        for idx, act in enumerate(actions, 1):
            src: Path = act["file"]
            dest = src.parent / act["new_name"]
            if not src.exists():
                continue

            # En Windows, renombrar solo mayúsculas/minúsculas (src.resolve() == dest.resolve()) requiere paso intermedio
            same_ci = src.name.lower() == dest.name.lower() and src.name != dest.name
            if dest.exists() and not same_ci:
                skipped_collision += 1
                logger.file_only(f"[UNIFY SKIP COLLISION] {src.name} -> {dest.name}")
                continue

            try:
                try:
                    rel_p = src.resolve().relative_to(folder)
                except ValueError:
                    rel_p = Path(src.name)

                if backup_originals:
                    b_dest = original_path / rel_p
                    if not b_dest.exists():
                        b_dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(str(src), str(b_dest))

                if same_ci:
                    tmp_case = src.parent / f".__case_{src.name}"
                    src.rename(tmp_case)
                    tmp_case.rename(dest)
                else:
                    src.rename(dest)

                renamed += 1
                journal_entries.append({"original_path": str(src), "final_path": str(dest)})
                logger.file_only(f"[UNIFY] {src.name} -> {dest.name} ({', '.join(act['reasons'])})")

                # Sincronizar OPF (<dc:creator> y opf:file-as) solo si cambió el autor
                if sync_opf_author and act["new_author"]:
                    disp_auth = author_file_as_to_display(act["new_author"])
                    if update_epub_author_metadata(dest, disp_auth, new_file_as=act["new_author"]):
                        opf_updated += 1
            except Exception as e:
                errors += 1
                logger.log(f"[UNIFY ERROR] {src.name}: {e}")

            if idx % 20 == 0 or idx == len(actions):
                print_progress(idx, len(actions), prefix="Unificando:", suffix=f"ok={renamed} opf={opf_updated}")

        metadata_cache.save()

        if backup_originals and journal_entries:
            try:
                from .audit_bridge import AUDIT_AVAILABLE
                if AUDIT_AVAILABLE:
                    from norm_modules.safe_io import update_original_journal
                    update_original_journal(
                        folder,
                        {
                            "meta": {"folder": str(folder), "mode": "in_place", "dry_run": False},
                            "entries": journal_entries,
                            "duplicates_moved": [],
                        },
                        backup_dir_name=CARPETA_ORIGINAL,
                    )
            except Exception:
                pass

        print(f"\n✓ Unificación completada: {renamed:,} renombrados | {opf_updated:,} OPF sincronizados | {skipped_collision:,} colisiones omitidas | {errors:,} errores.")
        return {
            "renamed": renamed,
            "opf_updated": opf_updated,
            "skipped_collision": skipped_collision,
            "errors": errors,
            "variant_groups": len(groups),
        }
