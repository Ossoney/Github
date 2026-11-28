import os
import sys
import time
import argparse
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from typing import Optional, Tuple, Dict, Any, List

from epub_modules.utils import (
    logger, get_system_language, clear_screen, print_banner,
    input_path, load_config, save_config, metadata_cache, find_epub_files_with_sizes
)
from epub_modules.renamer import RenamerModule
from epub_modules.optimizer import OptimizerModule
from epub_modules.lang_cleaner import LangCleanerModule
from epub_modules.dupe_finder import DupeFinderModule
from epub_modules.stats import StatsModule
from epub_modules.audit_bridge import AuditNormModule
from epub_modules.author_unifier import AuthorUnifierModule
from epub_modules.catalog import CatalogModule
from epub_modules.importer import BatchImporterModule


class _UI:
    """Estilos ANSI ligeros con soporte nativo en Windows Terminal / PowerShell / CMD."""
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    CYAN = "\033[96m"
    BLUE = "\033[94m"
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    RED = "\033[91m"
    MAGENTA = "\033[95m"
    WHITE = "\033[97m"
    GRAY = "\033[90m"

    @staticmethod
    def enable_windows_ansi() -> None:
        if os.name == "nt":
            os.system("")

    @classmethod
    def badge(cls, text: str, color: str) -> str:
        return f"{cls.BOLD}{color}[{text}]{cls.RESET}"

    @classmethod
    def count_pill(cls, n: int) -> str:
        if n == 0:
            return f"{cls.GREEN}✓ {n:>6,}{cls.RESET}"
        if n < 50:
            return f"{cls.YELLOW}● {n:>6,}{cls.RESET}"
        return f"{cls.RED}● {n:>6,}{cls.RESET}"


_UI.enable_windows_ansi()


UI_TEXTS: Dict[str, Dict[str, str]] = {
    "es": {
        "title": "EPUB MASTER SUITE  ·  Gestión, Auditoría y Normalización",
        "library": "Biblioteca:",
        "status": "Estado:",
        "sim_on": "SIMULACIÓN ACTIVA",
        "real_mode": "MODO REAL",
        "rec_yes": "RECURSIVO: SÍ",
        "rec_no": "SOLO RAÍZ",
        "diag_title": "DIAGNÓSTICO RÁPIDO",
        "analyzing": "Analizando biblioteca en paralelo...",
        "lbl_names": "Nombres",
        "lbl_dupes": "Duplicados",
        "lbl_langs": "Idiomas",
        "lbl_opt": "Optimizar",
        "lbl_authors": "Autores",
        "sec_manage": "▸ GESTIÓN Y LIMPIEZA",
        "opt_1": "Renombrar archivos",
        "opt_1_d": "Apellido, Nombre - Título / VV.AA. + unificar autores y [Serie]",
        "opt_2": "Gestionar duplicados",
        "opt_2_d": "Auto-versiones + Revisor HTML interactivo",
        "opt_3": "Limpiar idiomas",
        "opt_3_d": "Verifica texto real antes de mover a _BORRADOS_IDIOMA",
        "opt_4": "Optimizar EPUBs",
        "opt_4_d": "PNG-8 + JPG inteligente + umbral >=5% + guardia DRM/verifier",
        "opt_5": "Estadísticas",
        "opt_5_d": "Resumen general de autores, tamaños y formatos",
        "sec_audit": "▸ AUDITORÍA Y NORMALIZACIÓN AVANZADA (EPUBaudit)",
        "opt_a": "Auditar biblioteca",
        "opt_a_d": "Solo lectura · 82 reglas · Panel HTML + CSV",
        "opt_n": "Normalizar biblioteca",
        "opt_n_d": "Niveles L1-L5 · ORIGINAL/ o directo + anti-regresión",
        "opt_u": "Unificar autores",
        "opt_u_d": "Corrige variantes de autor, mueve [Serie] tras autor y limpia etiquetas",
        "opt_c": "Catálogo y buscador",
        "opt_c_d": "Índice SQLite FTS5 incremental · búsqueda instantánea <10 ms",
        "opt_i": "Incorporar lote nuevo",
        "opt_i_d": "Prepara (L1-L3, renombra, optimiza), fusiona sin sobrescribir y actualiza catálogo",
        "sec_ctrl": "▸ CONTROL Y CONFIGURACIÓN",
        "enable": "Activar",
        "disable": "Desactivar",
        "sim_lbl": "Simulación",
        "undo_lbl": "Deshacer",
        "rec_lbl": "Recursivo",
        "folder_lbl": "Carpeta",
        "exit_lbl": "Salir",
        "prompt": "Selecciona una opción ❯ ",
        "press_enter": "\nPresiona ENTER para volver al menú...",
        "invalid": "Opción no válida. Enter para continuar...",
        "bye": "¡Hasta luego!",
        "cfg_banner": "EPUB MASTER SUITE - CONFIGURACIÓN",
        "cfg_intro": "Por favor, selecciona la carpeta donde tienes tu biblioteca de libros.",
        "cfg_prompt": "Ruta de la carpeta (Enter para actual): ",
        "audit_prompt": "Perfil de auditoría ([F]ast rápido / [D]eep completo, Enter=Fast): ",
        "sim_toggled_on": "\nModo Simulación ACTIVADO.\nLas operaciones mostrarán lo que harían SIN modificar ningún archivo.",
        "sim_toggled_off": "\nModo Simulación DESACTIVADO (las operaciones aplicarán cambios reales).",
        "rec_toggled_on": "\nEscaneo recursivo ACTIVADO (incluye subcarpetas).",
        "rec_toggled_off": "\nEscaneo recursivo DESACTIVADO (solo carpeta raíz).",
        "interrupt": "\n\nSalida forzada por el usuario.",
    },
    "en": {
        "title": "EPUB MASTER SUITE  ·  Management, Audit & Normalization",
        "library": "Library:",
        "status": "Status:",
        "sim_on": "SIMULATION ON",
        "real_mode": "LIVE MODE",
        "rec_yes": "RECURSIVE: YES",
        "rec_no": "ROOT ONLY",
        "diag_title": "QUICK DIAGNOSTICS",
        "analyzing": "Scanning library in parallel...",
        "lbl_names": "Names",
        "lbl_dupes": "Duplicates",
        "lbl_langs": "Languages",
        "lbl_opt": "Optimize",
        "lbl_authors": "Authors",
        "sec_manage": "▸ MANAGEMENT & CLEANUP",
        "opt_1": "Rename files",
        "opt_1_d": "Last, First - Title / VV.AA. + unify authors & [Series]",
        "opt_2": "Manage duplicates",
        "opt_2_d": "Auto-versions + interactive HTML Reviewer",
        "opt_3": "Clean languages",
        "opt_3_d": "Verifies real body text before moving to _BORRADOS_IDIOMA",
        "opt_4": "Optimize EPUBs",
        "opt_4_d": "Smart PNG-8/JPG + >=5% savings gate + DRM/verifier guard",
        "opt_5": "Statistics",
        "opt_5_d": "Overview of authors, sizes, and formats",
        "sec_audit": "▸ ADVANCED AUDIT & NORMALIZATION (EPUBaudit)",
        "opt_a": "Audit library",
        "opt_a_d": "Read-only · 82 rules · HTML + CSV dashboard",
        "opt_n": "Normalize library",
        "opt_n_d": "Levels L1-L5 · ORIGINAL/ or direct + anti-regression",
        "opt_u": "Unify authors",
        "opt_u_d": "Fixes author variants, moves [Series] after author & strips junk tags",
        "opt_c": "Catalog & search",
        "opt_c_d": "Incremental SQLite FTS5 index · instant <10 ms full-text search",
        "opt_i": "Import new batch",
        "opt_i_d": "Prepares (L1-L3, rename, optimize), merges safely & updates SQLite catalog",
        "sec_ctrl": "▸ CONTROL & SETTINGS",
        "enable": "Enable",
        "disable": "Disable",
        "sim_lbl": "Simulation",
        "undo_lbl": "Undo",
        "rec_lbl": "Recursive",
        "folder_lbl": "Folder",
        "exit_lbl": "Exit",
        "prompt": "Select an option ❯ ",
        "press_enter": "\nPress ENTER to return to menu...",
        "invalid": "Invalid option. Press ENTER to continue...",
        "bye": "Goodbye!",
        "cfg_banner": "EPUB MASTER SUITE - CONFIGURATION",
        "cfg_intro": "Please select the folder containing your EPUB library.",
        "cfg_prompt": "Folder path (Enter for current directory): ",
        "audit_prompt": "Audit profile ([F]ast quick / [D]eep full, Enter=Fast): ",
        "sim_toggled_on": "\nSimulation mode ENABLED.\nOperations will preview changes WITHOUT modifying any files.",
        "sim_toggled_off": "\nSimulation mode DISABLED (operations will apply real changes).",
        "rec_toggled_on": "\nRecursive scan ENABLED (includes subfolders).",
        "rec_toggled_off": "\nRecursive scan DISABLED (root folder only).",
        "interrupt": "\n\nInterrupted by user.",
    },
}

class EPUBMasterApp:
    def __init__(self, folder_path: Optional[str] = None, dry_run: bool = False, recursive: Optional[bool] = None):
        self.lang = get_system_language()
        self.config = load_config()
        self.folder_path = folder_path
        self.dry_run = dry_run
        self.recursive = recursive if recursive is not None else self.config.get("recursive_scan", False)

        # Módulos
        self.renamer = RenamerModule()
        self.optimizer = OptimizerModule()
        self.cleaner = LangCleanerModule()
        self.dupe_finder = DupeFinderModule()
        self.stats = StatsModule()
        self.audit_norm = AuditNormModule()
        self.author_unifier = AuthorUnifierModule()
        self.catalog = CatalogModule()
        self.importer = BatchImporterModule()

        # Cache de diagnóstico
        self._diag_cache = None
        self._diag_cache_time = 0
        self.diagnostics_ttl = int(self.config.get("diagnostics_cache_ttl", 30))

    def select_folder(self) -> None:
        clear_screen()
        print_banner(self._t("cfg_banner"))
        print(self._t("cfg_intro"))
        self.folder_path = input_path(self._t("cfg_prompt"))
        logger.set_folder(self.folder_path)
        self._invalidate_cache()

    def _invalidate_cache(self) -> None:
        self._diag_cache = None
        self._diag_cache_time = 0

    def _t(self, key: str) -> str:
        lang_key = "es" if str(self.lang).lower().startswith("es") else "en"
        return UI_TEXTS[lang_key].get(key, UI_TEXTS["en"].get(key, key))

    def _render_header(self) -> None:
        w = 72
        dry_txt = self._t("sim_on") if self.dry_run else self._t("real_mode")
        rec_txt = self._t("rec_yes") if self.recursive else self._t("rec_no")
        dry_pill = _UI.badge(dry_txt, _UI.YELLOW) if self.dry_run else _UI.badge(dry_txt, _UI.GREEN)
        rec_pill = _UI.badge(rec_txt, _UI.CYAN) if self.recursive else _UI.badge(rec_txt, _UI.GRAY)
        folder_disp = str(self.folder_path or "")
        if len(folder_disp) > 54:
            folder_disp = "..." + folder_disp[-51:]

        status_visible_len = 2 + 11 + 1 + (len(dry_txt) + 2) + 2 + (len(rec_txt) + 2)
        status_pad = " " * max(1, w - status_visible_len)

        print(f"{_UI.CYAN}╔{'═' * w}╗{_UI.RESET}")
        title = self._t("title")
        print(f"{_UI.CYAN}║{_UI.RESET}{_UI.BOLD}{_UI.WHITE}{title.center(w)}{_UI.RESET}{_UI.CYAN}║{_UI.RESET}")
        print(f"{_UI.CYAN}╠{'═' * w}╣{_UI.RESET}")
        print(f"{_UI.CYAN}║{_UI.RESET}  {_UI.DIM}{self._t('library'):<11}{_UI.RESET} {_UI.WHITE}{folder_disp:<57}{_UI.RESET} {_UI.CYAN}║{_UI.RESET}")
        print(f"{_UI.CYAN}║{_UI.RESET}  {_UI.DIM}{self._t('status'):<11}{_UI.RESET} {dry_pill}  {rec_pill}{status_pad}{_UI.CYAN}║{_UI.RESET}")
        print(f"{_UI.CYAN}╚{'═' * w}╝{_UI.RESET}")

    def _render_diag_panel(self, stats_rename, stats_dupe, stats_lang, stats_opt, stats_auth) -> None:
        w = 72
        dtitle = self._t("diag_title")
        print(f"\n{_UI.BLUE}╭─{_UI.RESET} {_UI.BOLD}{_UI.BLUE}{dtitle}{_UI.RESET} {_UI.BLUE}{'─' * max(2, w - len(dtitle) - 3)}╮{_UI.RESET}")
        rows = [
            (self._t("lbl_names"),   stats_rename["needs_action"], stats_rename["description"]),
            (self._t("lbl_authors"), stats_auth["needs_action"],   stats_auth["description"]),
            (self._t("lbl_dupes"),   stats_dupe["needs_action"],   stats_dupe["description"]),
            (self._t("lbl_langs"),   stats_lang["needs_action"],   stats_lang["description"]),
            (self._t("lbl_opt"),     stats_opt["needs_action"],    stats_opt["description"]),
        ]
        for lbl, cnt, desc in rows:
            print(f"{_UI.BLUE}│{_UI.RESET}  {_UI.WHITE}{lbl:<11}{_UI.RESET} {_UI.count_pill(cnt)}  {_UI.DIM}{desc}{_UI.RESET}")
        print(f"{_UI.BLUE}╰{'─' * w}╯{_UI.RESET}")

    def run_diagnostics(self):
        now = time.time()
        if self._diag_cache and (now - self._diag_cache_time) < self.diagnostics_ttl:
            clear_screen()
            self._render_header()
            self._render_diag_panel(*self._diag_cache)
            return self._diag_cache

        clear_screen()
        self._render_header()
        print(f"\n{_UI.DIM}  {self._t('analyzing')}{_UI.RESET}", end="\r")
        # Un solo os.scandir() compartido (incluye tamaños sin stat() extra -> ~50x más rápido en Windows)
        epub_sizes = find_epub_files_with_sizes(self.folder_path, recursive=self.recursive)
        epubs = [p for p, _ in epub_sizes]
        with ThreadPoolExecutor(max_workers=5) as _ex:
            _f1 = _ex.submit(self.renamer.analyze, self.folder_path, None, self.recursive, epubs)
            _f2 = _ex.submit(self.dupe_finder.analyze, self.folder_path, None, self.recursive, epubs)
            _f3 = _ex.submit(self.cleaner.analyze, self.folder_path, None, self.recursive, epubs)
            _f4 = _ex.submit(self.optimizer.analyze, self.folder_path, 2.0, self.recursive, None, epub_sizes)
            _f5 = _ex.submit(self.author_unifier.analyze, self.folder_path, self.recursive, epubs)
            stats_rename = _f1.result()
            stats_dupe   = _f2.result()
            stats_lang   = _f3.result()
            stats_opt    = _f4.result()
            stats_auth   = _f5.result()

        clear_screen()
        self._render_header()
        self._render_diag_panel(stats_rename, stats_dupe, stats_lang, stats_opt, stats_auth)

        self._diag_cache = (stats_rename, stats_dupe, stats_lang, stats_opt, stats_auth)
        self._diag_cache_time = now
        return self._diag_cache

    def _show_dry_run_status(self) -> str:
        return f" [{self._t('sim_on')}]" if self.dry_run else ""

    def show_menu(self) -> None:
        while True:
            self.run_diagnostics()
            dry_label = self._t("disable") if self.dry_run else self._t("enable")

            print(f"\n  {_UI.BOLD}{_UI.CYAN}{self._t('sec_manage')}{_UI.RESET}")
            print(f"    {_UI.CYAN}[1]{_UI.RESET} {self._t('opt_1'):<24} {_UI.DIM}{self._t('opt_1_d')}{_UI.RESET}")
            print(f"    {_UI.CYAN}[2]{_UI.RESET} {self._t('opt_2'):<24} {_UI.DIM}{self._t('opt_2_d')}{_UI.RESET}")
            print(f"    {_UI.CYAN}[3]{_UI.RESET} {self._t('opt_3'):<24} {_UI.DIM}{self._t('opt_3_d')}{_UI.RESET}")
            print(f"    {_UI.CYAN}[4]{_UI.RESET} {self._t('opt_4'):<24} {_UI.DIM}{self._t('opt_4_d')}{_UI.RESET}")
            print(f"    {_UI.CYAN}[5]{_UI.RESET} {self._t('opt_5'):<24} {_UI.DIM}{self._t('opt_5_d')}{_UI.RESET}")

            print(f"\n  {_UI.BOLD}{_UI.MAGENTA}{self._t('sec_audit')}{_UI.RESET}")
            print(f"    {_UI.MAGENTA}[A]{_UI.RESET} {self._t('opt_a'):<24} {_UI.DIM}{self._t('opt_a_d')}{_UI.RESET}")
            print(f"    {_UI.MAGENTA}[N]{_UI.RESET} {self._t('opt_n'):<24} {_UI.DIM}{self._t('opt_n_d')}{_UI.RESET}")
            print(f"    {_UI.MAGENTA}[C]{_UI.RESET} {self._t('opt_c'):<24} {_UI.DIM}{self._t('opt_c_d')}{_UI.RESET}")
            print(f"    {_UI.GREEN}[I]{_UI.RESET} {self._t('opt_i'):<24} {_UI.DIM}{self._t('opt_i_d')}{_UI.RESET}")

            print(f"\n  {_UI.BOLD}{_UI.GRAY}{self._t('sec_ctrl')}{_UI.RESET}")
            print(
                f"    {_UI.YELLOW}[6]{_UI.RESET} {dry_label} {self._t('sim_lbl')}   "
                f"{_UI.YELLOW}[7]{_UI.RESET} {self._t('undo_lbl')}   "
                f"{_UI.YELLOW}[8]{_UI.RESET} {self._t('rec_lbl')}   "
                f"{_UI.YELLOW}[9]{_UI.RESET} {self._t('folder_lbl')}   "
                f"{_UI.RED}[0]{_UI.RESET} {self._t('exit_lbl')}"
            )

            choice = input(f"\n  {_UI.BOLD}{self._t('prompt')}{_UI.RESET}").strip().upper()

            try:
                if choice == '1':
                    self.renamer.run(self.folder_path, dry_run=self.dry_run, recursive=self.recursive)
                    self._invalidate_cache()
                elif choice == '2':
                    self.dupe_finder.run(self.folder_path, recursive=self.recursive)
                    self._invalidate_cache()
                elif choice == '3':
                    self.cleaner.run(self.folder_path, dry_run=self.dry_run, recursive=self.recursive)
                    self._invalidate_cache()
                elif choice == '4':
                    if str(self.lang).lower().startswith("es"):
                        raw_mb = input("\n  Tamaño mínimo en MB a optimizar (ej. 2 para solo pesados >2 MB, Enter=0 todos): ").strip().replace(",", ".")
                        nb_opt = input("  ¿Omitir copia ORIGINAL/ para ahorrar espacio en disco? (s/N): ").strip().lower() in ("s", "y")
                    else:
                        raw_mb = input("\n  Minimum size in MB to optimize (e.g. 2 for heavy >2 MB only, Enter=0 all): ").strip().replace(",", ".")
                        nb_opt = input("  Skip ORIGINAL/ backup folder to save disk space? (y/N): ").strip().lower() in ("s", "y")
                    try:
                        min_mb = max(0.0, float(raw_mb)) if raw_mb else 0.0
                    except ValueError:
                        min_mb = 0.0
                    self.optimizer.run(
                        self.folder_path,
                        dry_run=self.dry_run,
                        recursive=self.recursive,
                        backup_originals=not nb_opt,
                        min_size_mb=min_mb,
                    )
                    self._invalidate_cache()
                elif choice == '5':
                    self.stats.run(self.folder_path, recursive=self.recursive)
                elif choice == 'A':
                    prof = input(self._t("audit_prompt")).strip().lower()
                    profile = "deep" if prof.startswith("d") else "fast"
                    self.audit_norm.run_audit(self.folder_path, profile=profile, recursive=self.recursive)
                elif choice == 'N':
                    if str(self.lang).lower().startswith("es"):
                        print(f"\n  {_UI.BOLD}{_UI.MAGENTA}NIVELES DE NORMALIZACIÓN:{_UI.RESET}")
                        print(f"    {_UI.CYAN}[1]{_UI.RESET} Empaquetado y estructura  {_UI.DIM}ZIP/mimetype, basura SO/Calibre, OPF, spine y TOC{_UI.RESET}")
                        print(f"    {_UI.CYAN}[2]{_UI.RESET} Metadatos ePubLibre       {_UI.DIM}Título/autor, VV.AA., file-as, idioma real, géneros y sinopsis{_UI.RESET}")
                        print(f"    {_UI.CYAN}[3]{_UI.RESET} Contenido e imágenes      {_UI.DIM}Mojibake, portadas (o minimalista 600x900), CMYK, >300 KB y CSS{_UI.RESET}")
                        print(f"    {_UI.CYAN}[4]{_UI.RESET} Nombres y duplicados      {_UI.DIM}Formato ePubLibre completo + Revisor HTML interactivo{_UI.RESET}")
                        print(f"    {_UI.CYAN}[5]{_UI.RESET} Optimizar tamaño          {_UI.DIM}Comprime imágenes + minifica HTML/CSS (con guardia DRM/verifier){_UI.RESET}")
                        raw_lvl = input("\n  Niveles a aplicar (ej. 1,2 o 1,2,3,4,5 | Enter=1,2): ").strip()
                        nb = input("  ¿Omitir copia ORIGINAL/ para ahorrar espacio en disco? (s/N): ").strip().lower() in ("s", "y")
                    else:
                        print(f"\n  {_UI.BOLD}{_UI.MAGENTA}NORMALIZATION LEVELS:{_UI.RESET}")
                        print(f"    {_UI.CYAN}[1]{_UI.RESET} Container & structure     {_UI.DIM}ZIP/mimetype, OS/Calibre junk, OPF, spine & TOC{_UI.RESET}")
                        print(f"    {_UI.CYAN}[2]{_UI.RESET} ePubLibre metadata        {_UI.DIM}Title/author, VV.AA., file-as, real language, subjects & blurb{_UI.RESET}")
                        print(f"    {_UI.CYAN}[3]{_UI.RESET} Content, covers & CSS     {_UI.DIM}Mojibake, covers (or minimalist 600x900), CMYK, >300 KB & CSS{_UI.RESET}")
                        print(f"    {_UI.CYAN}[4]{_UI.RESET} Filenames & duplicates    {_UI.DIM}Full ePubLibre naming + interactive HTML Reviewer{_UI.RESET}")
                        print(f"    {_UI.CYAN}[5]{_UI.RESET} Optimize size             {_UI.DIM}Compress images + minify HTML/CSS (with DRM/verifier guard){_UI.RESET}")
                        raw_lvl = input("\n  Levels to apply (e.g. 1,2 or 1,2,3,4,5 | Enter=1,2): ").strip()
                        nb = input("  Skip ORIGINAL/ backup folder to save disk space? (y/N): ").strip().lower() in ("s", "y")
                    lvls = [int(x) for x in raw_lvl.split(",") if x.strip() in ("1", "2", "3", "4", "5")] or [1, 2]
                    self.audit_norm.run_normalize(
                        self.folder_path, levels=lvls, dry_run=self.dry_run, recursive=self.recursive, no_backup=nb
                    )
                    self._invalidate_cache()
                elif choice == 'U':
                    self.author_unifier.run(self.folder_path, dry_run=self.dry_run, recursive=self.recursive)
                    self._invalidate_cache()
                elif choice == 'C':
                    self.catalog.run(self.folder_path, recursive=self.recursive, interactive=True)
                elif choice == 'I':
                    last_src = self.config.get("last_import_source", "")
                    is_es = str(self.lang).lower().startswith("es")
                    hint_src = f" [Enter={last_src}]" if last_src else ""
                    if is_es:
                        raw_src = input(f"\n  Carpeta con los libros NUEVOS a incorporar{hint_src}: ").strip().strip('"').strip("'")
                        src_dir = raw_src or last_src
                        raw_tgt = input(f"  Carpeta de la biblioteca PRINCIPAL [Enter={self.folder_path}]: ").strip().strip('"').strip("'")
                        tgt_dir = raw_tgt or self.folder_path
                        nb_imp = input("  ¿Omitir copias ORIGINAL/ para no duplicar espacio? (S/n): ").strip().lower() not in ("n", "no")
                    else:
                        raw_src = input(f"\n  Folder with NEW books to import{hint_src}: ").strip().strip('"').strip("'")
                        src_dir = raw_src or last_src
                        raw_tgt = input(f"  MAIN library folder [Enter={self.folder_path}]: ").strip().strip('"').strip("'")
                        tgt_dir = raw_tgt or self.folder_path
                        nb_imp = input("  Skip ORIGINAL/ backup folders to save disk space? (Y/n): ").strip().lower() not in ("n", "no")
                    if src_dir and os.path.isdir(src_dir):
                        self.config["last_import_source"] = src_dir
                        save_config(self.config)
                        self.importer.run(
                            src_dir,
                            tgt_dir,
                            dry_run=self.dry_run,
                            recursive_source=True,
                            recursive_target=self.recursive,
                            no_backup=nb_imp,
                        )
                        self._invalidate_cache()
                    else:
                        print(f"\n[Error] Carpeta de origen no válida: '{src_dir}'")
                elif choice == '6':
                    self.dry_run = not self.dry_run
                    print(self._t("sim_toggled_on") if self.dry_run else self._t("sim_toggled_off"))
                elif choice == '7':
                    self.renamer.restore_originals(self.folder_path, dry_run=self.dry_run)
                    self._invalidate_cache()
                elif choice == '8':
                    self.recursive = not self.recursive
                    self.config['recursive_scan'] = self.recursive
                    save_config(self.config)
                    print(self._t("rec_toggled_on") if self.recursive else self._t("rec_toggled_off"))
                    self._invalidate_cache()
                elif choice == '9':
                    self.select_folder()
                elif choice == '0':
                    print(self._t("bye"))
                    metadata_cache.save()
                    logger.close()
                    sys.exit(0)
                else:
                    input(self._t("invalid"))
                    continue
            except Exception as e:
                logger.log(f"Error inesperado en la opción {choice}: {e}")
                print(f"\n[Error] {e}")

            if choice in ['1', '2', '3', '4', '5', '6', '7', '8', 'A', 'N', 'U', 'C', 'I']:
                input(self._t("press_enter"))

    def run_cli_action(
        self,
        action: str,
        profile: str = "fast",
        levels: Optional[List[int]] = None,
        no_backup: bool = False,
        min_size_mb: float = 0.0,
        query: Optional[str] = None,
        source_folder: Optional[str] = None,
    ) -> None:
        """Ejecuta una acción directamente sin menú (modo CLI/headless)."""
        logger.set_folder(self.folder_path)
        print(f"Modo CLI - Carpeta: {self.folder_path} | Acción: {action} | Dry-Run: {self.dry_run} | Recursivo: {self.recursive}")
        
        act = action.lower()
        if act in ('rename', 'renombrar', '1'):
            self.renamer.run(self.folder_path, dry_run=self.dry_run, recursive=self.recursive)
        elif act in ('dupes', 'duplicados', '2'):
            self.dupe_finder.run(self.folder_path, recursive=self.recursive)
        elif act in ('clean-lang', 'idiomas', '3'):
            self.cleaner.run(self.folder_path, dry_run=self.dry_run, recursive=self.recursive)
        elif act in ('optimize', 'optimizar', '4'):
            self.optimizer.run(
                self.folder_path,
                dry_run=self.dry_run,
                recursive=self.recursive,
                backup_originals=not no_backup,
                min_size_mb=min_size_mb,
            )
        elif act in ('stats', 'estadisticas', '5'):
            self.stats.run(self.folder_path, recursive=self.recursive)
        elif act in ('audit', 'auditar', 'a'):
            self.audit_norm.run_audit(self.folder_path, profile=profile, recursive=self.recursive)
        elif act in ('normalize', 'normalizar', 'n'):
            self.audit_norm.run_normalize(
                self.folder_path, levels=levels or [1, 2], dry_run=self.dry_run, recursive=self.recursive, no_backup=no_backup
            )
        elif act in ('unify-authors', 'unificar', 'u'):
            self.author_unifier.run(
                self.folder_path, dry_run=self.dry_run, recursive=self.recursive, backup_originals=not no_backup, auto_confirm=True
            )
        elif act in ('catalog', 'catalogo', 'c'):
            self.catalog.run(self.folder_path, recursive=self.recursive, query=query, interactive=False)
        elif act in ('import', 'incorporar', 'i'):
            if not source_folder:
                print("Error: Para --action import debes indicar --source <carpeta_nuevos> y --folder <biblioteca_principal>.")
                sys.exit(1)
            self.importer.run(
                source_folder,
                self.folder_path,
                dry_run=self.dry_run,
                recursive_source=True,
                recursive_target=self.recursive,
                no_backup=no_backup,
            )
        elif act in ('restore', 'deshacer', '7'):
            self.renamer.restore_originals(self.folder_path, dry_run=self.dry_run)
        else:
            print(f"Error: Acción CLI '{action}' no reconocida. Opciones: rename, dupes, clean-lang, optimize, stats, audit, normalize, restore.")
            sys.exit(1)

        metadata_cache.save()
        logger.close()

    def start(self) -> None:
        try:
            clear_screen()
            print("-" * 63)
            print("EPUB Master Suite es un programa freeware que unifica tus herramientas")
            print("de gestión de libros electrónicos: Renombrado, Optimización,")
            print("Limpieza de idiomas y búsqueda de Duplicados.")
            print("-" * 63)
            print("Si el programa te ha sido útil invítame a un café en paypal.me/ossoney.")
            print("-" * 63 + "\n")

            if not self.folder_path:
                self.select_folder()
            else:
                logger.set_folder(self.folder_path)

            self.show_menu()
        except KeyboardInterrupt:
            print(self._t("interrupt"))
            metadata_cache.save()
            logger.close()
            sys.exit(0)

def main() -> None:
    parser = argparse.ArgumentParser(description="EPUB Master Suite - Gestión masiva de bibliotecas EPUB")
    parser.add_argument("--folder", "-f", type=str, help="Ruta de la carpeta con los libros EPUB")
    parser.add_argument("--action", "-a", type=str, choices=['rename', 'dupes', 'clean-lang', 'optimize', 'stats', 'audit', 'normalize', 'unify-authors', 'catalog', 'import', 'restore'],
                        help="Acción automática a ejecutar en modo CLI (sin menú interactivo)")
    parser.add_argument("--source", "-s", type=str, default=None, help="Carpeta con libros nuevos para --action import")
    parser.add_argument("--profile", choices=['fast', 'deep'], default='fast', help="Perfil para --action audit")
    parser.add_argument("--levels", type=str, default='1,2', help="Niveles para --action normalize (ej. 1,2 o 1,2,3,4)")
    parser.add_argument("--no-backup", action="store_true", help="Omitir carpeta ORIGINAL/ en --action normalize/optimize/unify-authors/import")
    parser.add_argument("--min-size-mb", type=float, default=0.0, help="Tamaño mínimo en MB para --action optimize (ej. 2.0)")
    parser.add_argument("--query", "-q", type=str, default=None, help="Consulta FTS5 opcional para --action catalog")
    parser.add_argument("--dry-run", "-d", action="store_true", help="Activa el modo simulación (no modifica archivos)")
    parser.add_argument("--recursive", "-r", action="store_true", help="Escanea también subdirectorios")

    args = parser.parse_args()

    app = EPUBMasterApp(
        folder_path=args.folder,
        dry_run=args.dry_run,
        recursive=args.recursive if args.recursive else None
    )

    if args.action:
        if not args.folder:
            print("Error: Para ejecutar en modo CLI con --action debes especificar --folder <ruta>.")
            sys.exit(1)
        lvls = [int(x) for x in args.levels.split(",") if x.strip() in ("1", "2", "3", "4", "5")] or [1, 2]
        app.run_cli_action(
            args.action,
            profile=args.profile,
            levels=lvls,
            no_backup=args.no_backup,
            min_size_mb=max(0.0, args.min_size_mb),
            query=args.query,
            source_folder=args.source,
        )
    else:
        app.start()

if __name__ == "__main__":
    main()
