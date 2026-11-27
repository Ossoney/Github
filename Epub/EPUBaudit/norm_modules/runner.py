"""
Orquestador paralelo del motor de normalización EPUBnorm + Generador de informes Delta Antes/Después.
"""

import csv
import datetime
import html
import json
import os
import shutil
import tempfile
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from audit_modules.epub_checks import audit_single_epub
from audit_modules.rules import RULES_BY_CODE, SEVERITY_ORDER
from audit_modules.utils import bytes_to_human, find_epub_files, get_project_root, logger, print_progress
from . import NORM_ENGINE_VERSION
from .fix_container_opf import EpubPackage, apply_level1_container_opf
from .fix_content_media import apply_level3_content_media
from .fix_library import apply_level4_library_normalization
from .fix_metadata import apply_level2_metadata
from .online_enricher import pre_enrich_library_gaps
from .safe_io import backup_original_once, mirror_destination_path, safe_replace, save_norm_journal, update_original_journal
from .verifier import verify_normalized_epub


def _normalize_single_worker(
    args: Tuple[str, str, List[int], str, Optional[str], bool, Dict[str, Any], Optional[Dict[str, Any]]]
) -> Dict[str, Any]:
    """
    Worker picklable para ProcessPoolExecutor en Windows.
    Audita antes, normaliza en memoria (L1..L3), verifica en archivo temporal antes de tocar disco
    y aplica escritura segura (ORIGINAL/ + safe_replace en in_place, o carpeta espejo en mirror).
    """
    file_path_str, lib_root_str, levels, mode, out_dir_str, dry_run, config, online_data = args
    src_path = Path(file_path_str)
    lib_root = Path(lib_root_str)
    out_dir = Path(out_dir_str) if out_dir_str else None
    norm_cfg = config.get("normalizer", {})
    backup_dir_name = norm_cfg.get("backup_dir_name", "ORIGINAL")
    skip_backup = bool(norm_cfg.get("no_backup", False))

    # 1. Auditoría previa (solo lectura). Si no se aplica L3 (imágenes/texto/CSS),
    #    el perfil 'fast' verifica 100% ZIP/OPF/TOC/META/DRM ~10x más rápido.
    audit_cfg = config if (3 in levels) else {**config, "profile": "fast"}
    pre_audit = audit_single_epub(str(src_path), audit_cfg)
    pre_size = int(pre_audit.get("size_bytes", 0))
    pre_codes = [i["code"] for i in pre_audit.get("issues", [])]

    base_record: Dict[str, Any] = {
        "original_path": str(src_path),
        "final_path": str(mirror_destination_path(src_path, lib_root, out_dir)) if (mode == "mirror" and out_dir) else str(src_path),
        "file_path": str(src_path),
        "file_name": src_path.name,
        "status": "UNCHANGED",
        "size_bytes": pre_size,
        "post_size_bytes": pre_size,
        "pre_issues": pre_codes,
        "post_issues": list(pre_codes),
        "changes": [],
        "safety_note": "",
        "meta": pre_audit.get("meta", {}),
    }

    # Cargar paquete EPUB en memoria
    pkg = EpubPackage(src_path)
    if pkg.load_error:
        base_record["status"] = "ERROR_CORRUPT"
        base_record["safety_note"] = pkg.load_error
        return base_record

    if pkg.has_real_drm:
        base_record["status"] = "SKIPPED_DRM"
        base_record["safety_note"] = "Protegido con DRM real; omitido por seguridad."
        return base_record

    # Ejecutar niveles internos L1, L2, L3 en memoria
    try:
        if 1 in levels:
            apply_level1_container_opf(pkg)
        if 2 in levels:
            apply_level2_metadata(pkg, online_data=online_data)
        if 3 in levels:
            apply_level3_content_media(pkg, config, online_data=online_data)
    except Exception as e:
        base_record["status"] = "ERROR_PROCESS"
        base_record["safety_note"] = f"Error durante normalización en memoria: {e}"
        return base_record

    if not pkg.modified:
        # Si es modo espejo y no es dry_run, copiar intacto a la carpeta espejo
        if mode == "mirror" and out_dir and not dry_run:
            dest = mirror_destination_path(src_path, lib_root, out_dir)
            if not dest.exists():
                shutil.copy2(str(src_path), str(dest))
            base_record["final_path"] = str(dest)
        return base_record

    # Escribir a archivo temporal privado y ejecutar Puerta de Verificación Anti-Regresión
    with tempfile.TemporaryDirectory(prefix="epubnorm_") as tmp_dir:
        tmp_epub = Path(tmp_dir) / src_path.name
        try:
            pkg.write_to(tmp_epub)
        except Exception as e:
            base_record["status"] = "ERROR_WRITE"
            base_record["safety_note"] = f"Error empaquetando EPUB temporal: {e}"
            return base_record

        passed, reason, post_audit = verify_normalized_epub(pre_audit, tmp_epub, audit_cfg)
        if not passed:
            base_record["status"] = "SKIPPED_SAFETY"
            base_record["safety_note"] = f"Rollback automático: {reason}"
            base_record["changes"] = pkg.changes
            return base_record

        post_size = tmp_epub.stat().st_size
        base_record["post_size_bytes"] = post_size
        base_record["size_bytes"] = post_size if not dry_run else pre_size
        base_record["post_issues"] = [i["code"] for i in post_audit.get("issues", [])]
        base_record["changes"] = pkg.changes
        base_record["meta"] = post_audit.get("meta", base_record["meta"])

        if dry_run:
            base_record["status"] = "DRY_RUN_WOULD_NORMALIZE"
            return base_record

        # Escritura definitiva segura
        try:
            if mode == "mirror" and out_dir:
                dest = mirror_destination_path(src_path, lib_root, out_dir)
                safe_replace(tmp_epub, dest)
                base_record["final_path"] = str(dest)
            else:
                # Modo in_place estilo EPUBmaster: respaldo inmutable en ORIGINAL/ + safe_replace
                if not skip_backup:
                    backup_original_once(src_path, lib_root, backup_dir_name)
                safe_replace(tmp_epub, src_path)
                base_record["final_path"] = str(src_path)
            base_record["status"] = "NORMALIZED"
        except Exception as e:
            base_record["status"] = "ERROR_COMMIT"
            base_record["safety_note"] = f"Error aplicando archivo normalizado: {e}"

    return base_record


def run_normalization(
    folder_path: str,
    config: Dict[str, Any],
    levels: Optional[List[int]] = None,
    mode: Optional[str] = None,
    out_dir: Optional[str] = None,
    dry_run: bool = False,
    limit: Optional[int] = None,
    report_dir: Optional[Path] = None,
    show_progress: bool = True,
    enrich_online: Optional[bool] = None,
    online_cache_db: Optional[Path] = None,
    preloaded_online_map: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Orquesta el pipeline completo de normalización (L1..L4), genera journal para --restore
    y exporta informes Delta Antes/Después (HTML + CSV + JSON).
    """
    t0 = time.time()
    lib_root = Path(folder_path).resolve()
    norm_cfg = config.get("normalizer", {})
    active_levels = sorted(set(levels if levels is not None else norm_cfg.get("default_levels", [1, 2, 3, 4])))
    active_mode = mode or ("mirror" if out_dir else norm_cfg.get("default_mode", "in_place"))
    use_online = bool(norm_cfg.get("enrich_online", False)) if enrich_online is None else bool(enrich_online)
    if active_mode == "mirror" and not out_dir:
        out_dir = str(lib_root.parent / f"{lib_root.name}_NORMALIZADO")

    recursive = bool(config.get("recursive_scan", True))
    excluded = set(config.get("excluded_dirs", []))
    epubs = find_epub_files(lib_root, recursive=recursive, excluded_dirs=excluded)
    if limit and limit > 0:
        epubs = epubs[:limit]

    total = len(epubs)
    logger.write(
        f"Inicio normalización | carpeta={lib_root} | niveles={active_levels} | modo={active_mode} | dry_run={dry_run} | online={use_online} | archivos={total}"
    )

    if show_progress:
        sim_tag = " [SIMULACIÓN DRY-RUN — CERO CAMBIOS EN DISCO]" if dry_run else ""
        onl_tag = " | Online: SÍ (Open Library -> Google Books)" if use_online else ""
        print(f"Archivos encontrados: {total:,} | Niveles: L{', L'.join(map(str, active_levels))} | Modo: {active_mode.upper()}{onl_tag}{sim_tag}")

    # Fase previa opcional (Bloque 3): enriquecimiento online controlado con caché SQLite
    online_map: Dict[str, Dict[str, Any]] = dict(preloaded_online_map or {})
    online_stats: Dict[str, int] = {}
    if use_online and total > 0 and not preloaded_online_map and (2 in active_levels or 3 in active_levels):
        odb = online_cache_db or (get_project_root() / "epub_online_cache.sqlite")
        online_map, online_stats = pre_enrich_library_gaps(epubs, config, odb, show_progress=show_progress)

    entries: List[Dict[str, Any]] = []
    if total > 0:
        cfg_workers = int(config.get("workers", 0))
        workers = cfg_workers if cfg_workers > 0 else max(1, min(10, os.cpu_count() or 4))
        tasks = [
            (str(p), str(lib_root), active_levels, active_mode, out_dir, dry_run, config, online_map.get(str(p)))
            for p in epubs
        ]

        t_loop = time.time()
        done = 0
        if workers == 1 or total <= 6:
            for t in tasks:
                entries.append(_normalize_single_worker(t))
                done += 1
                if show_progress and (done % 5 == 0 or done == total):
                    rate = done / max(0.01, time.time() - t_loop)
                    print_progress(done, total, prefix="Normalizando:", suffix=f"{rate:.1f} libros/s")
        else:
            with ProcessPoolExecutor(max_workers=workers) as ex:
                chunk_win = max(workers * 24, 192)
                for offset in range(0, total, chunk_win):
                    futs = [ex.submit(_normalize_single_worker, t) for t in tasks[offset : offset + chunk_win]]
                    for fut in as_completed(futs):
                        entries.append(fut.result())
                        done += 1
                        if show_progress and (done % 15 == 0 or done == total):
                            elapsed_l = max(0.01, time.time() - t_loop)
                            rate = done / elapsed_l
                            rem = (total - done) / max(0.1, rate)
                            print_progress(
                                done,
                                total,
                                prefix=f"Normalizando ({workers} CPU):",
                                suffix=f"{rate:.1f}/s ETA {int(rem)}s",
                            )

        entries.sort(key=lambda e: e["original_path"].lower())

    # Nivel 4: Renombrado ePubLibre v2 y Deduplicación Segura
    l4_summary: Dict[str, Any] = {"renamed": [], "duplicates_moved": []}
    if 4 in active_levels and entries:
        if show_progress:
            print("Aplicando Nivel 4 (nomenclatura ePubLibre v2 y duplicados)...")
        l4_summary = apply_level4_library_normalization(
            entries,
            library_root=lib_root,
            config=config,
            mode=active_mode,
            out_dir=Path(out_dir) if out_dir else None,
            dry_run=dry_run,
        )

    elapsed = round(time.time() - t0, 2)
    delta = build_delta_summary(entries, l4_summary)

    result_payload: Dict[str, Any] = {
        "meta": {
            "folder": str(lib_root),
            "out_dir": out_dir or "",
            "mode": active_mode,
            "levels": active_levels,
            "dry_run": dry_run,
            "engine_version": NORM_ENGINE_VERSION,
            "total_files": total,
            "elapsed_seconds": elapsed,
            "timestamp": datetime.datetime.now().isoformat(timespec="seconds"),
        },
        "delta": delta,
        "renamed": l4_summary["renamed"],
        "duplicates_moved": l4_summary["duplicates_moved"],
        "entries": entries,
    }

    if active_mode == "in_place" and not dry_run and not norm_cfg.get("no_backup", False) and (delta["normalized_count"] > 0 or delta["renamed_count"] > 0 or delta["duplicates_moved_count"] > 0):
        backup_dir_name = norm_cfg.get("backup_dir_name", "ORIGINAL")
        update_original_journal(lib_root, result_payload, backup_dir_name=backup_dir_name)

    if report_dir is not None:
        report_dir.mkdir(parents=True, exist_ok=True)
        save_norm_journal(report_dir / "norm_journal.json", result_payload)
        export_delta_reports(result_payload, report_dir)

    logger.write(
        f"Fin normalización | archivos={total} | normalizados={delta['normalized_count']} | "
        f"renombrados={delta['renamed_count']} | fallos_antes={delta['total_issues_before']} | "
        f"fallos_despues={delta['total_issues_after']} | tiempo={elapsed}s"
    )
    return result_payload


def build_delta_summary(entries: List[Dict[str, Any]], l4_summary: Dict[str, Any]) -> Dict[str, Any]:
    status_counts = Counter(e["status"] for e in entries)
    before_rules = Counter()
    after_rules = Counter()
    size_before = 0
    size_after = 0
    covers_generated = 0

    for e in entries:
        size_before += int(e.get("size_bytes", 0))
        size_after += int(e.get("post_size_bytes", e.get("size_bytes", 0)))
        for c in e.get("pre_issues", []):
            before_rules[c] += 1
        for c in e.get("post_issues", []):
            after_rules[c] += 1
        if any("portada tipográfica minimalista" in ch.lower() for ch in e.get("changes", [])):
            covers_generated += 1

    all_codes = sorted(set(before_rules.keys()) | set(after_rules.keys()))
    rules_delta = []
    for code in all_codes:
        b = before_rules[code]
        a = after_rules[code]
        r = RULES_BY_CODE.get(code)
        rules_delta.append({
            "code": code,
            "severity": r.severity if r else "INFO",
            "title": r.title if r else code,
            "before": b,
            "after": a,
            "fixed": max(0, b - a),
        })
    rules_delta.sort(key=lambda x: (-x["fixed"], -x["before"], x["code"]))

    return {
        "total_books": len(entries),
        "normalized_count": status_counts["NORMALIZED"] + status_counts["DRY_RUN_WOULD_NORMALIZE"],
        "unchanged_count": status_counts["UNCHANGED"],
        "skipped_safety_count": status_counts["SKIPPED_SAFETY"],
        "skipped_drm_count": status_counts["SKIPPED_DRM"],
        "error_count": sum(v for k, v in status_counts.items() if k.startswith("ERROR")),
        "renamed_count": len(l4_summary.get("renamed", [])),
        "duplicates_moved_count": len(l4_summary.get("duplicates_moved", [])),
        "covers_generated_count": covers_generated,
        "total_issues_before": sum(before_rules.values()),
        "total_issues_after": sum(after_rules.values()),
        "issues_eliminated": max(0, sum(before_rules.values()) - sum(after_rules.values())),
        "size_before_bytes": size_before,
        "size_after_bytes": size_after,
        "size_delta_bytes": size_after - size_before,
        "rules_delta": rules_delta,
    }


def print_delta_console(result: Dict[str, Any]) -> None:
    meta = result["meta"]
    d = result["delta"]
    sim = " [MODO SIMULACIÓN DRY-RUN]" if meta["dry_run"] else ""

    print("\n" + "=" * 78)
    print(f"  INFORME DELTA DE NORMALIZACIÓN EPUBNORM{sim}".center(78))
    print("=" * 78)
    print(f"  Carpeta:           {meta['folder']}")
    print(f"  Modo / Niveles:    {meta['mode'].upper()}  |  Niveles: L{', L'.join(map(str, meta['levels']))}  |  Tiempo: {meta['elapsed_seconds']:.2f}s")
    if meta["mode"] == "in_place" and not meta["dry_run"]:
        print(f"  Respaldo seguro:   Originales preservados en '{meta['folder']}\\ORIGINAL\\'")
    elif meta["mode"] == "mirror":
        print(f"  Carpeta espejo:    {meta['out_dir']}")
    print("-" * 78)
    print(f"  Libros procesados:           {d['total_books']:,}")
    lbl_norm = "Se normalizarían (L1-L3):" if meta["dry_run"] else "Normalizados (L1-L3):"
    print(f"  {lbl_norm:<28} {d['normalized_count']:,}")
    print(f"  Sin cambios necesarios:      {d['unchanged_count']:,}")
    print(f"  Renombrados (Nivel 4):       {d['renamed_count']:,}")
    print(f"  Duplicados movidos (L4):     {d['duplicates_moved_count']:,}")
    print(f"  Portadas minimalistas gen.:  {d['covers_generated_count']:,}")
    print(f"  Omitidos por seguridad/DRM:  {d['skipped_safety_count']:,} rollback | {d['skipped_drm_count']:,} DRM | {d['error_count']:,} err")
    pct_red = (d["issues_eliminated"] / max(1, d["total_issues_before"])) * 100.0
    print(f"  Fallos internos (L1-L3):     {d['total_issues_before']:,} -> {d['total_issues_after']:,}  (-{d['issues_eliminated']:,} / -{pct_red:.1f}%)")
    delta_mb = d["size_delta_bytes"] / (1024 * 1024)
    sign = "+" if delta_mb > 0 else ""
    print(f"  Tamaño total:                {bytes_to_human(d['size_before_bytes'])} -> {bytes_to_human(d['size_after_bytes'])} ({sign}{delta_mb:.2f} MB)")

    if d["rules_delta"]:
        print("\n  IMPACTO POR REGLA (ANTES -> DESPUÉS):")
        print(f"    {'CÓDIGO':<9} {'SEV.':<8} {'ANTES':>7} {'DESPUÉS':>8} {'CORREG.':>8}  REGLA")
        print("    " + "-" * 72)
        for r in d["rules_delta"][:25]:
            print(f"    {r['code']:<9} {r['severity']:<8} {r['before']:>7,} {r['after']:>8,} {r['fixed']:>8,}  {r['title'][:36]}")

    if result["renamed"]:
        print("\n  EJEMPLOS DE RENOMBRADO (Nivel 4):")
        for rn in result["renamed"][:8]:
            print(f"    • {rn['from_name']}")
            print(f"      -> {rn['to_name']}")
        if len(result["renamed"]) > 8:
            print(f"    ... y {len(result['renamed']) - 8:,} más (ver cambios_detalle.csv / informe_normalizacion.html).")

    print("=" * 78)


def export_delta_reports(result: Dict[str, Any], report_dir: Path) -> Dict[str, Path]:
    d = result["delta"]
    entries = result["entries"]
    out: Dict[str, Path] = {}

    # 1. CSV Delta por regla
    delta_csv = report_dir / "delta_reglas.csv"
    with open(delta_csv, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["Codigo", "Severidad", "Antes", "Despues", "Corregidos", "Titulo"])
        for r in d["rules_delta"]:
            w.writerow([r["code"], r["severity"], r["before"], r["after"], r["fixed"], r["title"]])
    out["delta_csv"] = delta_csv

    # 2. CSV detalle de cambios por libro
    changes_csv = report_dir / "cambios_detalle.csv"
    with open(changes_csv, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["Estado", "ArchivoOriginal", "ArchivoFinal", "FallosAntes", "FallosDespues", "CambiosAplicados", "NotaSeguridad"])
        for e in entries:
            w.writerow([
                e["status"],
                e["original_path"],
                e.get("planned_final_path") or e["final_path"],
                len(e.get("pre_issues", [])),
                len(e.get("post_issues", [])),
                " | ".join(e.get("changes", [])),
                e.get("safety_note", ""),
            ])
    out["changes_csv"] = changes_csv

    # 3. Panel HTML Delta interactivo
    html_path = report_dir / "informe_normalizacion.html"
    rows_r = []
    for r in d["rules_delta"]:
        rows_r.append(
            f"<tr><td><code>{html.escape(r['code'])}</code></td><td>{html.escape(r['severity'])}</td>"
            f"<td>{html.escape(r['title'])}</td><td class='num'>{r['before']:,}</td>"
            f"<td class='num'>{r['after']:,}</td><td class='num ok'>-{r['fixed']:,}</td></tr>"
        )

    rows_b = []
    for e in entries[:2000]:
        if not e.get("changes") and not e.get("safety_note"):
            continue
        chg_html = "".join(f"<li>{html.escape(c)}</li>" for c in e.get("changes", []))
        note_html = f"<div class='warn'>{html.escape(e['safety_note'])}</div>" if e.get("safety_note") else ""
        rows_b.append(
            f"<tr><td><code>{html.escape(e['status'])}</code></td>"
            f"<td><strong>{html.escape(Path(e['original_path']).name)}</strong>{note_html}</td>"
            f"<td class='num'>{len(e['pre_issues'])} &rarr; {len(e['post_issues'])}</td>"
            f"<td><ul>{chg_html}</ul></td></tr>"
        )

    meta = result["meta"]
    pct_red = (d["issues_eliminated"] / max(1, d["total_issues_before"])) * 100.0
    html_doc = f"""<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8"><title>EPUBnorm — Informe Delta</title>
<style>
  body{{margin:0;font-family:Segoe UI,system-ui,sans-serif;background:#0b1020;color:#e8eefc;}}
  .wrap{{max-width:1360px;margin:0 auto;padding:24px;}}
  h1{{margin:0 0 6px;font-size:24px;}} h2{{margin:26px 0 10px;color:#38bdf8;font-size:18px;}}
  .meta{{color:#95a4c8;font-size:13px;margin-bottom:18px;}}
  .kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(185px,1fr));gap:12px;}}
  .kpi{{background:#131b31;border:1px solid #263459;border-radius:12px;padding:14px;}}
  .kpi .lbl{{color:#95a4c8;font-size:12px;text-transform:uppercase;}} .kpi .val{{font-size:24px;font-weight:700;margin-top:4px;}}
  .panel{{background:#131b31;border:1px solid #263459;border-radius:12px;padding:14px;overflow-x:auto;}}
  table{{width:100%;border-collapse:collapse;font-size:13px;}} th,td{{padding:8px 10px;border-bottom:1px solid #263459;text-align:left;vertical-align:top;}}
  th{{color:#95a4c8;background:#192340;}} .num{{text-align:right;font-variant-numeric:tabular-nums;}}
  .ok{{color:#22c55e;font-weight:700;}} .warn{{color:#f97316;font-size:12px;margin-top:4px;}}
  code{{background:#0f172a;padding:2px 6px;border-radius:5px;color:#7dd3fc;}} ul{{margin:0;padding-left:16px;}}
</style></head><body><div class="wrap">
  <h1>EPUBnorm — Informe Delta Antes / Después {'(SIMULACIÓN DRY-RUN)' if meta['dry_run'] else ''}</h1>
  <div class="meta">Carpeta: <code>{html.escape(meta['folder'])}</code> · Modo: <strong>{html.escape(meta['mode'].upper())}</strong> · Niveles: L{', L'.join(map(str, meta['levels']))} · Tiempo: {meta['elapsed_seconds']:.2f}s</div>
  <div class="kpis">
    <div class="kpi"><div class="lbl">Libros Procesados</div><div class="val">{d['total_books']:,}</div></div>
    <div class="kpi"><div class="lbl">Normalizados (L1-L3)</div><div class="val" style="color:#22c55e">{d['normalized_count']:,}</div></div>
    <div class="kpi"><div class="lbl">Renombrados (L4)</div><div class="val" style="color:#38bdf8">{d['renamed_count']:,}</div></div>
    <div class="kpi"><div class="lbl">Portadas Minimalistas</div><div class="val" style="color:#eab308">{d['covers_generated_count']:,}</div></div>
    <div class="kpi"><div class="lbl">Fallos Eliminados</div><div class="val" style="color:#22c55e">-{d['issues_eliminated']:,} (-{pct_red:.1f}%)</div></div>
  </div>
  <h2>Impacto por Regla</h2>
  <div class="panel"><table><thead><tr><th>Código</th><th>Sev.</th><th>Regla</th><th class="num">Antes</th><th class="num">Después</th><th class="num">Corregidos</th></tr></thead><tbody>{''.join(rows_r)}</tbody></table></div>
  <h2>Detalle de Cambios por Libro</h2>
  <div class="panel"><table><thead><tr><th>Estado</th><th>Libro</th><th class="num">Fallos</th><th>Acciones Aplicadas</th></tr></thead><tbody>{''.join(rows_b) or '<tr><td colspan="4">Sin cambios</td></tr>'}</tbody></table></div>
</div></body></html>"""
    html_path.write_text(html_doc, encoding="utf-8")
    out["html"] = html_path
    return out
