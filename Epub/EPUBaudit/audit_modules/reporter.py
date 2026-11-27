"""
Generador de informes de auditoría EPUBaudit.
Produce:
  1. Resumen detallado en consola (severidad, categoría, top reglas y peores libros).
  2. CSVs en UTF-8 con BOM (para apertura perfecta con tildes en Excel de Windows):
     - resumen_reglas.csv
     - libros_resumen.csv
     - hallazgos_detalle.csv
     - duplicados.csv
  3. JSON estructurado (auditoria.json) preparado para la futura Fase 2 (normalizador).
  4. Panel HTML interactivo autocontenido en modo oscuro (informe_auditoria.html).
"""

import csv
import datetime
import html
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List

from .rules import (
    CATEGORY_NAMES,
    RULES_BY_CODE,
    SEVERITY_CRITICAL,
    SEVERITY_HIGH,
    SEVERITY_INFO,
    SEVERITY_LOW,
    SEVERITY_MEDIUM,
    SEVERITY_ORDER,
)
from .utils import bytes_to_human


def build_summary(audit_data: Dict[str, Any]) -> Dict[str, Any]:
    books = audit_data.get("books", [])
    total_books = len(books)
    total_size = sum(int(b.get("size_bytes", 0)) for b in books)

    books_clean = 0
    books_with_issues = 0
    books_critical = 0
    books_auto_fixable_only = 0

    rule_counts: Counter = Counter()
    severity_issue_counts: Counter = Counter()
    severity_book_counts: Dict[str, int] = {
        SEVERITY_CRITICAL: 0,
        SEVERITY_HIGH: 0,
        SEVERITY_MEDIUM: 0,
        SEVERITY_LOW: 0,
        SEVERITY_INFO: 0,
    }
    category_book_sets: Dict[str, set] = defaultdict(set)
    category_issue_counts: Counter = Counter()

    book_scores: List[Dict[str, Any]] = []
    weights = {
        SEVERITY_CRITICAL: 100,
        SEVERITY_HIGH: 30,
        SEVERITY_MEDIUM: 10,
        SEVERITY_LOW: 3,
        SEVERITY_INFO: 1,
    }

    for b in books:
        issues = b.get("issues", [])
        if not issues:
            books_clean += 1
            continue

        books_with_issues += 1
        book_sevs = set()
        score = 0
        all_fixable = True
        for iss in issues:
            code = iss["code"]
            rule = RULES_BY_CODE.get(code)
            sev = rule.severity if rule else SEVERITY_INFO
            cat = rule.category if rule else code.split("-")[0]
            if rule and not rule.auto_fixable:
                all_fixable = False

            rule_counts[code] += 1
            severity_issue_counts[sev] += 1
            category_issue_counts[cat] += 1
            category_book_sets[cat].add(b["file_path"])
            book_sevs.add(sev)
            score += weights.get(sev, 1)

        if SEVERITY_CRITICAL in book_sevs:
            books_critical += 1
        if all_fixable:
            books_auto_fixable_only += 1
        for sev in book_sevs:
            severity_book_counts[sev] = severity_book_counts.get(sev, 0) + 1

        max_sev = min(book_sevs, key=lambda s: SEVERITY_ORDER.get(s, 99))
        book_scores.append({
            "file_name": b["file_name"],
            "file_path": b["file_path"],
            "size_bytes": b.get("size_bytes", 0),
            "issue_count": len(issues),
            "max_severity": max_sev,
            "score": score,
            "codes": [i["code"] for i in issues],
        })

    book_scores.sort(key=lambda x: (-x["score"], -x["issue_count"], x["file_name"].lower()))

    rules_ranking = []
    for code, count in rule_counts.most_common():
        rule = RULES_BY_CODE.get(code)
        pct = (count / total_books * 100.0) if total_books else 0.0
        rules_ranking.append({
            "code": code,
            "category": rule.category if rule else code.split("-")[0],
            "severity": rule.severity if rule else SEVERITY_INFO,
            "title": rule.title if rule else code,
            "description": rule.description if rule else "",
            "auto_fixable": rule.auto_fixable if rule else False,
            "books_affected": count,
            "pct_library": round(pct, 2),
        })

    categories_summary = []
    for cat_code, cat_name in CATEGORY_NAMES.items():
        b_cnt = len(category_book_sets.get(cat_code, set()))
        categories_summary.append({
            "category": cat_code,
            "name": cat_name,
            "books_affected": b_cnt,
            "pct_library": round((b_cnt / total_books * 100.0) if total_books else 0.0, 2),
            "total_issues": int(category_issue_counts.get(cat_code, 0)),
        })

    dupes = audit_data.get("duplicates", {})
    exact_groups = dupes.get("exact_duplicate_groups", [])
    work_groups = dupes.get("work_duplicate_groups", [])

    return {
        "total_books": total_books,
        "total_size_bytes": total_size,
        "books_clean": books_clean,
        "books_with_issues": books_with_issues,
        "books_critical": books_critical,
        "books_auto_fixable_only": books_auto_fixable_only,
        "total_issues": sum(rule_counts.values()),
        "severity_issue_counts": dict(severity_issue_counts),
        "severity_book_counts": severity_book_counts,
        "categories_summary": categories_summary,
        "rules_ranking": rules_ranking,
        "worst_books": book_scores[:30],
        "exact_duplicate_groups_count": len(exact_groups),
        "exact_duplicate_extra_files": sum(g["count"] - 1 for g in exact_groups),
        "work_duplicate_groups_count": len(work_groups),
    }


def print_console_report(audit_data: Dict[str, Any], summary: Dict[str, Any]) -> None:
    meta = audit_data.get("meta", {})
    total = summary["total_books"]
    print("\n" + "=" * 78)
    print("  INFORME DE AUDITORÍA EPUBLIBRE (MODO 100% SOLO LECTURA)".center(78))
    print("=" * 78)
    print(f"  Carpeta:       {meta.get('folder')}")
    print(f"  Perfil:        {meta.get('profile', 'deep').upper()}  |  Recursivo: {'SÍ' if meta.get('recursive') else 'NO'}")
    print(f"  Tiempo total:  {meta.get('elapsed_seconds', 0):.2f} s  (Caché: {meta.get('cached_hits', 0):,} | Nuevos: {meta.get('newly_audited', 0):,})")
    if meta.get("interrupted"):
        print("  [!] AVISO: Escaneo interrumpido parcialmente; los resultados reflejan lo analizado.")
    print("-" * 78)

    if total == 0:
        print("  No se encontraron archivos .epub en la carpeta indicada.")
        print("=" * 78)
        return

    clean_pct = summary["books_clean"] / total * 100
    issues_pct = summary["books_with_issues"] / total * 100
    crit_pct = summary["books_critical"] / total * 100

    print(f"  Total libros auditados:      {total:,}  ({bytes_to_human(summary['total_size_bytes'])})")
    print(f"  Libros sin ningún hallazgo:  {summary['books_clean']:,}  ({clean_pct:.1f}%)")
    print(f"  Libros con algún hallazgo:   {summary['books_with_issues']:,}  ({issues_pct:.1f}%)")
    print(f"  Libros con fallo CRÍTICO:    {summary['books_critical']:,}  ({crit_pct:.1f}%)")
    print(f"  Hallazgos totales:           {summary['total_issues']:,}")
    print(f"  Reparables automáticamente:  {summary['books_auto_fixable_only']:,} libros (todos sus fallos son auto-fix)")
    print(f"  Duplicados binarios exactos: {summary['exact_duplicate_groups_count']:,} grupos ({summary['exact_duplicate_extra_files']:,} copias sobrantes)")
    print(f"  Duplicados obra / rev. EPL:  {summary['work_duplicate_groups_count']:,} grupos")

    print("\n  DISTRIBUCIÓN POR SEVERIDAD (libros afectados / hallazgos):")
    for sev in (SEVERITY_CRITICAL, SEVERITY_HIGH, SEVERITY_MEDIUM, SEVERITY_LOW, SEVERITY_INFO):
        b_cnt = summary["severity_book_counts"].get(sev, 0)
        i_cnt = summary["severity_issue_counts"].get(sev, 0)
        pct = b_cnt / total * 100
        print(f"    {sev:<9} -> {b_cnt:>7,} libros ({pct:5.1f}%) | {i_cnt:>8,} hallazgos")

    print("\n  DISTRIBUCIÓN POR CATEGORÍA:")
    for c in summary["categories_summary"]:
        print(f"    [{c['category']:<4}] {c['name']:<37} {c['books_affected']:>7,} libros ({c['pct_library']:5.1f}%) | {c['total_issues']:>7,} fallos")

    if summary["rules_ranking"]:
        print("\n  TOP REGLAS DETECTADAS EN TU COLECCIÓN:")
        print(f"    {'CÓDIGO':<9} {'SEV.':<8} {'LIBROS':>8} {'% BIB.':>7}  {'FIX':<4}  DESCRIPCIÓN")
        print("    " + "-" * 72)
        for r in summary["rules_ranking"][:25]:
            fix_lbl = "SÍ" if r["auto_fixable"] else "NO"
            print(f"    {r['code']:<9} {r['severity']:<8} {r['books_affected']:>8,} {r['pct_library']:6.1f}%  {fix_lbl:<4}  {r['title'][:38]}")

    if summary["worst_books"]:
        print("\n  TOP 10 LIBROS CON MÁS PROBLEMAS:")
        for idx, wb in enumerate(summary["worst_books"][:10], 1):
            codes_str = ", ".join(wb["codes"][:6])
            if len(wb["codes"]) > 6:
                codes_str += f" (+{len(wb['codes']) - 6})"
            print(f"    {idx:>2}. [{wb['max_severity']}] {wb['file_name'][:48]} ({wb['issue_count']} fallos: {codes_str})")

    print("=" * 78)


def export_reports(
    audit_data: Dict[str, Any],
    summary: Dict[str, Any],
    output_dir: Path,
    formats: List[str],
    html_max_rows: int = 5000,
) -> Dict[str, Path]:
    """Exporta informes en los formatos pedidos ('csv', 'json', 'html') y devuelve {clave: ruta}."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    generated: Dict[str, Path] = {}
    books = audit_data.get("books", [])

    if "json" in formats:
        json_path = output_dir / "auditoria.json"
        payload = {
            "meta": audit_data.get("meta", {}),
            "summary": summary,
            "duplicates": audit_data.get("duplicates", {}),
            "books": books,
        }
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        generated["json"] = json_path

    if "csv" in formats:
        # 1. Resumen por regla
        rules_csv = output_dir / "resumen_reglas.csv"
        with open(rules_csv, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow(["Codigo", "Categoria", "Severidad", "AutoReparable", "LibrosAfectados", "PorcentajeBiblioteca", "Titulo", "Descripcion"])
            for r in summary["rules_ranking"]:
                w.writerow([
                    r["code"], r["category"], r["severity"],
                    "SI" if r["auto_fixable"] else "NO",
                    r["books_affected"], f"{r['pct_library']:.2f}%",
                    r["title"], r["description"],
                ])
        generated["csv_rules"] = rules_csv

        # 2. Resumen por libro
        books_csv = output_dir / "libros_resumen.csv"
        with open(books_csv, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow([
                "Archivo", "Ruta", "TamanoKB", "VersionEPUB", "TituloOPF", "AutorOPF",
                "IdiomaOPF", "IdiomaDetectado", "ID_EPL", "Rev_EPL", "ISBN",
                "TienePortada", "NumGeneros", "PalabrasEst", "MaxCapKB",
                "NumFallos", "SeveridadMax", "Codigos",
            ])
            for b in books:
                m = b.get("meta", {})
                iss = b.get("issues", [])
                sevs = [RULES_BY_CODE[i["code"]].severity for i in iss if i["code"] in RULES_BY_CODE]
                max_sev = min(sevs, key=lambda s: SEVERITY_ORDER.get(s, 99)) if sevs else "OK"
                w.writerow([
                    b["file_name"],
                    b["file_path"],
                    round(int(b.get("size_bytes", 0)) / 1024.0, 1),
                    m.get("epub_version", ""),
                    m.get("title", ""),
                    " & ".join(m.get("authors") or []),
                    m.get("language", ""),
                    m.get("detected_language", ""),
                    m.get("epl_id", ""),
                    m.get("epl_rev", ""),
                    m.get("isbn", ""),
                    "SI" if m.get("has_cover") else "NO",
                    m.get("subjects_count", 0),
                    m.get("word_count_est", 0),
                    m.get("max_chapter_kb", 0.0),
                    len(iss),
                    max_sev,
                    ", ".join(i["code"] for i in iss),
                ])
        generated["csv_books"] = books_csv

        # 3. Detalle plano de cada hallazgo
        detail_csv = output_dir / "hallazgos_detalle.csv"
        with open(detail_csv, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow(["Severidad", "Categoria", "Codigo", "AutoReparable", "Archivo", "Ruta", "Detalle"])
            for b in books:
                for i in b.get("issues", []):
                    rule = RULES_BY_CODE.get(i["code"])
                    w.writerow([
                        rule.severity if rule else SEVERITY_INFO,
                        rule.category if rule else i["code"].split("-")[0],
                        i["code"],
                        "SI" if (rule and rule.auto_fixable) else "NO",
                        b["file_name"],
                        b["file_path"],
                        i.get("detail", ""),
                    ])
        generated["csv_detail"] = detail_csv

        # 4. Duplicados
        dupes_csv = output_dir / "duplicados.csv"
        dupes = audit_data.get("duplicates", {})
        with open(dupes_csv, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow(["Tipo", "ClaveGrupo", "NumCopias", "NotaOSugerido", "Archivos"])
            for g in dupes.get("exact_duplicate_groups", []):
                w.writerow([g["type"], g["key"], g["count"], f"{g['size_bytes']} bytes", " | ".join(g["files"])])
            for g in dupes.get("work_duplicate_groups", []):
                note = g.get("suggested_keep") or g.get("note") or ""
                w.writerow([g["type"], g["key"], g["count"], note, " | ".join(g["files"])])
        generated["csv_dupes"] = dupes_csv

    if "html" in formats:
        html_path = output_dir / "informe_auditoria.html"
        html_content = _render_html_report(audit_data, summary, html_max_rows=html_max_rows)
        with open(html_path, "w", encoding="utf-8") as f:
            f.write(html_content)
        generated["html"] = html_path

    return generated


def _render_html_report(
    audit_data: Dict[str, Any],
    summary: Dict[str, Any],
    html_max_rows: int = 5000,
) -> str:
    meta = audit_data.get("meta", {})
    books = audit_data.get("books", [])
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # Preparar datos ligeros para la tabla interactiva (priorizando libros con fallos más graves)
    rows_data = []
    for b in books:
        iss = b.get("issues", [])
        if not iss:
            continue
        sevs = [RULES_BY_CODE[i["code"]].severity for i in iss if i["code"] in RULES_BY_CODE]
        max_sev = min(sevs, key=lambda s: SEVERITY_ORDER.get(s, 99)) if sevs else SEVERITY_INFO
        rows_data.append({
            "fn": b["file_name"],
            "fp": b["file_path"],
            "kb": round(int(b.get("size_bytes", 0)) / 1024.0, 1),
            "sev": max_sev,
            "ord": SEVERITY_ORDER.get(max_sev, 99),
            "cnt": len(iss),
            "iss": iss,
        })
    rows_data.sort(key=lambda r: (r["ord"], -r["cnt"], r["fn"].lower()))
    truncated_note = ""
    if len(rows_data) > html_max_rows:
        truncated_note = f"Mostrando los {html_max_rows:,} libros con mayor severidad de {len(rows_data):,} afectados (consulta los CSV/JSON para el 100%)."
        rows_data = rows_data[:html_max_rows]

    rules_rows_html = []
    for r in summary["rules_ranking"]:
        sev_cls = r["severity"].lower()
        bar_w = min(100.0, max(1.0, r["pct_library"]))
        fix_badge = '<span class="badge fix">Auto-Fix</span>' if r["auto_fixable"] else '<span class="badge manual">Revisión</span>'
        rules_rows_html.append(
            f"<tr class='rule-row' data-code='{html.escape(r['code'])}' onclick=\"filterByRule('{html.escape(r['code'])}')\">"
            f"<td><code>{html.escape(r['code'])}</code></td>"
            f"<td><span class='badge {sev_cls}'>{html.escape(r['severity'])}</span></td>"
            f"<td>{html.escape(r['title'])}<div class='sub'>{html.escape(r['description'])}</div></td>"
            f"<td>{fix_badge}</td>"
            f"<td class='num'>{r['books_affected']:,}</td>"
            f"<td><div class='bar-wrap'><div class='bar {sev_cls}' style='width:{bar_w:.1f}%'></div><span>{r['pct_library']:.1f}%</span></div></td>"
            f"</tr>"
        )

    cat_cards_html = []
    for c in summary["categories_summary"]:
        cat_cards_html.append(
            f"<div class='cat-card'>"
            f"<div class='cat-head'><span>{html.escape(c['category'])}</span><strong>{c['books_affected']:,}</strong></div>"
            f"<div class='cat-name'>{html.escape(c['name'])}</div>"
            f"<div class='sub'>{c['pct_library']:.1f}% de la biblioteca · {c['total_issues']:,} hallazgos</div>"
            f"</div>"
        )

    # Serializar filas de libros de forma segura para script inline
    safe_json_rows = json.dumps(rows_data, ensure_ascii=False).replace("</", "<\\/")
    rule_options = "".join(
        f"<option value='{html.escape(r['code'])}'>{html.escape(r['code'])} — {html.escape(r['title'])} ({r['books_affected']:,})</option>"
        for r in summary["rules_ranking"]
    )

    return f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>EPUBaudit — Informe de Auditoría</title>
<style>
  :root {{
    --bg:#0b1020; --panel:#131b31; --panel2:#192340; --border:#263459;
    --text:#e8eefc; --muted:#95a4c8; --accent:#38bdf8;
    --critico:#ef4444; --alto:#f97316; --medio:#eab308; --bajo:#38bdf8; --info:#94a3b8; --ok:#22c55e;
  }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:Segoe UI,system-ui,-apple-system,sans-serif; background:var(--bg); color:var(--text); line-height:1.45; }}
  .wrap {{ max-width:1400px; margin:0 auto; padding:24px; }}
  h1 {{ margin:0 0 6px; font-size:26px; }}
  h2 {{ margin:28px 0 12px; font-size:18px; color:var(--accent); }}
  .meta {{ color:var(--muted); font-size:13px; margin-bottom:20px; }}
  .kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(190px,1fr)); gap:12px; margin-bottom:20px; }}
  .kpi {{ background:var(--panel); border:1px solid var(--border); border-radius:12px; padding:14px 16px; }}
  .kpi .lbl {{ color:var(--muted); font-size:12px; text-transform:uppercase; letter-spacing:.5px; }}
  .kpi .val {{ font-size:26px; font-weight:700; margin-top:4px; }}
  .kpi .sub {{ font-size:12px; color:var(--muted); margin-top:2px; }}
  .cats {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(240px,1fr)); gap:10px; }}
  .cat-card {{ background:var(--panel); border:1px solid var(--border); border-radius:10px; padding:12px 14px; }}
  .cat-head {{ display:flex; justify-content:space-between; align-items:center; font-size:13px; color:var(--accent); }}
  .cat-head strong {{ font-size:18px; color:var(--text); }}
  .cat-name {{ font-weight:600; margin:3px 0; font-size:14px; }}
  .sub {{ font-size:12px; color:var(--muted); }}
  .panel {{ background:var(--panel); border:1px solid var(--border); border-radius:12px; padding:16px; overflow-x:auto; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th, td {{ padding:9px 10px; border-bottom:1px solid var(--border); text-align:left; vertical-align:top; }}
  th {{ color:var(--muted); font-weight:600; font-size:12px; text-transform:uppercase; background:var(--panel2); position:sticky; top:0; }}
  tr.rule-row {{ cursor:pointer; }}
  tr.rule-row:hover {{ background:rgba(56,189,248,.08); }}
  .num {{ text-align:right; font-variant-numeric:tabular-nums; font-weight:600; }}
  code {{ background:#0f172a; padding:2px 6px; border-radius:5px; font-size:12px; color:#7dd3fc; }}
  .badge {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:11px; font-weight:700; }}
  .badge.critico {{ background:rgba(239,68,68,.2); color:#fca5a5; border:1px solid var(--critico); }}
  .badge.alto {{ background:rgba(249,115,22,.2); color:#fdba74; border:1px solid var(--alto); }}
  .badge.medio {{ background:rgba(234,179,8,.18); color:#fde047; border:1px solid var(--medio); }}
  .badge.bajo {{ background:rgba(56,189,248,.18); color:#7dd3fc; border:1px solid var(--bajo); }}
  .badge.info {{ background:rgba(148,163,184,.18); color:#cbd5e1; border:1px solid var(--info); }}
  .badge.fix {{ background:rgba(34,197,94,.18); color:#86efac; }}
  .badge.manual {{ background:rgba(148,163,184,.14); color:#cbd5e1; }}
  .bar-wrap {{ display:flex; align-items:center; gap:8px; min-width:130px; }}
  .bar {{ height:8px; border-radius:4px; background:var(--accent); }}
  .bar.critico {{ background:var(--critico); }} .bar.alto {{ background:var(--alto); }}
  .bar.medio {{ background:var(--medio); }} .bar.bajo {{ background:var(--bajo); }} .bar.info {{ background:var(--info); }}
  .controls {{ display:flex; flex-wrap:wrap; gap:10px; margin-bottom:12px; align-items:center; }}
  input, select, button {{ background:var(--panel2); color:var(--text); border:1px solid var(--border); border-radius:8px; padding:8px 10px; font-size:13px; }}
  input {{ min-width:260px; flex:1; }}
  button {{ cursor:pointer; }} button:hover {{ border-color:var(--accent); }}
  .iss-list {{ margin:0; padding-left:16px; }}
  .iss-list li {{ margin:2px 0; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>EPUBaudit — Informe de Auditoría de Biblioteca</h1>
  <div class="meta">
    Carpeta: <code>{html.escape(str(meta.get('folder','')))}</code> ·
    Perfil: <strong>{html.escape(str(meta.get('profile','deep')).upper())}</strong> ·
    Generado: {now_str} · Tiempo: {meta.get('elapsed_seconds', 0):.2f}s ·
    <strong>100% Solo Lectura (originales intactos)</strong>
  </div>

  <div class="kpis">
    <div class="kpi"><div class="lbl">Libros Auditados</div><div class="val">{summary['total_books']:,}</div><div class="sub">{bytes_to_human(summary['total_size_bytes'])}</div></div>
    <div class="kpi"><div class="lbl">Libros Limpios</div><div class="val" style="color:var(--ok)">{summary['books_clean']:,}</div><div class="sub">{(summary['books_clean']/max(1,summary['total_books'])*100):.1f}% sin hallazgos</div></div>
    <div class="kpi"><div class="lbl">Con Fallos</div><div class="val" style="color:var(--medio)">{summary['books_with_issues']:,}</div><div class="sub">{summary['total_issues']:,} hallazgos totales</div></div>
    <div class="kpi"><div class="lbl">Fallos Críticos</div><div class="val" style="color:var(--critico)">{summary['books_critical']:,}</div><div class="sub">ZIP/OPF/DRM/Spine rotos</div></div>
    <div class="kpi"><div class="lbl">Duplicados</div><div class="val" style="color:var(--accent)">{summary['exact_duplicate_groups_count'] + summary['work_duplicate_groups_count']:,}</div><div class="sub">{summary['exact_duplicate_groups_count']:,} binarios · {summary['work_duplicate_groups_count']:,} obra/EPL</div></div>
  </div>

  <h2>Resumen por Categoría</h2>
  <div class="cats">{''.join(cat_cards_html)}</div>

  <h2>Volumen por Tipo de Fallo (clic en una fila para filtrar libros abajo)</h2>
  <div class="panel">
    <table>
      <thead><tr><th>Código</th><th>Severidad</th><th>Regla</th><th>Tipo</th><th class="num">Libros</th><th>% Biblioteca</th></tr></thead>
      <tbody>{''.join(rules_rows_html) or '<tr><td colspan="6">¡Sin fallos detectados!</td></tr>'}</tbody>
    </table>
  </div>

  <h2>Explorador de Libros Afectados</h2>
  <div class="sub" style="margin-bottom:8px">{html.escape(truncated_note)}</div>
  <div class="panel">
    <div class="controls">
      <input id="q" type="text" placeholder="Buscar por título, autor, ruta o detalle..." oninput="renderTable()">
      <select id="sevFilter" onchange="renderTable()">
        <option value="">Todas las severidades</option>
        <option value="CRITICO">CRÍTICO</option>
        <option value="ALTO">ALTO</option>
        <option value="MEDIO">MEDIO</option>
        <option value="BAJO">BAJO</option>
        <option value="INFO">INFO</option>
      </select>
      <select id="ruleFilter" onchange="renderTable()">
        <option value="">Todas las reglas</option>
        {rule_options}
      </select>
      <button onclick="resetFilters()">Limpiar filtros</button>
      <span id="counter" class="sub"></span>
    </div>
    <table>
      <thead><tr><th>Sev.</th><th>Archivo</th><th class="num">KB</th><th>Hallazgos</th></tr></thead>
      <tbody id="booksBody"></tbody>
    </table>
  </div>
</div>
<script>
const BOOKS = {safe_json_rows};
function esc(s){{return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');}}
function filterByRule(code){{
  document.getElementById('ruleFilter').value = code;
  renderTable();
  document.getElementById('booksBody').scrollIntoView({{behavior:'smooth', block:'start'}});
}}
function resetFilters(){{
  document.getElementById('q').value='';
  document.getElementById('sevFilter').value='';
  document.getElementById('ruleFilter').value='';
  renderTable();
}}
function renderTable(){{
  const q = document.getElementById('q').value.trim().toLowerCase();
  const sev = document.getElementById('sevFilter').value;
  const rule = document.getElementById('ruleFilter').value;
  const filtered = BOOKS.filter(b => {{
    if (sev && b.sev !== sev) return false;
    if (rule && !b.iss.some(i => i.code === rule)) return false;
    if (q) {{
      const hay = (b.fn + ' ' + b.fp + ' ' + b.iss.map(i => i.code + ' ' + i.detail).join(' ')).toLowerCase();
      if (!hay.includes(q)) return false;
    }}
    return true;
  }});
  const limit = 300;
  const slice = filtered.slice(0, limit);
  document.getElementById('counter').textContent = filtered.length.toLocaleString() + ' libros encontrados' + (filtered.length > limit ? ' (mostrando primeros ' + limit + ')' : '');
  const htmlRows = slice.map(b => {{
    const items = b.iss.map(i => '<li><code>' + esc(i.code) + '</code> ' + esc(i.detail) + '</li>').join('');
    return '<tr>'
      + '<td><span class="badge ' + b.sev.toLowerCase() + '">' + esc(b.sev) + '</span></td>'
      + '<td><strong>' + esc(b.fn) + '</strong><div class="sub">' + esc(b.fp) + '</div></td>'
      + '<td class="num">' + b.kb + '</td>'
      + '<td><ul class="iss-list">' + items + '</ul></td>'
      + '</tr>';
  }}).join('');
  document.getElementById('booksBody').innerHTML = htmlRows || '<tr><td colspan="4" class="sub">Sin coincidencias con el filtro actual.</td></tr>';
}}
renderTable();
</script>
</body>
</html>
"""
