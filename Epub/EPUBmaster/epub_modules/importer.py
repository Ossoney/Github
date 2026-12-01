"""
Módulo de Incorporación Automática de Lotes Nuevos (BatchImporterModule) para EPUBmaster.

Flujo completo en 3 fases pensado para incorporaciones periódicas (p. ej. ~500 libros/mes)
sin re-procesar ni re-auditar la biblioteca principal completa:

  FASE 1 — Preparación aislada en la carpeta de entrada (source_folder):
    1. Normalización L1+L2+L3 (estructura ZIP/OPF/TOC, metadatos ePubLibre, mojibake/portadas/CMYK).
    2. Renombrado estándar + unificación de autores + movimiento de prefijos [Serie] tras el autor.
    3. Optimización inteligente (PNG-8 FASTOCTREE, limpieza de .epub anidados, subsetting de fuentes
       con fontTools, umbral real >=5% y >=50 KB, guardia DRM/fixed-layout + verifier anti-regresión).
    4. Guardia de idioma: libros con etiqueta extranjera confirmados como no españoles se apartan
       de forma segura a <source>/_BORRADOS_IDIOMA/.

  FASE 2 — Fusión plana y segura hacia la biblioteca principal (target_folder):
    - Mueve cada EPUB limpio a la raíz de target_folder (sin crear subcarpetas).
    - Duplicados binarios exactos (mismo nombre + SHA-256) -> <source>/YA_EXISTENTES/.
    - Mismo nombre con contenido distinto -> <source>/CONFLICTOS_NOMBRE/ (jamás sobrescribe).

  FASE 3 — Integración global rápida en target_folder (~45 s en bibliotecas de 76.000+ libros):
    1. Unificación global de autores (alinea variantes del lote nuevo con la biblioteca existente).
    2. Duplicados globales afectando al lote nuevo: auto-resuelve revisiones antiguas (r1.0 -> r1.2)
       en POSIBLES_DUPLICADOS/ y genera revisor_duplicados.html solo si quedan casos ambiguos nuevos.
    3. Sincronización incremental del catálogo SQLite FTS5 (catalogo_biblioteca.sqlite).
"""

import hashlib
import os
import re
import shutil
import time
import webbrowser
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, Union

from .audit_bridge import (
    AUDIT_AVAILABLE,
    AuditNormModule,
    detect_real_epub_language,
    export_dupes_html_reviewer,
)
from .author_unifier import AuthorUnifierModule
from .catalog import CatalogModule
from .dupe_finder import (
    CARPETA_DUPLICADOS,
    DupeFinderModule,
    _check_version_only_difference,
    _get_similarity_threshold,
)
from .optimizer import OptimizerModule
from .renamer import RenamerModule
from .utils import EXCLUDED_DIRS, find_epub_files, load_config, logger

FOREIGN_TAG_RE = re.compile(r"[\[\(]\s*(EN|FR|DE|IT|PT|CA|CAT|EU|EUS|RU|JA|ZH|NL|PL|SV|EO)\s*[\]\)]", re.IGNORECASE)
ALLOWED_LANG_PREFIXES = ("es", "spa", "gl", "glg")
ALLOWED_LANG_TAG_RE = re.compile(r"[\[\(]\s*(ES|ESP|GL|GLG)\s*[\]\)]", re.IGNORECASE)
DIR_YA_EXISTENTES = "1_YA_EXISTENTES"
DIR_REVISIONES_ANT = "2_REVISIONES_ANTERIORES"
DIR_CONFLICTOS = "3_CONFLICTOS_REVISAR"
DIR_OTRO_IDIOMA = "4_OTRO_IDIOMA"
DIR_SIN_METADATOS = "5_SIN_METADATOS"
STAGING_SKIP_DIRS = EXCLUDED_DIRS | {
    DIR_YA_EXISTENTES, DIR_REVISIONES_ANT, DIR_CONFLICTOS, DIR_OTRO_IDIOMA, DIR_SIN_METADATOS,
    "YA_EXISTENTES", "CONFLICTOS_NOMBRE",
}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _find_staging_epubs(source: Path, recursive: bool = True) -> List[Path]:
    """Busca EPUBs en la carpeta de entrada omitiendo carpetas de respaldo/conflicto."""
    results: List[Path] = []
    if not recursive:
        try:
            with os.scandir(source) as it:
                for e in it:
                    if e.is_file(follow_symlinks=False) and e.name.lower().endswith(".epub"):
                        results.append(Path(e.path))
        except OSError:
            pass
        return results

    stack = [str(source)]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if e.name not in STAGING_SKIP_DIRS:
                                stack.append(e.path)
                        elif e.is_file(follow_symlinks=False) and e.name.lower().endswith(".epub"):
                            results.append(Path(e.path))
                    except OSError:
                        pass
        except OSError:
            pass
    return results


def _cleanup_empty_dirs(root: Path) -> int:
    """Elimina subcarpetas vacías dentro de la carpeta de entrada tras mover los EPUBs."""
    removed = 0
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        p = Path(dirpath)
        if p.resolve() == root.resolve():
            continue
        if not dirnames and not filenames:
            try:
                p.rmdir()
                removed += 1
            except OSError:
                pass
    return removed


def _validate_folders(source: Path, target: Path) -> Optional[str]:
    if not source.is_dir():
        return f"La carpeta de libros nuevos no existe: {source}"
    if not target.is_dir():
        return f"La carpeta de biblioteca principal no existe: {target}"
    src_r = source.resolve()
    tgt_r = target.resolve()
    if src_r == tgt_r:
        return "La carpeta de libros nuevos y la biblioteca principal no pueden ser la misma."
    try:
        src_r.relative_to(tgt_r)
        return "La carpeta de libros nuevos no puede estar dentro de la biblioteca principal."
    except ValueError:
        pass
    try:
        tgt_r.relative_to(src_r)
        return "La biblioteca principal no puede estar dentro de la carpeta de libros nuevos."
    except ValueError:
        pass
    return None


class BatchImporterModule:
    """Orquesta de forma automática la incorporación de un lote nuevo a la biblioteca principal."""

    def run(
        self,
        source_folder: Union[str, Path],
        target_folder: Union[str, Path],
        dry_run: bool = False,
        recursive_source: bool = True,
        recursive_target: Optional[bool] = None,
        no_backup: bool = True,
        keep_spanish_only: bool = True,
        enrich_online: bool = True,
        open_reviewer: bool = True,
    ) -> Dict[str, Any]:
        t0 = time.time()
        source = Path(source_folder).resolve()
        target = Path(target_folder).resolve()

        err_msg = _validate_folders(source, target)
        if err_msg:
            print(f"\n[Error] {err_msg}")
            return {"ok": False, "error": err_msg}

        cfg = load_config()
        is_rec_target = recursive_target if recursive_target is not None else bool(cfg.get("recursive_scan", False))
        initial_epubs = _find_staging_epubs(source, recursive=recursive_source)

        if not initial_epubs:
            print(f"\nNo se encontraron archivos EPUB en la carpeta de entrada: {source}")
            return {"ok": False, "error": "sin_epubs", "found": 0}

        mode_lbl = " [SIMULACIÓN — SIN MODIFICAR ARCHIVOS]" if dry_run else ""
        print(f"\n{'='*72}")
        print(f"  INCORPORACIÓN AUTOMÁTICA DE LOTE NUEVO{mode_lbl}")
        print(f"{'='*72}")
        print(f"  Origen (lote nuevo) : {source} ({len(initial_epubs):,} EPUBs)")
        print(f"  Destino (biblioteca): {target}")
        print(f"  Copias ORIGINAL/    : {'Omitidas (--no-backup)' if no_backup else 'Guardadas en origen/destino'}")
        print(f"{'='*72}")

        # =========================================================
        # FASE 1: PREPARACIÓN AISLADA DEL LOTE EN SOURCE
        # =========================================================
        print("\n[FASE 1/3] Preparando lote nuevo (duplicados exactos, idiomas, normalización y optimización)...")

        # 1.0 Descarte previo de duplicados binarios exactos ya presentes en target (evita procesarlos en vano)
        exact_dupes = 0
        for ep in list(initial_epubs):
            existing_tgt = target / ep.name
            if existing_tgt.is_file():
                try:
                    if ep.stat().st_size == existing_tgt.stat().st_size and _sha256_file(ep) == _sha256_file(existing_tgt):
                        exact_dupes += 1
                        initial_epubs.remove(ep)
                        if dry_run:
                            print(f"  [SIMULACIÓN] Ya existente idéntico -> {DIR_YA_EXISTENTES}/: {ep.name}")
                        else:
                            dup_dest = source / DIR_YA_EXISTENTES / ep.name
                            dup_dest.parent.mkdir(parents=True, exist_ok=True)
                            if dup_dest.exists():
                                dup_dest = dup_dest.with_name(f"{dup_dest.stem}_dup{dup_dest.suffix}")
                            shutil.move(str(ep), str(dup_dest))
                except Exception:
                    pass
        if exact_dupes:
            print(f"  · Duplicados exactos ya en biblioteca apartados antes de procesar: {exact_dupes}")

        # 1.1 Guardia de idioma extranjero: conserva solo castellano (es) y gallego (gl/glg)
        isolated_foreign = 0
        if keep_spanish_only:
            for ep in list(initial_epubs):
                if ALLOWED_LANG_TAG_RE.search(ep.name):
                    continue
                is_foreign_candidate = bool(FOREIGN_TAG_RE.search(ep.name))
                if not is_foreign_candidate:
                    # Comprobar también <dc:language> rápido si no es es/gl/glg
                    try:
                        import zipfile as _zf
                        with _zf.ZipFile(ep, "r") as _z:
                            opf_n = next((n for n in _z.namelist() if n.lower().endswith(".opf")), None)
                            if opf_n:
                                opf_s = _z.read(opf_n).decode("utf-8", errors="ignore")
                                m_lg = re.search(r"<(?:[a-zA-Z0-9_-]+:)?language\b[^>]*>\s*([^<\s]+)", opf_s, re.I)
                                if m_lg and not m_lg.group(1).strip().lower().startswith(ALLOWED_LANG_PREFIXES):
                                    is_foreign_candidate = True
                    except Exception:
                        pass
                if is_foreign_candidate:
                    real_lang = detect_real_epub_language(ep)
                    if real_lang and not real_lang.lower().startswith(ALLOWED_LANG_PREFIXES):
                        isolated_foreign += 1
                        if dry_run:
                            print(f"  [SIMULACIÓN] Idioma extranjero ({real_lang}): se apartaría '{ep.name}' a {DIR_OTRO_IDIOMA}/")
                        else:
                            f_dest = source / DIR_OTRO_IDIOMA / ep.name
                            f_dest.parent.mkdir(parents=True, exist_ok=True)
                            if f_dest.exists():
                                f_dest = f_dest.with_name(f"{f_dest.stem}_dup{f_dest.suffix}")
                            shutil.move(str(ep), str(f_dest))
                            logger.log(f"[Import] Foreign book isolated ({real_lang}): {ep.name}")
            if isolated_foreign:
                print(f"  · Idiomas extranjeros apartados a {DIR_OTRO_IDIOMA}/: {isolated_foreign}")

        # 1.2 Normalización estructural + metadatos + contenido (L1, L2, L3) vía EPUBaudit
        if AUDIT_AVAILABLE:
            try:
                print("\n  → [1/3] Normalizando estructura, metadatos ePubLibre y contenido (L1–L3)...")
                if enrich_online and not dry_run:
                    try:
                        from audit_modules.utils import get_project_root as _audit_root, load_config as _load_acfg
                        from norm_modules.runner import run_normalization as _run_norm
                        _acfg = _load_acfg()
                        _acfg["recursive_scan"] = recursive_source
                        _acfg.setdefault("normalizer", {})["no_backup"] = no_backup
                        _acfg["normalizer"]["enable_online_enrichment"] = True
                        _run_norm(
                            folder_path=str(source),
                            config=_acfg,
                            levels=[1, 2, 3],
                            mode="in_place",
                            dry_run=False,
                            report_dir=_audit_root() / "reports" / f"import_staging_{int(time.time())}",
                            show_progress=True,
                        )
                    except Exception:
                        AuditNormModule().run_normalize(
                            str(source),
                            levels=[1, 2, 3],
                            dry_run=dry_run,
                            recursive=recursive_source,
                            no_backup=no_backup,
                        )
                else:
                    AuditNormModule().run_normalize(
                        str(source),
                        levels=[1, 2, 3],
                        dry_run=dry_run,
                        recursive=recursive_source,
                        no_backup=no_backup,
                    )
            except Exception as e:
                print(f"  [Aviso] Normalización L1–L3 omitida por error: {e}")

        # 1.3 Renombrado estándar + unificación de autores + [Serie] tras autor (en source)
        print("\n  → [2/3] Renombrando al estándar ePubLibre y ordenando autores/[Serie]...")
        RenamerModule().run(source, dry_run=dry_run, recursive=recursive_source)
        # Renombrar DOUBT/ -> 5_SIN_METADATOS/ y limpiar ORIGINAL/ si no_backup=True
        if not dry_run:
            doubt_dir = source / "DOUBT"
            if doubt_dir.is_dir():
                for df in list(doubt_dir.rglob("*.epub")):
                    d_dest = source / DIR_SIN_METADATOS / df.name
                    d_dest.parent.mkdir(parents=True, exist_ok=True)
                    if d_dest.exists():
                        d_dest = d_dest.with_name(f"{d_dest.stem}_dup{d_dest.suffix}")
                    shutil.move(str(df), str(d_dest))
            if no_backup:
                staging_orig = source / "ORIGINAL"
                if staging_orig.is_dir():
                    try:
                        shutil.rmtree(staging_orig)
                    except Exception:
                        pass

        # 1.4 Optimización inteligente (PNG-8, .epub anidados, fontTools, umbral >=5% + verifier)
        print("\n  → [3/3] Optimizando imágenes PNG-8 y fuentes embebidas (sin pérdida visual)...")
        opt_res = OptimizerModule().run(
            source,
            dry_run=dry_run,
            recursive=recursive_source,
            backup_originals=not no_backup,
            min_size_mb=0.0,
        )

        # =========================================================
        # FASE 2: FUSIÓN PLANA Y SEGURA (SOURCE -> TARGET)
        # =========================================================
        print("\n[FASE 2/3] Incorporando libros limpios a la biblioteca principal (sin sobrescribir)...")
        ready_epubs = _find_staging_epubs(source, recursive=recursive_source)

        moved_paths: Set[Path] = set()
        name_conflicts = 0
        move_errors = 0

        for ep in ready_epubs:
            dest = target / ep.name
            try:
                if dest.exists():
                    same_bin = (ep.stat().st_size == dest.stat().st_size) and (_sha256_file(ep) == _sha256_file(dest))
                    if same_bin:
                        exact_dupes += 1
                        if dry_run:
                            print(f"  [SIMULACIÓN] Ya existente idéntico -> {DIR_YA_EXISTENTES}/: {ep.name}")
                        else:
                            dup_dest = source / DIR_YA_EXISTENTES / ep.name
                            dup_dest.parent.mkdir(parents=True, exist_ok=True)
                            if dup_dest.exists():
                                dup_dest = dup_dest.with_name(f"{dup_dest.stem}_dup{dup_dest.suffix}")
                            shutil.move(str(ep), str(dup_dest))
                    else:
                        name_conflicts += 1
                        if dry_run:
                            print(f"  [SIMULACIÓN] Conflicto de nombre (contenido distinto) -> {DIR_CONFLICTOS}/: {ep.name}")
                        else:
                            conf_dest = source / DIR_CONFLICTOS / ep.name
                            conf_dest.parent.mkdir(parents=True, exist_ok=True)
                            if conf_dest.exists():
                                conf_dest = conf_dest.with_name(f"{conf_dest.stem}_conf{conf_dest.suffix}")
                            shutil.move(str(ep), str(conf_dest))
                else:
                    if dry_run:
                        moved_paths.add(dest)
                    else:
                        shutil.move(str(ep), str(dest))
                        moved_paths.add(dest.resolve())
            except Exception as e:
                move_errors += 1
                logger.log(f"[Import] Error moving {ep.name}: {e}")
                print(f"  [Error moviendo] {ep.name}: {e}")

        print(
            f"  ✓ Incorporados: {len(moved_paths):,}  |  Ya existentes idénticos: {exact_dupes:,}  |  "
            f"Conflictos de nombre: {name_conflicts:,}  |  Errores: {move_errors:,}"
        )

        cleaned_empty_dirs = 0
        if not dry_run:
            cleaned_empty_dirs = _cleanup_empty_dirs(source)
            if cleaned_empty_dirs:
                print(f"  · Subcarpetas vacías limpiadas en origen: {cleaned_empty_dirs}")

        # =========================================================
        # FASE 3: INTEGRACIÓN GLOBAL RÁPIDA EN TARGET
        # =========================================================
        unified_count = 0
        auto_resolved_dupes = 0
        manual_dupe_groups_cnt = 0
        reviewer_html_path: Optional[Path] = None
        catalog_res: Dict[str, Any] = {}

        if moved_paths and not dry_run:
            print("\n[FASE 3/3] Integrando con la biblioteca principal (autores, duplicados y catálogo)...")

            # 3.1 Unificación global de autores (alinea nuevos con los 76.555 existentes)
            print("  → [1/4] Alineando variantes de autor con la biblioteca existente...")
            u_res = AuthorUnifierModule().run(
                target,
                dry_run=False,
                recursive=is_rec_target,
                backup_originals=not no_backup,
                auto_confirm=True,
            )
            unified_count = int(u_res.get("renamed", 0))

            # 3.1b Unificación de géneros y series en los libros recién incorporados
            try:
                from .metadata_unifier import MetadataUnifierModule
                print("  → [2/4] Unificando géneros, series y metadatos OPF...")
                MetadataUnifierModule().run(
                    target,
                    dry_run=False,
                    recursive=is_rec_target,
                    backup_originals=not no_backup,
                )
            except Exception as e:
                print(f"  [Aviso] Unificación de géneros/series omitida: {e}")

            # 3.2 Detección de duplicados centrada en el lote recién incorporado
            print("  → [3/4] Comprobando duplicados y revisiones más nuevas frente a la biblioteca...")
            target_epubs = find_epub_files(target, recursive=is_rec_target)
            moved_names_low = {p.name.lower() for p in moved_paths}
            # También incluir posibles nombres recién unificados si alguno cambió
            dupe_mod = DupeFinderModule()
            all_groups = dupe_mod._find_duplicate_groups(
                target_epubs,
                threshold=_get_similarity_threshold(),
                read_metadata=False,
            )

            relevant_groups = [
                g for g in all_groups
                if any(
                    (it["file"].resolve() in moved_paths) or (it["file"].name.lower() in moved_names_low)
                    for it in g
                )
            ]

            manual_groups = []
            # Guardar revisiones antiguas en source/2_REVISIONES_ANTERIORES/ para mantener target sin subcarpetas
            dupes_dir = source / DIR_REVISIONES_ANT
            for grp in relevant_groups:
                winner, losers = _check_version_only_difference(grp)
                if winner and losers:
                    for loser in losers:
                        try:
                            src_f = loser["file"]
                            dest_d = dupes_dir / src_f.name
                            dest_d.parent.mkdir(parents=True, exist_ok=True)
                            if dest_d.exists():
                                dest_d = dest_d.with_name(f"{dest_d.stem}_dup{dest_d.suffix}")
                            shutil.move(str(src_f), str(dest_d))
                            auto_resolved_dupes += 1
                            logger.log(f"[Import] Auto-resolved old revision: {src_f.name} -> {DIR_REVISIONES_ANT}/")
                        except Exception as e:
                            logger.log(f"[Import] Error moving dupe {loser['file'].name}: {e}")
                else:
                    manual_groups.append(grp)

            manual_dupe_groups_cnt = len(manual_groups)
            if auto_resolved_dupes:
                print(f"  · Revisiones antiguas auto-resueltas -> '{source.name}/{DIR_REVISIONES_ANT}/': {auto_resolved_dupes}")
            if manual_groups:
                reviewer_html_path = export_dupes_html_reviewer(manual_groups, target)
                print(f"  · {manual_dupe_groups_cnt} grupo(s) ambiguo(s) nuevo(s) -> Revisor HTML: {reviewer_html_path}")
                if open_reviewer:
                    try:
                        webbrowser.open(reviewer_html_path.resolve().as_uri())
                    except Exception:
                        pass
            else:
                print("  · Sin duplicados ambiguos nuevos.")

            # 3.3 Actualización incremental del catálogo SQLite FTS5
            print("  → [4/4] Actualizando catálogo SQLite FTS5 incrementalmente...")
            catalog_res = CatalogModule().sync(target, recursive=is_rec_target, show_progress=True)
            print(
                f"  ✓ Catálogo actualizado en {catalog_res['elapsed_s']:.1f}s "
                f"(Total: {catalog_res['total']:,} | Nuevos: {catalog_res['added']:,} | "
                f"Actualizados: {catalog_res['updated']:,})"
            )
        elif dry_run:
            print("\n[FASE 3/3] [SIMULACIÓN] Se ejecutaría unificación global de autores, detección de duplicados del lote y sync incremental del catálogo SQLite.")

        elapsed = time.time() - t0
        saved_mb = (opt_res.get("saved_bytes", 0) if isinstance(opt_res, dict) else 0) / (1024 * 1024)
        print(f"\n{'='*72}")
        print(f"  INCORPORACIÓN FINALIZADA EN {elapsed:.1f} s{mode_lbl}")
        print(f"  · Libros incorporados a biblioteca : {len(moved_paths):,}")
        print(f"  · Ahorro en optimización del lote  : -{saved_mb:.2f} MB")
        print(f"  · Idiomas extranjeros apartados    : {isolated_foreign:,}")
        print(f"  · Duplicados exactos / conflictos  : {exact_dupes:,} / {name_conflicts:,}")
        print(f"  · Autores unificados globalmente   : {unified_count:,}")
        print(f"  · Revisiones antiguas resueltas    : {auto_resolved_dupes:,}")
        if reviewer_html_path:
            print(f"  · Revisor HTML de duplicados nuevos: {reviewer_html_path}")
        print(f"{'='*72}")

        return {
            "ok": True,
            "found": len(initial_epubs),
            "imported": len(moved_paths),
            "isolated_foreign": isolated_foreign,
            "exact_dupes": exact_dupes,
            "name_conflicts": name_conflicts,
            "move_errors": move_errors,
            "saved_bytes": opt_res.get("saved_bytes", 0) if isinstance(opt_res, dict) else 0,
            "unified_authors": unified_count,
            "auto_resolved_dupes": auto_resolved_dupes,
            "manual_dupe_groups": manual_dupe_groups_cnt,
            "reviewer_html": str(reviewer_html_path) if reviewer_html_path else "",
            "catalog": catalog_res,
            "elapsed_s": elapsed,
        }
