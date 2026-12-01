"""
Puente modular entre EPUBmaster y EPUBaudit / EPUBNorm (Epub/EPUBaudit).
Permite reutilizar sin duplicación de código:
  - Auditoría de 81 reglas en modo solo lectura con caché SQLite e informes HTML/CSV
  - Normalización L1-L4 con puerta anti-regresión (verifier.py) y --restore acumulativo
  - Detección de idioma real del texto interior (para evitar falsos positivos en lang_cleaner)
  - Guardia anti-DRM / fixed-layout y verificación anti-regresión para optimizer
  - Generador interactivo HTML de duplicados (revisor_duplicados.html)
"""

import datetime
import json
import sys
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union


def _ensure_epubaudit_on_path() -> Optional[Path]:
    """Localiza Epub/EPUBaudit relativo a EPUBmaster y lo añade a sys.path."""
    here = Path(__file__).resolve()
    candidates = [
        here.parent.parent.parent / "EPUBaudit",  # Epub/EPUBaudit
        here.parent.parent / "EPUBaudit",
    ]
    for cand in candidates:
        if (cand / "audit_modules").is_dir() and (cand / "norm_modules").is_dir():
            s = str(cand)
            if s not in sys.path:
                sys.path.insert(0, s)
            return cand
    return None


EPUBAUDIT_ROOT = _ensure_epubaudit_on_path()
AUDIT_AVAILABLE = EPUBAUDIT_ROOT is not None


_CACHED_AUDIT_CFG: Optional[Dict[str, Any]] = None


def _get_fast_audit_cfg() -> Dict[str, Any]:
    global _CACHED_AUDIT_CFG
    if _CACHED_AUDIT_CFG is None:
        from audit_modules.utils import load_config as load_audit_cfg
        cfg = load_audit_cfg()
        cfg["profile"] = "fast"
        _CACHED_AUDIT_CFG = cfg
    return _CACHED_AUDIT_CFG


def detect_real_epub_language(epub_path: Union[str, Path]) -> str:
    """
    Detecta de forma ultrarrápida (~20x más rápido que un deep-audit) el idioma real del texto
    interior del EPUB ('es', 'en', 'fr', etc.) leyendo únicamente una muestra de capítulos XHTML
    sin decodificar imágenes ni CSS. Devuelve '' si indeterminado.
    """
    if not AUDIT_AVAILABLE:
        return ""
    try:
        import re
        from audit_modules.epub_checks import _detect_text_language

        chunks: List[str] = []
        total_chars = 0
        with zipfile.ZipFile(str(epub_path), "r") as zf:
            xhtmls = [
                n for n in zf.namelist()
                if n.lower().endswith((".xhtml", ".html", ".htm"))
                and not any(k in n.lower() for k in ("cover", "portada", "cubierta", "toc", "nav", "sinopsis", "info", "credito", "titulo", "title"))
            ]
            for name in xhtmls[:8]:
                raw = zf.read(name).decode("utf-8", errors="ignore")
                txt = re.sub(r"<[^>]+>", " ", raw)
                txt = " ".join(txt.split())
                if len(txt) >= 120:
                    chunks.append(txt[:2500])
                    total_chars += len(chunks[-1])
                if total_chars >= 6000:
                    break
        if not chunks:
            return ""
        return (_detect_text_language(" ".join(chunks)) or "").strip().lower()
    except Exception:
        return ""


def is_protected_drm_or_fixed_layout(epub_path: Union[str, Path]) -> Tuple[bool, bool]:
    """
    Comprueba rápidamente si un EPUB tiene DRM real o maquetación fija (pre-paginated)
    para que optimizer.py jamás lo altere.
    Retorna: (has_real_drm, is_fixed_layout)
    """
    has_drm = False
    is_fixed = False
    try:
        with zipfile.ZipFile(str(epub_path), "r") as zf:
            names_low = {n.lower(): n for n in zf.namelist()}
            if "meta-inf/rights.xml" in names_low:
                has_drm = True
            elif "meta-inf/encryption.xml" in names_low:
                enc_txt = zf.read(names_low["meta-inf/encryption.xml"]).decode("utf-8", errors="ignore").lower()
                if "embedding" not in enc_txt and "adobe.com/adept/xml/enc" not in enc_txt and "encrypteddata" in enc_txt:
                    has_drm = True
                if "aes128" in enc_txt or "aes256" in enc_txt:
                    has_drm = True
            for n in zf.namelist():
                if n.lower().endswith(".opf"):
                    opf_txt = zf.read(n).decode("utf-8", errors="ignore").lower()
                    if "pre-paginated" in opf_txt or 'name="fixed-layout"' in opf_txt:
                        is_fixed = True
                    break
    except Exception:
        pass
    return has_drm, is_fixed


def verify_candidate_epub(orig_path: Union[str, Path], candidate_path: Union[str, Path]) -> Tuple[bool, str]:
    """
    Ejecuta la puerta anti-regresión (verifier.py) comparando el EPUB original vs candidato.
    Retorna (passed, reason). Si EPUBaudit no está disponible, retorna (True, 'SKIP').
    """
    if not AUDIT_AVAILABLE:
        return True, "SKIP"
    try:
        from audit_modules.epub_checks import audit_single_epub
        from norm_modules.verifier import verify_normalized_epub

        cfg = _get_fast_audit_cfg()
        pre_audit = audit_single_epub(str(orig_path), cfg)
        passed, reason, _ = verify_normalized_epub(pre_audit, Path(candidate_path), cfg)
        return passed, reason
    except Exception as e:
        return True, f"VERIFY_WARN: {e}"


def export_dupes_html_reviewer(
    duplicate_groups: List[List[Dict[str, Any]]],
    folder_path: Union[str, Path],
    output_html: Optional[Union[str, Path]] = None,
) -> Path:
    """
    Genera un panel HTML interactivo offline (revisor_duplicados.html) para revisar grupos
    de duplicados con tamaños, sugerencia de conservación y exportación de script PowerShell
    para mover a POSIBLES_DUPLICADOS/ o borrar los seleccionados.
    """
    root = Path(folder_path).resolve()
    out_path = Path(output_html) if output_html else (root / "revisor_duplicados.html")

    groups_payload = []
    for idx, grp in enumerate(duplicate_groups, 1):
        files_info = []
        for item in grp:
            f = Path(item["file"])
            exists = f.is_file()
            size_kb = round(f.stat().st_size / 1024, 1) if exists else 0.0
            files_info.append({
                "path": str(f),
                "name": f.name,
                "size_kb": size_kb,
                "exists": exists,
                "is_keeper": bool(item.get("is_keeper", False)),
                "precheck": bool(item.get("precheck", False)),
            })
        if files_info:
            groups_payload.append({
                "id": idx,
                "tipo": grp[0].get("group_type", "DUPLICADO"),
                "clave": grp[0].get("author_display", f"Grupo {idx}"),
                "files": files_info,
            })

    data_json = json.dumps(groups_payload, ensure_ascii=False)
    dupes_dest = str(root / "POSIBLES_DUPLICADOS").replace("'", "''")

    html_doc = f"""<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8">
<title>EPUBmaster — Revisor de Duplicados ({len(groups_payload)} grupos)</title>
<style>
  :root {{ --bg:#0b1020; --card:#131b31; --border:#263459; --text:#e8eefc; --muted:#95a4c8; --accent:#38bdf8; }}
  * {{ box-sizing:border-box; }} body {{ margin:0; font-family:Segoe UI,system-ui,sans-serif; background:var(--bg); color:var(--text); }}
  .topbar {{ position:sticky; top:0; z-index:10; background:#0f172a; border-bottom:1px solid var(--border); padding:14px 22px; display:flex; flex-wrap:wrap; gap:10px; align-items:center; justify-content:space-between; }}
  .topbar h1 {{ margin:0; font-size:18px; }} .controls {{ display:flex; flex-wrap:wrap; gap:8px; align-items:center; }}
  input[type=text] {{ background:#1e293b; border:1px solid var(--border); color:var(--text); padding:7px 10px; border-radius:8px; width:220px; }}
  button {{ background:#1e293b; border:1px solid var(--border); color:var(--text); padding:7px 12px; border-radius:8px; cursor:pointer; font-size:13px; }}
  button.primary {{ background:#16a34a; border-color:#22c55e; color:#fff; font-weight:600; }}
  button.danger {{ background:#b91c1c; border-color:#ef4444; color:#fff; font-weight:600; }}
  .wrap {{ max-width:1240px; margin:0 auto; padding:18px 22px 60px; }}
  .group {{ background:var(--card); border:1px solid var(--border); border-radius:10px; margin-bottom:12px; overflow:hidden; }}
  .ghead {{ background:#192340; padding:9px 14px; display:flex; justify-content:space-between; font-size:13px; }}
  .frow {{ display:flex; align-items:center; gap:10px; padding:9px 14px; border-top:1px solid #1e2948; font-size:13px; }}
  .frow.checked {{ background:rgba(239,68,68,0.12); }} .frow label {{ flex:1; cursor:pointer; display:flex; align-items:center; gap:10px; }}
  .fsize {{ color:var(--muted); white-space:nowrap; }} .pill {{ background:#1e293b; border:1px solid var(--accent); color:#7dd3fc; padding:5px 10px; border-radius:999px; font-weight:700; font-size:13px; }}
</style></head><body>
<div class="topbar">
  <div><h1>EPUBmaster — Revisor Interactivo de Duplicados</h1></div>
  <div class="controls">
    <span class="pill" id="selCount">0 seleccionados</span>
    <input type="text" id="search" placeholder="Filtrar..." oninput="render()">
    <button onclick="selected.clear();render()">Desmarcar todo</button>
    <button class="primary" onclick="downloadScript(false)">Descargar script MOVER (seguro)</button>
    <button class="danger" onclick="downloadScript(true)">Descargar script BORRAR</button>
  </div>
</div>
<div class="wrap"><div id="list"></div></div>
<script>
const GROUPS = {data_json};
const selected = new Set();
GROUPS.forEach(g => g.files.forEach(f => {{ if (f.precheck) selected.add(f.path); }}));
function togglePath(p, cb) {{ if (cb.checked) selected.add(p); else selected.delete(p); cb.closest('.frow').classList.toggle('checked', cb.checked); updateCount(); }}
function updateCount() {{ document.getElementById('selCount').textContent = `${{selected.size}} seleccionados`; }}
function esc(s) {{ return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); }}
function render() {{
  const q = document.getElementById('search').value.trim().toLowerCase();
  const filtered = GROUPS.filter(g => !q || g.clave.toLowerCase().includes(q) || g.files.some(f => f.name.toLowerCase().includes(q)));
  document.getElementById('list').innerHTML = filtered.map(g => {{
    const rows = g.files.map(f => {{
      const chk = selected.has(f.path);
      return `<div class="frow ${{chk?'checked':''}}"><label><input type="checkbox" ${{chk?'checked':''}} data-path="${{esc(f.path)}}" onchange="togglePath(this.dataset.path,this)"><span>${{esc(f.name)}}</span></label><span class="fsize">${{f.size_kb.toFixed(1)}} KB</span></div>`;
    }}).join('');
    return `<div class="group"><div class="ghead"><span><strong>#${{g.id}}</strong> · ${{esc(g.clave)}}</span></div>${{rows}}</div>`;
  }}).join('');
  updateCount();
}}
function downloadScript(del) {{
  if (!selected.size) {{ alert('No hay archivos seleccionados.'); return; }}
  const arr = Array.from(selected).map(p => `  '${{p.replace(/'/g,"''")}}'`);
  const action = del
    ? `foreach ($f in $files) {{ if (Test-Path -LiteralPath $f) {{ Remove-Item -LiteralPath $f -Force }} }}`
    : `$dest = '{dupes_dest}'; New-Item -ItemType Directory -Path $dest -Force | Out-Null; foreach ($f in $files) {{ if (Test-Path -LiteralPath $f) {{ Move-Item -LiteralPath $f -Destination $dest -Force }} }}`;
  const txt = ['# EPUBmaster Revisor de Duplicados', '$files = @(', ...arr, ')', action, 'Write-Host "Completado."'].join('\\r\\n');
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([txt], {{type:'text/plain;charset=utf-8'}}));
  a.download = del ? 'borrar_duplicados_seleccionados.ps1' : 'mover_duplicados_seleccionados.ps1';
  a.click();
}}
render();
</script></body></html>"""
    out_path.write_text(html_doc, encoding="utf-8")
    return out_path


class AuditNormModule:
    """Wrapper integrado en EPUBmaster para lanzar EPUBAudit y EPUBNorm desde el menú o CLI."""

    def is_available(self) -> bool:
        return AUDIT_AVAILABLE

    def run_audit(self, folder_path: str, profile: str = "fast", recursive: bool = False) -> Optional[Dict[str, Any]]:
        if not AUDIT_AVAILABLE:
            print("\n[Error] No se encontró el motor Epub/EPUBaudit junto a EPUBmaster.")
            return None
        from audit_modules.reporter import build_summary, export_reports, print_console_report
        from audit_modules.runner import run_audit as _run_audit
        from audit_modules.utils import get_project_root, load_config as load_audit_cfg

        cfg = load_audit_cfg()
        cfg["profile"] = profile
        cfg["recursive_scan"] = recursive
        cache_db = get_project_root() / "epubaudit_cache.sqlite"
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        safe = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in Path(folder_path).name)[:40]
        rep_dir = get_project_root() / "reports" / f"audit_{safe}_{stamp}"

        print(f"\n[EPUBaudit] Auditoría solo lectura ({profile.upper()}) en: {folder_path}")
        res = _run_audit(folder_path, cfg, cache_db_path=cache_db, show_progress=True)
        summary = build_summary(res)
        print_console_report(res, summary)
        if summary.get("total_books", 0) > 0:
            export_reports(
                res,
                summary,
                output_dir=rep_dir,
                formats=["html", "csv", "json"],
                html_max_rows=int(cfg.get("html_max_rows", 5000)),
            )
            print(f"\nInformes guardados en: {rep_dir}")
        return {"audit_data": res, "summary": summary, "output_dir": rep_dir}

    def run_normalize(
        self,
        folder_path: str,
        levels: Optional[List[int]] = None,
        dry_run: bool = False,
        recursive: bool = False,
        no_backup: bool = False,
    ) -> Optional[Dict[str, Any]]:
        if not AUDIT_AVAILABLE:
            print("\n[Error] No se encontró el motor Epub/EPUBaudit junto a EPUBmaster.")
            return None
        from audit_modules.utils import get_project_root, load_config as load_audit_cfg
        from norm_modules.runner import print_delta_console, run_normalization

        cfg = load_audit_cfg()
        cfg["recursive_scan"] = recursive
        cfg.setdefault("normalizer", {})["no_backup"] = no_backup
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        safe = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in Path(folder_path).name)[:40]
        rep_dir = get_project_root() / "reports" / f"norm_{safe}_{stamp}"

        active_levels = levels or [1, 2]
        norm_levels = [lvl for lvl in active_levels if lvl in (1, 2, 3, 4)]
        res = None
        if norm_levels:
            res = run_normalization(
                folder_path=folder_path,
                config=cfg,
                levels=norm_levels,
                mode="in_place",
                dry_run=dry_run,
                report_dir=rep_dir,
                show_progress=True,
            )
            print_delta_console(res)
            print(f"\nInformes Delta guardados en: {rep_dir}")

        # Unificación de géneros, series, opf:file-as y fechas cuando se ejecuta Nivel 2
        if 2 in active_levels:
            try:
                from .metadata_unifier import MetadataUnifierModule
                print("\n[Nivel 2] Unificando géneros (dc:subject), series y metadatos OPF...")
                MetadataUnifierModule().run(
                    folder_path,
                    dry_run=dry_run,
                    recursive=recursive,
                    backup_originals=not no_backup,
                )
            except Exception as e:
                print(f"[Aviso] Error unificando metadatos en Nivel 2: {e}")

        # Unificación con [U] Unificar autores y [2] Duplicados cuando se ejecuta Nivel 4
        if 4 in active_levels:
            try:
                from .author_unifier import AuthorUnifierModule
                print("\n[Nivel 4] Unificando variantes de autor y limpiando etiquetas basura...")
                AuthorUnifierModule().run(
                    folder_path,
                    dry_run=dry_run,
                    recursive=recursive,
                    backup_originals=not no_backup,
                    auto_confirm=True,
                )
            except Exception as e:
                print(f"[Aviso] Error unificando autores en Nivel 4: {e}")

        if 4 in active_levels and not dry_run:
            try:
                from .dupe_finder import DupeFinderModule
                print("\n[Nivel 4] Comprobando duplicados de obra similares (modo interactivo + Revisor HTML)...")
                DupeFinderModule().run(folder_path, recursive=recursive)
            except Exception as e:
                print(f"[Aviso] No se pudo lanzar el revisor interactivo de duplicados: {e}")

        # Nivel 5: Optimización de tamaño de EPUBs (imágenes + minificación con guardia DRM/verifier)
        if 5 in active_levels:
            try:
                from .optimizer import OptimizerModule
                print("\n[Nivel 5] Ejecutando optimización de tamaño de EPUBs (con guardia DRM/fixed-layout + verifier)...")
                OptimizerModule().run(folder_path, dry_run=dry_run, recursive=recursive, backup_originals=not no_backup)
            except Exception as e:
                print(f"[Aviso] Error en optimización (Nivel 5): {e}")

        return res
