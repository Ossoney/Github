"""
EPUBNorm — Motor de Normalización Segura de Bibliotecas EPUB / ePubLibre (Fase 2).
Unificado con EPUBaudit dentro de Epub/EPUBaudit para reutilizar reglas, verificación
anti-regresión antes/después y futura integración directa en EPUBmaster.

Valores por defecto configurados para ePubLibre:
  - Modo seguro in-place con copia inmutable en ORIGINAL/ + journal para --restore
  - También soporta --out-dir (carpeta espejo sin tocar la carpeta origen)
  - Renombrado completo ePubLibre: 'Apellido, Nombre - [Saga NN] Título [ID] (rX.Y).epub'
  - Generación automática de portada tipográfica minimalista para libros sin portada
"""

import argparse
import datetime
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from audit_modules.utils import (
    clear_screen,
    get_project_root,
    input_path,
    load_config,
    print_banner,
    save_config,
)
from norm_modules import NORM_ENGINE_VERSION
from norm_modules.runner import print_delta_console, run_normalization
from norm_modules.safe_io import restore_from_original_folder


class EPUBNormApp:
    def __init__(self, folder_path: Optional[str] = None, dry_run: bool = False):
        self.config: Dict[str, Any] = load_config()
        if "normalizer" not in self.config:
            self.config["normalizer"] = {}
        self.folder_path: str = folder_path or self.config.get("last_folder", "")
        self.dry_run: bool = dry_run
        self.project_root: Path = get_project_root()
        self.out_dir: Optional[str] = None

    def _norm_cfg(self) -> Dict[str, Any]:
        return self.config.setdefault("normalizer", {})

    def _report_subdir(self) -> Path:
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        lbl = Path(self.folder_path).name or "biblioteca"
        safe = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in lbl)[:40]
        return self.project_root / "reports" / f"norm_{safe}_{stamp}"

    def select_folder(self) -> None:
        clear_screen()
        print_banner("EPUBNORM — SELECCIÓN DE BIBLIOTECA")
        print("Modo por defecto: respaldo inmutable en ORIGINAL/ + verificación anti-regresión.")
        hint = f" [Actual: {self.folder_path}]" if self.folder_path else ""
        chosen = input_path(f"\nRuta de la carpeta con los EPUBs{hint}: ", default_value=self.folder_path)
        self.folder_path = chosen
        self.config["last_folder"] = chosen
        save_config(self.config)

    def execute_normalization(
        self,
        levels: Optional[List[int]] = None,
        mode: Optional[str] = None,
        out_dir: Optional[str] = None,
        limit: Optional[int] = None,
        report_dir: Optional[Path] = None,
    ) -> Dict[str, Any]:
        rdir = report_dir or self._report_subdir()
        result = run_normalization(
            folder_path=self.folder_path,
            config=self.config,
            levels=levels,
            mode=mode,
            out_dir=out_dir or self.out_dir,
            dry_run=self.dry_run,
            limit=limit,
            report_dir=rdir,
            show_progress=True,
        )
        print_delta_console(result)
        print(f"\nInformes Delta y journal guardados en: {rdir}")
        print("  - informe_normalizacion.html")
        print("  - delta_reglas.csv")
        print("  - cambios_detalle.csv")
        print("  - norm_journal.json (para --restore)")
        return result

    def _find_latest_journal(self, target_folder: Optional[str] = None) -> Optional[Path]:
        import json

        folder_str = target_folder or self.folder_path
        nc = self._norm_cfg()
        backup_dir_name = nc.get("backup_dir_name", "ORIGINAL")

        # 1. Priorizar siempre el journal acumulativo guardado dentro de <folder>/ORIGINAL/
        if folder_str:
            orig_j = Path(folder_str).resolve() / backup_dir_name / "norm_journal.json"
            if orig_j.is_file():
                return orig_j

        # 2. Fallback: último journal REAL (dry_run == False) en reports/ que coincida con esta carpeta
        rep_root = self.project_root / "reports"
        if not rep_root.exists():
            return None
        target_resolved = str(Path(folder_str).resolve()).lower() if folder_str else ""
        journals = sorted(rep_root.glob("norm_*/norm_journal.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for j in journals:
            try:
                data = json.loads(j.read_text(encoding="utf-8"))
                meta = data.get("meta", {})
                if meta.get("dry_run", False):
                    continue
                if target_resolved and str(Path(meta.get("folder", "")).resolve()).lower() != target_resolved:
                    continue
                return j
            except Exception:
                continue
        return None

    def show_menu(self) -> None:
        if not self.folder_path or not Path(self.folder_path).is_dir():
            self.select_folder()

        while True:
            clear_screen()
            nc = self._norm_cfg()
            levels = nc.get("default_levels", [1, 2, 3, 4])
            mode = nc.get("default_mode", "in_place")
            preset = nc.get("filename_preset", "epublibre_full")
            gen_cov = "SÍ" if nc.get("generate_minimalist_cover", True) else "NO"
            onl_st = "SÍ (Open Library -> Google Books)" if nc.get("enrich_online", False) else "NO (100% offline)"
            dry_st = "ACTIVO (no modifica nada)" if self.dry_run else "INACTIVO (aplica cambios con ORIGINAL/)"

            mode_desc = "(backup en ORIGINAL/)" if mode == "in_place" else f"(espejo: {self.out_dir or 'auto'})"
            print_banner(f"EPUBNORM v{NORM_ENGINE_VERSION} — NORMALIZADOR EPUBLIBRE")
            print(f"  Biblioteca:          {self.folder_path}")
            print(f"  Modo de escritura:   {mode.upper()} {mode_desc}")
            print(f"  Niveles activos:     L{', L'.join(map(str, levels))}")
            print(f"  Preset de nombres:   {preset}  |  Portada minimalista: {gen_cov}")
            print(f"  Enriquecer online:   {onl_st}")
            print(f"  Modo Simulación:     {dry_st}")
            print("\n" + "-" * 68)
            print("  [1] SIMULAR normalización completa (Dry-Run + Informe Delta)")
            print("  [2] EJECUTAR normalización (con respaldo en ORIGINAL/ y verificación)")
            print("  [3] Cambiar niveles activos (actual: L1,L2,L3,L4)")
            print(f"  [4] Alternar modo escritura (In-Place ORIGINAL/ <-> Carpeta Espejo)")
            print(f"  [5] Alternar preset de nombres (epublibre_full <-> clean)")
            print(f"  [6] Alternar portada tipográfica minimalista (actual: {gen_cov})")
            print(f"  [7] Alternar enriquecimiento online con caché SQLite (actual: {onl_st})")
            print("  [8] RESTAURAR originales desde ORIGINAL/ (Deshacer)")
            print("  [9] Cambiar carpeta de biblioteca")
            print("  [0] Salir")

            choice = input("\nSelecciona una opción: ").strip()
            if choice == "1":
                prev = self.dry_run
                self.dry_run = True
                self.execute_normalization()
                self.dry_run = prev
                input("\nPresiona ENTER para volver al menú...")
            elif choice == "2":
                confirm = input("\n¿Confirmar ejecución real con respaldo automático en ORIGINAL/? (S/N): ").strip().upper()
                if confirm in ("S", "Y"):
                    prev = self.dry_run
                    self.dry_run = False
                    self.execute_normalization()
                    self.dry_run = prev
                else:
                    print("Operación cancelada.")
                input("\nPresiona ENTER para volver al menú...")
            elif choice == "3":
                raw = input("Introduce niveles separados por coma (ej. 1,2,3 o 1,2,3,4): ").strip()
                parsed = [int(x) for x in raw.split(",") if x.strip() in ("1", "2", "3", "4")]
                if parsed:
                    nc["default_levels"] = sorted(set(parsed))
                    save_config(self.config)
            elif choice == "4":
                nc["default_mode"] = "mirror" if mode == "in_place" else "in_place"
                save_config(self.config)
            elif choice == "5":
                nc["filename_preset"] = "clean" if preset == "epublibre_full" else "epublibre_full"
                save_config(self.config)
            elif choice == "6":
                nc["generate_minimalist_cover"] = not nc.get("generate_minimalist_cover", True)
                save_config(self.config)
            elif choice == "7":
                nc["enrich_online"] = not nc.get("enrich_online", False)
                save_config(self.config)
            elif choice == "8":
                journal = self._find_latest_journal()
                res = restore_from_original_folder(
                    self.folder_path,
                    backup_dir_name=nc.get("backup_dir_name", "ORIGINAL"),
                    journal_path=journal,
                    dry_run=self.dry_run,
                )
                print(
                    f"\nRestauración ({'SIMULACIÓN' if self.dry_run else 'COMPLETADA'}): "
                    f"{res['restored']} originales restaurados, {res['removed_renamed']} renombrados limpiados, "
                    f"{res['restored_dupes']} duplicados devueltos, {len(res['errors'])} errores."
                )
                input("\nPresiona ENTER para continuar...")
            elif choice == "9":
                self.select_folder()
            elif choice == "0":
                print("¡Hasta pronto!")
                sys.exit(0)
            else:
                input("Opción no válida. ENTER para continuar...")


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="EPUBNorm — Normalizador seguro por niveles para bibliotecas EPUB / ePubLibre."
    )
    p.add_argument("-f", "--folder", type=str, help="Carpeta de la biblioteca EPUB")
    p.add_argument(
        "-l", "--levels", type=str, default=None,
        help="Niveles a aplicar separados por coma: 1,2,3,4 (L1=ZIP/OPF/TOC, L2=Metadatos, L3=Imágenes/Portada/Texto/CSS, L4=Nombres/Duplicados)"
    )
    p.add_argument("-d", "--dry-run", action="store_true", help="Simular y generar informe Delta SIN tocar ningún archivo")
    p.add_argument("--in-place", action="store_true", help="Modo in-place con respaldo automático en ORIGINAL/ (por defecto)")
    p.add_argument("--no-backup", action="store_true", help="En modo in-place, omite la copia en ORIGINAL/ (reemplazo atómico tras verifier.py; ahorra espacio en disco)")
    p.add_argument("--out-dir", type=str, default=None, help="Modo espejo: escribe los EPUBs normalizados en esta carpeta sin tocar la original")
    p.add_argument("--preset", choices=["epublibre_full", "clean"], default=None, help="Preset de renombrado Nivel 4")
    p.add_argument("--no-cover-gen", action="store_true", help="Desactivar generación de portada minimalista para libros sin cubierta")
    p.add_argument("--enrich-online", action="store_true", help="Enriquecer huecos (portada real, sinopsis, géneros, ISBN) vía Open Library -> Google Books con caché SQLite")
    p.add_argument("--google-api-key", type=str, default=None, help="Clave API opcional de Google Books (también acepta variable GOOGLE_BOOKS_API_KEY)")
    p.add_argument("--no-recursive", action="store_true", help="Solo carpeta raíz (sin subcarpetas)")
    p.add_argument("--limit", type=int, default=None, help="Limitar a los primeros N libros")
    p.add_argument("--workers", type=int, default=None, help="Procesos de CPU en paralelo")
    p.add_argument("-o", "--report-dir", type=str, default=None, help="Carpeta para guardar el informe Delta y journal")
    p.add_argument("--restore", action="store_true", help="Restaura los archivos originales desde ORIGINAL/ usando el último journal")
    p.add_argument("--journal", type=str, default=None, help="Ruta explícita de norm_journal.json para --restore")
    return p


def main() -> None:
    parser = build_arg_parser()
    args = parser.parse_args()

    app = EPUBNormApp(folder_path=args.folder, dry_run=args.dry_run)
    nc = app._norm_cfg()

    if args.no_recursive:
        app.config["recursive_scan"] = False
    if args.workers is not None:
        app.config["workers"] = args.workers
    if args.preset:
        nc["filename_preset"] = args.preset
    if args.no_cover_gen:
        nc["generate_minimalist_cover"] = False
    if args.enrich_online:
        nc["enrich_online"] = True
    if args.google_api_key:
        nc["google_books_api_key"] = args.google_api_key
    if args.no_backup:
        nc["no_backup"] = True

    if args.restore:
        if not args.folder:
            print("Error: --restore requiere --folder <ruta>.")
            sys.exit(1)
        jpath = Path(args.journal) if args.journal else app._find_latest_journal(args.folder)
        res = restore_from_original_folder(
            args.folder,
            backup_dir_name=nc.get("backup_dir_name", "ORIGINAL"),
            journal_path=jpath,
            dry_run=args.dry_run,
        )
        print(
            f"Restauración ({'DRY-RUN' if args.dry_run else 'OK'}): "
            f"{res['restored']} restaurados, {res['removed_renamed']} renombrados revertidos, "
            f"{res['restored_dupes']} duplicados devueltos, {len(res['errors'])} errores."
        )
        return

    if args.folder:
        if not Path(args.folder).is_dir():
            print(f"Error: '{args.folder}' no es un directorio válido.")
            sys.exit(1)
        levels = None
        if args.levels:
            levels = [int(x) for x in args.levels.split(",") if x.strip() in ("1", "2", "3", "4")]
        mode = "mirror" if args.out_dir else ("in_place" if args.in_place else nc.get("default_mode", "in_place"))
        rdir = Path(args.report_dir) if args.report_dir else None
        app.execute_normalization(levels=levels, mode=mode, out_dir=args.out_dir, limit=args.limit, report_dir=rdir)
        return

    try:
        app.show_menu()
    except KeyboardInterrupt:
        print("\nSalida solicitada por el usuario.")
        sys.exit(0)


if __name__ == "__main__":
    main()
