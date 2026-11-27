"""
Orquestador paralelo de auditoría EPUBaudit (100% SOLO LECTURA).
Gestiona descubrimiento de archivos, caché incremental SQLite por lotes,
multiprocessing en todos los núcleos de CPU, progreso con velocidad/ETA
y cancelación segura con Ctrl+C preservando lo ya auditado en caché.
"""

import os
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import ENGINE_VERSION
from .cache_db import AuditCacheDB, _norm_key
from .epub_checks import audit_single_epub
from .library_checks import run_library_checks
from .utils import find_epub_files, logger, print_progress


def _worker_audit(args: Tuple[str, Dict[str, Any]]) -> Tuple[str, int, int, Dict[str, Any]]:
    """Función top-level picklable para ProcessPoolExecutor en Windows."""
    file_path_str, config = args
    try:
        st = os.stat(file_path_str)
        mtime_ns = st.st_mtime_ns
        size_b = st.st_size
    except OSError:
        mtime_ns = 0
        size_b = 0
    result = audit_single_epub(file_path_str, config)
    return file_path_str, mtime_ns, size_b, result


def run_audit(
    folder_path: str,
    config: Dict[str, Any],
    cache_db_path: Optional[Path] = None,
    limit: Optional[int] = None,
    show_progress: bool = True,
) -> Dict[str, Any]:
    """
    Ejecuta la auditoría completa en modo estrictamente solo lectura y devuelve
    el diccionario completo de resultados listo para generar informes.
    """
    t_start = time.time()
    folder = Path(folder_path).resolve()
    profile = config.get("profile", "deep")
    recursive = bool(config.get("recursive_scan", True))
    excluded = set(config.get("excluded_dirs", []))
    enable_cache = bool(config.get("enable_cache", True))

    logger.write(f"Inicio auditoría | carpeta={folder} | perfil={profile} | recursivo={recursive}")

    epubs = find_epub_files(folder, recursive=recursive, excluded_dirs=excluded)
    if limit and limit > 0:
        epubs = epubs[:limit]

    total_files = len(epubs)
    if total_files == 0:
        return {
            "meta": {
                "folder": str(folder),
                "profile": profile,
                "recursive": recursive,
                "engine_version": ENGINE_VERSION,
                "total_files": 0,
                "cached_hits": 0,
                "newly_audited": 0,
                "elapsed_seconds": 0.0,
                "interrupted": False,
            },
            "books": [],
            "duplicates": {"exact_duplicate_groups": [], "work_duplicate_groups": []},
        }

    # Stat inicial rápido para lookup en caché SQLite
    file_stats: List[Tuple[str, int, int]] = []
    for p in epubs:
        try:
            st = p.stat()
            file_stats.append((str(p), st.st_mtime_ns, st.st_size))
        except OSError:
            file_stats.append((str(p), 0, 0))

    cache: Optional[AuditCacheDB] = None
    cached_map: Dict[str, Dict[str, Any]] = {}
    if enable_cache and cache_db_path is not None:
        cache = AuditCacheDB(cache_db_path)
        cached_map = cache.load_valid_map(file_stats, profile)

    books_by_key: Dict[str, Dict[str, Any]] = {}
    pending_paths: List[str] = []

    for path_str, _, _ in file_stats:
        key = _norm_key(path_str)
        if key in cached_map:
            # Copiar lista de issues para no contaminar caché con LIB-* dinámicos
            cached_book = dict(cached_map[key])
            cached_book["issues"] = [dict(i) for i in cached_book.get("issues", []) if not i["code"].startswith("LIB-")]
            books_by_key[key] = cached_book
        else:
            pending_paths.append(path_str)

    cached_hits = len(books_by_key)
    newly_audited = 0
    interrupted = False

    if show_progress:
        print(f"Archivos encontrados: {total_files:,}  |  En caché: {cached_hits:,}  |  Por analizar: {len(pending_paths):,}")

    if pending_paths:
        cfg_workers = int(config.get("workers", 0))
        workers = cfg_workers if cfg_workers > 0 else max(1, min(12, os.cpu_count() or 4))
        batch_to_save: List[Tuple[str, int, int, Dict[str, Any]]] = []
        batch_size = 200
        t_loop = time.time()

        # Usar ejecución secuencial si son muy pocos archivos (evita overhead de spawn en Windows)
        if workers == 1 or len(pending_paths) <= 8:
            try:
                for p_str in pending_paths:
                    f_str, mtime_ns, size_b, res = _worker_audit((p_str, config))
                    books_by_key[_norm_key(f_str)] = res
                    batch_to_save.append((f_str, mtime_ns, size_b, res))
                    newly_audited += 1
                    if cache and len(batch_to_save) >= batch_size:
                        cache.save_batch(batch_to_save, profile)
                        batch_to_save.clear()
                    if show_progress and (newly_audited % 10 == 0 or newly_audited == len(pending_paths)):
                        rate = newly_audited / max(0.01, time.time() - t_loop)
                        print_progress(newly_audited, len(pending_paths), prefix="Auditando:", suffix=f"{rate:.1f} libros/s")
            except KeyboardInterrupt:
                interrupted = True
                if show_progress:
                    print("\n[!] Interrupción detectada: guardando progreso en caché SQLite...")
        else:
            try:
                with ProcessPoolExecutor(max_workers=workers) as executor:
                    tasks = [(p_str, config) for p_str in pending_paths]
                    # Enviar en ventanas para no consumir RAM excesiva con 75.000 futures
                    chunk_window = max(workers * 32, 256)
                    for offset in range(0, len(tasks), chunk_window):
                        sub_tasks = tasks[offset : offset + chunk_window]
                        futures = [executor.submit(_worker_audit, t) for t in sub_tasks]
                        for fut in as_completed(futures):
                            f_str, mtime_ns, size_b, res = fut.result()
                            books_by_key[_norm_key(f_str)] = res
                            batch_to_save.append((f_str, mtime_ns, size_b, res))
                            newly_audited += 1
                            if cache and len(batch_to_save) >= batch_size:
                                cache.save_batch(batch_to_save, profile)
                                batch_to_save.clear()
                            if show_progress and (newly_audited % 25 == 0 or newly_audited == len(pending_paths)):
                                elapsed_l = max(0.01, time.time() - t_loop)
                                rate = newly_audited / elapsed_l
                                rem = (len(pending_paths) - newly_audited) / max(0.1, rate)
                                print_progress(
                                    newly_audited,
                                    len(pending_paths),
                                    prefix=f"Auditando ({workers} CPU):",
                                    suffix=f"{rate:.1f}/s ETA {int(rem)}s",
                                )
            except KeyboardInterrupt:
                interrupted = True
                if show_progress:
                    print("\n[!] Interrupción detectada: guardando progreso en caché SQLite...")
            except Exception as e:
                logger.write(f"Aviso ProcessPoolExecutor ({e}), continuando secuencialmente.")
                for p_str in pending_paths:
                    key = _norm_key(p_str)
                    if key in books_by_key:
                        continue
                    f_str, mtime_ns, size_b, res = _worker_audit((p_str, config))
                    books_by_key[key] = res
                    batch_to_save.append((f_str, mtime_ns, size_b, res))
                    newly_audited += 1

        if cache and batch_to_save:
            cache.save_batch(batch_to_save, profile)
            batch_to_save.clear()

    if cache:
        cache.close()

    # Reconstruir lista ordenada de libros auditados
    books: List[Dict[str, Any]] = []
    for path_str, _, _ in file_stats:
        b = books_by_key.get(_norm_key(path_str))
        if b is not None:
            books.append(b)

    # Comprobaciones globales a nivel de biblioteca (nombres, rutas, duplicados)
    if show_progress:
        print("Ejecutando análisis global de biblioteca (nombres, rutas, duplicados)...")
    duplicates = run_library_checks(books, config)

    elapsed = round(time.time() - t_start, 2)
    logger.write(
        f"Fin auditoría | archivos={len(books)} | caché={cached_hits} | nuevos={newly_audited} | tiempo={elapsed}s | interrumpido={interrupted}"
    )

    return {
        "meta": {
            "folder": str(folder),
            "profile": profile,
            "recursive": recursive,
            "engine_version": ENGINE_VERSION,
            "total_files": len(books),
            "cached_hits": cached_hits,
            "newly_audited": newly_audited,
            "elapsed_seconds": elapsed,
            "interrupted": interrupted,
        },
        "books": books,
        "duplicates": duplicates,
    }
