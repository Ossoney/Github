"""
EPUBaudit — Motor de Auditoría Masiva de Bibliotecas EPUB / ePubLibre (100% Solo Lectura).
Proyecto independiente diseñado para diagnosticar volúmenes reales de fallos manteniendo
siempre intactos los archivos originales, con posibilidad de integrarse en EPUBmaster.
"""

import argparse
import datetime
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from audit_modules import ENGINE_VERSION
from audit_modules.cache_db import AuditCacheDB
from audit_modules.reporter import build_summary, export_reports, print_console_report
from audit_modules.rules import CATEGORY_NAMES, RULES_BY_CODE, RULES_LIST
from audit_modules.runner import run_audit
from audit_modules.utils import (
    clear_screen,
    get_project_root,
    input_path,
    load_config,
    print_banner,
    save_config,
)


class EPUBAuditApp:
    def __init__(self, folder_path: Optional[str] = None):
        self.config: Dict[str, Any] = load_config()
        self.folder_path: str = folder_path or self.config.get("last_folder", "")
        self.project_root: Path = get_project_root()
        self.cache_db_path: Path = self.project_root / "epubaudit_cache.sqlite"
        self.last_audit_data: Optional[Dict[str, Any]] = None
        self.last_summary: Optional[Dict[str, Any]] = None

    def _reports_subdir(self) -> Path:
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        folder_label = Path(self.folder_path).name or "biblioteca"
        safe_label = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in folder_label)[:40]
        return self.project_root / "reports" / f"audit_{safe_label}_{stamp}"

    def select_folder(self) -> None:
        clear_screen()
        print_banner("EPUBAUDIT — SELECCIÓN DE BIBLIOTECA (SOLO LECTURA)")
        print("Este programa NUNCA modifica, renombra ni borra tus archivos EPUB originales.")
        default_hint = f" [Actual: {self.folder_path}]" if self.folder_path else ""
        chosen = input_path(f"\nRuta de la carpeta con los EPUBs{default_hint}: ", default_value=self.folder_path)
        self.folder_path = chosen
        self.config["last_folder"] = chosen
        save_config(self.config)

    def execute_audit(
        self,
        output_dir: Optional[Path] = None,
        formats: Optional[List[str]] = None,
        limit: Optional[int] = None,
    ) -> Dict[str, Any]:
        out_dir = output_dir or self._reports_subdir()
        fmts = formats or ["html", "csv", "json"]

        print_banner(f"EJECUTANDO AUDITORÍA ({self.config.get('profile', 'deep').upper()})")
        print(f"Biblioteca: {self.folder_path}")
        print(f"Garantía:   MODO 100% SOLO LECTURA (integridad original preservada)\n")

        audit_data = run_audit(
            folder_path=self.folder_path,
            config=self.config,
            cache_db_path=self.cache_db_path if self.config.get("enable_cache", True) else None,
            limit=limit,
            show_progress=True,
        )
        summary = build_summary(audit_data)
        self.last_audit_data = audit_data
        self.last_summary = summary

        print_console_report(audit_data, summary)

        if summary["total_books"] > 0 and fmts:
            generated = export_reports(
                audit_data,
                summary,
                output_dir=out_dir,
                formats=fmts,
                html_max_rows=int(self.config.get("html_max_rows", 5000)),
            )
            print(f"\nInformes generados en: {out_dir}")
            for k, p in generated.items():
                print(f"  - [{k}] {p.name}")

        return {"audit_data": audit_data, "summary": summary, "output_dir": out_dir}

    def inspect_rule_interactive(self) -> None:
        if not self.last_audit_data or not self.last_summary:
            print("\nPrimero ejecuta una auditoría (opción [1]).")
            return
        code = input("\nIntroduce el código de regla a inspeccionar (ej. IMG-005, TXT-003, LIB-008): ").strip().upper()
        if code not in RULES_BY_CODE:
            print(f"Código '{code}' no existe en el catálogo.")
            return
        rule = RULES_BY_CODE[code]
        matches = [
            (b["file_name"], b["file_path"], i["detail"])
            for b in self.last_audit_data["books"]
            for i in b.get("issues", [])
            if i["code"] == code
        ]
        print(f"\n[{rule.code}] {rule.title} ({rule.severity}) — {len(matches):,} libros afectados")
        print(f"Descripción: {rule.description}\n")
        for idx, (fn, fp, det) in enumerate(matches[:40], 1):
            print(f"  {idx:>2}. {fn}")
            print(f"      ↳ {det}")
        if len(matches) > 40:
            print(f"\n  ... y {len(matches) - 40:,} libros más (disponibles en hallazgos_detalle.csv e informe_auditoria.html).")

    def show_rules_catalog(self) -> None:
        print_banner(f"CATÁLOGO DE REGLAS EPUBAUDIT ({len(RULES_LIST)} REGLAS)")
        for cat_code, cat_name in CATEGORY_NAMES.items():
            print(f"\n[{cat_code}] {cat_name}")
            for r in RULES_LIST:
                if r.category == cat_code:
                    fix = "Auto-Fix" if r.auto_fixable else "Manual  "
                    print(f"  {r.code:<8} {r.severity:<8} [{fix}] {r.title}")

    def show_menu(self) -> None:
        if not self.folder_path or not Path(self.folder_path).is_dir():
            self.select_folder()

        while True:
            clear_screen()
            print_banner(f"EPUBAUDIT v{ENGINE_VERSION} — AUDITOR DE BIBLIOTECAS EPUBLIBRE")
            prof = self.config.get("profile", "deep").upper()
            rec = "SÍ (subcarpetas)" if self.config.get("recursive_scan", True) else "NO (solo raíz)"
            cache_st = "ACTIVA (SQLite)" if self.config.get("enable_cache", True) else "DESACTIVADA"

            print(f"  Biblioteca actual: {self.folder_path}")
            print(f"  Perfil de análisis: {prof}  |  Recursivo: {rec}  |  Caché: {cache_st}")
            print("  Modo de acceso:     100% SOLO LECTURA (cero cambios en originales)")
            print("\n" + "-" * 68)
            print("  [1] Ejecutar auditoría completa y generar informes (HTML + CSV + JSON)")
            print("  [2] Ejecutar auditoría de muestra rápida (primeros 500 libros)")
            print("  [3] Inspeccionar libros afectados por una regla concreta (tras auditar)")
            print(f"  [4] Cambiar perfil de escaneo (actual: {prof} -> alternar DEEP / FAST)")
            print(f"  [5] Alternar escaneo recursivo (actual: {rec})")
            print(f"  [6] Alternar caché incremental SQLite (actual: {cache_st})")
            print("  [7] Vaciar caché SQLite (forzar re-análisis limpio)")
            print("  [8] Ver catálogo completo de reglas de auditoría")
            print("  [9] Cambiar carpeta de biblioteca")
            print("  [0] Salir")

            choice = input("\nSelecciona una opción: ").strip()
            if choice == "1":
                self.execute_audit()
                input("\nPresiona ENTER para volver al menú...")
            elif choice == "2":
                self.execute_audit(limit=500)
                input("\nPresiona ENTER para volver al menú...")
            elif choice == "3":
                self.inspect_rule_interactive()
                input("\nPresiona ENTER para volver al menú...")
            elif choice == "4":
                self.config["profile"] = "fast" if self.config.get("profile", "deep") == "deep" else "deep"
                save_config(self.config)
            elif choice == "5":
                self.config["recursive_scan"] = not self.config.get("recursive_scan", True)
                save_config(self.config)
            elif choice == "6":
                self.config["enable_cache"] = not self.config.get("enable_cache", True)
                save_config(self.config)
            elif choice == "7":
                if self.cache_db_path.exists():
                    db = AuditCacheDB(self.cache_db_path)
                    cnt = db.count()
                    db.clear()
                    db.close()
                    print(f"\nCaché SQLite vaciada ({cnt:,} registros eliminados).")
                else:
                    print("\nLa caché SQLite aún no existe.")
                input("Presiona ENTER para continuar...")
            elif choice == "8":
                self.show_rules_catalog()
                input("\nPresiona ENTER para volver al menú...")
            elif choice == "9":
                self.select_folder()
            elif choice == "0":
                print("¡Hasta pronto!")
                sys.exit(0)
            else:
                input("Opción no válida. ENTER para continuar...")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="EPUBaudit — Auditor masivo de bibliotecas EPUB/ePubLibre (100% solo lectura)."
    )
    parser.add_argument("-f", "--folder", type=str, help="Carpeta de la biblioteca EPUB a auditar")
    parser.add_argument(
        "-p", "--profile", choices=["fast", "deep"], default=None,
        help="Perfil de análisis: fast (ZIP/OPF/TOC/metadatos) o deep (+XHTML/mojibake/imágenes/CSS/idioma)"
    )
    parser.add_argument("-r", "--recursive", action="store_true", help="Incluir subcarpetas")
    parser.add_argument("--no-recursive", action="store_true", help="Analizar solo la carpeta raíz")
    parser.add_argument("--no-cache", action="store_true", help="Ignorar caché SQLite en esta ejecución")
    parser.add_argument("--clear-cache", action="store_true", help="Vaciar la caché SQLite antes de auditar")
    parser.add_argument("--limit", type=int, default=None, help="Limitar a los primeros N libros (útil para muestreo)")
    parser.add_argument("--workers", type=int, default=None, help="Número de procesos de CPU en paralelo")
    parser.add_argument("-o", "--output", type=str, default=None, help="Carpeta de salida para los informes")
    parser.add_argument(
        "--format", type=str, default="html,csv,json",
        help="Formatos de exportación separados por coma: html,csv,json o none (por defecto: html,csv,json)"
    )
    parser.add_argument("--list-rules", action="store_true", help="Muestra el catálogo completo de reglas y sale")
    return parser


def main() -> None:
    parser = build_arg_parser()
    args = parser.parse_args()

    app = EPUBAuditApp(folder_path=args.folder)

    if args.list_rules:
        app.show_rules_catalog()
        return

    if args.profile:
        app.config["profile"] = args.profile
    if args.recursive:
        app.config["recursive_scan"] = True
    if args.no_recursive:
        app.config["recursive_scan"] = False
    if args.no_cache:
        app.config["enable_cache"] = False
    if args.workers is not None:
        app.config["workers"] = args.workers

    if args.clear_cache and app.cache_db_path.exists():
        db = AuditCacheDB(app.cache_db_path)
        db.clear()
        db.close()

    # Modo CLI directo si se indica --folder
    if args.folder:
        if not Path(args.folder).is_dir():
            print(f"Error: '{args.folder}' no es un directorio válido.")
            sys.exit(1)
        fmts = [] if args.format.lower() == "none" else [x.strip().lower() for x in args.format.split(",") if x.strip()]
        out_dir = Path(args.output) if args.output else None
        app.execute_audit(output_dir=out_dir, formats=fmts, limit=args.limit)
        return

    # Modo menú interactivo
    try:
        app.show_menu()
    except KeyboardInterrupt:
        print("\nSalida solicitada por el usuario.")
        sys.exit(0)


if __name__ == "__main__":
    main()
