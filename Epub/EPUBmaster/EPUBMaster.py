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
    def count_pill(cls, n: int, info_only: bool = False) -> str:
        if info_only:
            return f"{cls.CYAN}ℹ {n:>6,}{cls.RESET}"
        if n == 0:
            return f"{cls.GREEN}✓ {n:>6,}{cls.RESET}"
        if n < 50:
            return f"{cls.YELLOW}● {n:>6,}{cls.RESET}"
        return f"{cls.RED}● {n:>6,}{cls.RESET}"


_UI.enable_windows_ansi()


UI_TEXTS: Dict[str, Dict[str, str]] = {
    "es": {
        "title": "EPUB MASTER SUITE  ·  Gestión, Auditoría y Catálogo",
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
        "lbl_opt": "Tamaño",
        "lbl_authors": "Autores",
        "sec_main": "▸ FLUJO PRINCIPAL  (uso habitual)",
        "opt_i": "Incorporar lote nuevo",
        "opt_i_d": "Prepara, optimiza, fusiona sin pisar y actualiza catálogo",
        "opt_c": "Buscar en catálogo",
        "opt_c_d": "Búsqueda instantánea por título, autor, serie o sinopsis",
        "opt_a": "Auditar biblioteca",
        "opt_a_d": "Informe de salud solo lectura (panel HTML + CSV)",
        "opt_n": "Normalizar a fondo",
        "opt_n_d": "Asistente completo L1–L5 (explica cada nivel antes)",
        "sec_tools": "▸ HERRAMIENTAS INDIVIDUALES  (acciones sueltas)",
        "opt_1": "Renombrar y unificar",
        "opt_1_d": "Estándar ePubLibre, variantes de autor y [Serie]",
        "opt_2": "Gestionar duplicados",
        "opt_2_d": "Conserva versión más nueva + Revisor HTML interactivo",
        "opt_3": "Limpiar idiomas",
        "opt_3_d": "Aparta libros extranjeros verificando el texto real",
        "opt_4": "Optimizar tamaño",
        "opt_4_d": "Comprime PNG y fuentes sin pérdida (solo si ahorra ≥5%)",
        "opt_5": "Estadísticas",
        "opt_5_d": "Resumen general de autores, tamaños y formatos",
        "sec_ctrl": "▸ CONTROL Y AJUSTES",
        "enable": "Activar",
        "disable": "Desactivar",
        "sim_lbl": "Simulación",
        "undo_lbl": "Deshacer",
        "rec_lbl": "Recursivo",
        "folder_lbl": "Carpeta trabajo",
        "help_lbl": "Ayuda",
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
        "title": "EPUB MASTER SUITE  ·  Management, Audit & Catalog",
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
        "lbl_opt": "Size",
        "lbl_authors": "Authors",
        "sec_main": "▸ MAIN WORKFLOW  (everyday use)",
        "opt_i": "Import new batch",
        "opt_i_d": "Prepares, optimizes, merges safely & updates catalog",
        "opt_c": "Search catalog",
        "opt_c_d": "Instant search by title, author, series or synopsis",
        "opt_a": "Audit library",
        "opt_a_d": "Read-only health report (HTML + CSV dashboard)",
        "opt_n": "Deep normalize",
        "opt_n_d": "Full L1–L5 assistant (explains each level upfront)",
        "sec_tools": "▸ INDIVIDUAL TOOLS  (standalone actions)",
        "opt_1": "Rename & unify",
        "opt_1_d": "ePubLibre naming, author variants & [Series] order",
        "opt_2": "Manage duplicates",
        "opt_2_d": "Keeps newest revision + interactive HTML Reviewer",
        "opt_3": "Clean languages",
        "opt_3_d": "Separates foreign books verifying actual body text",
        "opt_4": "Optimize size",
        "opt_4_d": "Compresses PNGs & subsets fonts losslessly (>=5% gain)",
        "opt_5": "Statistics",
        "opt_5_d": "Overview of authors, sizes, and formats",
        "sec_ctrl": "▸ CONTROL & SETTINGS",
        "enable": "Enable",
        "disable": "Disable",
        "sim_lbl": "Simulation",
        "undo_lbl": "Undo",
        "rec_lbl": "Recursive",
        "folder_lbl": "Work folder",
        "help_lbl": "Help",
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
        w = 78
        dry_txt = self._t("sim_on") if self.dry_run else self._t("real_mode")
        rec_txt = self._t("rec_yes") if self.recursive else self._t("rec_no")
        dry_pill = _UI.badge(dry_txt, _UI.YELLOW) if self.dry_run else _UI.badge(dry_txt, _UI.GREEN)
        rec_pill = _UI.badge(rec_txt, _UI.CYAN) if self.recursive else _UI.badge(rec_txt, _UI.GRAY)
        folder_disp = str(self.folder_path or "")
        if len(folder_disp) > 60:
            folder_disp = "..." + folder_disp[-57:]

        status_visible_len = 2 + 11 + 1 + (len(dry_txt) + 2) + 2 + (len(rec_txt) + 2)
        status_pad = " " * max(1, w - status_visible_len)

        print(f"{_UI.CYAN}╔{'═' * w}╗{_UI.RESET}")
        title = self._t("title")
        print(f"{_UI.CYAN}║{_UI.RESET}{_UI.BOLD}{_UI.WHITE}{title.center(w)}{_UI.RESET}{_UI.CYAN}║{_UI.RESET}")
        print(f"{_UI.CYAN}╠{'═' * w}╣{_UI.RESET}")
        print(f"{_UI.CYAN}║{_UI.RESET}  {_UI.DIM}{self._t('library'):<11}{_UI.RESET} {_UI.WHITE}{folder_disp:<63}{_UI.RESET} {_UI.CYAN}║{_UI.RESET}")
        print(f"{_UI.CYAN}║{_UI.RESET}  {_UI.DIM}{self._t('status'):<11}{_UI.RESET} {dry_pill}  {rec_pill}{status_pad}{_UI.CYAN}║{_UI.RESET}")
        print(f"{_UI.CYAN}╚{'═' * w}╝{_UI.RESET}")

    def _render_diag_panel(self, stats_rename, stats_dupe, stats_lang, stats_opt, stats_auth) -> None:
        w = 78
        dtitle = self._t("diag_title")
        print(f"\n{_UI.BLUE}╭─{_UI.RESET} {_UI.BOLD}{_UI.BLUE}{dtitle}{_UI.RESET} {_UI.BLUE}{'─' * max(2, w - len(dtitle) - 3)}╮{_UI.RESET}")
        rows = [
            (self._t("lbl_names"),   stats_rename["needs_action"], stats_rename["description"], False),
            (self._t("lbl_authors"), stats_auth["needs_action"],   stats_auth["description"],   False),
            (self._t("lbl_dupes"),   stats_dupe["needs_action"],   stats_dupe["description"],   False),
            (self._t("lbl_langs"),   stats_lang["needs_action"],   stats_lang["description"],   False),
            (self._t("lbl_opt"),     stats_opt["needs_action"],    stats_opt["description"],    True),
        ]
        for lbl, cnt, desc, info_only in rows:
            desc_trim = desc[:52]
            pad = " " * max(1, w - 2 - 11 - 1 - 8 - 2 - len(desc_trim))
            print(
                f"{_UI.BLUE}│{_UI.RESET}  {_UI.WHITE}{lbl:<11}{_UI.RESET} "
                f"{_UI.count_pill(cnt, info_only=info_only)}  {_UI.DIM}{desc_trim}{_UI.RESET}{pad}{_UI.BLUE}│{_UI.RESET}"
            )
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

    def show_help(self) -> None:
        """Muestra la guía completa de ayuda en español o inglés según el idioma del sistema."""
        clear_screen()
        is_es = str(self.lang).lower().startswith("es")
        w = 78

        if is_es:
            print(f"{_UI.CYAN}╔{'═' * w}╗{_UI.RESET}")
            print(f"{_UI.CYAN}║{_UI.RESET}{_UI.BOLD}{_UI.WHITE}{'AYUDA · EPUB MASTER SUITE'.center(w)}{_UI.RESET}{_UI.CYAN}║{_UI.RESET}")
            print(f"{_UI.CYAN}╚{'═' * w}╝{_UI.RESET}")

            print(f"\n  {_UI.BOLD}{_UI.WHITE}¿PARA QUÉ SIRVE ESTE PROGRAMA?{_UI.RESET}")
            print(
                f"  {_UI.DIM}EPUB Master Suite es una herramienta todo-en-uno para organizar, auditar,\n"
                f"  normalizar, optimizar y buscar en bibliotecas EPUB (desde decenas hasta\n"
                f"  más de 75.000 libros) de forma rápida, segura y reversible, manteniendo\n"
                f"  compatibilidad total con lectores E-Ink, Calibre y servidores OPDS.{_UI.RESET}"
            )

            print(f"\n  {_UI.BOLD}{_UI.GREEN}▸ FLUJO PRINCIPAL (uso habitual){_UI.RESET}")
            print(f"    {_UI.BOLD}{_UI.GREEN}[I]{_UI.RESET} {_UI.WHITE}Incorporar lote nuevo:{_UI.RESET} automatiza la entrada de libros nuevos desde una")
            print(f"        carpeta temporal hacia tu biblioteca principal en 3 fases: (1) descarta")
            print(f"        repetidos exactos y extranjeros, normaliza L1–L3, renombra y optimiza;")
            print(f"        (2) mueve sin sobrescribir; (3) unifica autores/géneros/series, resuelve")
            print(f"        revisiones viejas y actualiza el catálogo SQLite. Los apartados quedan")
            print(f"        en 5 subcarpetas numeradas dentro de la carpeta de origen.")
            print(f"    {_UI.BOLD}{_UI.CYAN}[C]{_UI.RESET} {_UI.WHITE}Buscar en catálogo:{_UI.RESET} crea/actualiza incrementalmente catalogo_biblioteca.sqlite")
            print(f"        (FTS5) y busca en <10 ms por título, autor, serie, género o sinopsis,")
            print(f"        sin distinguir tildes ni mayúsculas.")
            print(f"    {_UI.BOLD}{_UI.BLUE}[A]{_UI.RESET} {_UI.WHITE}Auditar biblioteca:{_UI.RESET} escaneo 100% solo lectura con 82 reglas (EPUBaudit).")
            print(f"        Genera un panel HTML interactivo, CSVs para Excel y JSON de diagnóstico.")
            print(f"    {_UI.BOLD}{_UI.MAGENTA}[N]{_UI.RESET} {_UI.WHITE}Normalizar a fondo:{_UI.RESET} asistente por niveles (explica cada nivel antes):")
            print(f"        L1 Estructura ZIP/OPF/TOC · L2 Metadatos, géneros, series y sinopsis ·")
            print(f"        L3 Mojibake, portadas, CMYK y CSS · L4 Nombres y duplicados · L5 Tamaño.")

            print(f"\n  {_UI.BOLD}{_UI.CYAN}▸ HERRAMIENTAS INDIVIDUALES (acciones sueltas){_UI.RESET}")
            print(f"    {_UI.CYAN}[1]{_UI.RESET} {_UI.WHITE}Renombrar y unificar:{_UI.RESET} aplica formato 'Apellido, Nombre - Título' / 'VV.AA.',")
            print(f"        unifica variantes de autor (tildes/puntos/AA.VV.), mueve [Serie] tras")
            print(f"        el autor y limpia etiquetas editoriales basura.")
            print(f"    {_UI.CYAN}[2]{_UI.RESET} {_UI.WHITE}Gestionar duplicados:{_UI.RESET} conserva automáticamente la revisión más reciente")
            print(f"        (r1.0 → r1.2), evita falsos positivos entre tomos (I)/(II)/(01)/(02) o")
            print(f"        idiomas [GL]/[EN], y abre un Revisor HTML interactivo para los dudosos.")
            print(f"    {_UI.CYAN}[3]{_UI.RESET} {_UI.WHITE}Limpiar idiomas:{_UI.RESET} detecta etiquetas extranjeras y verifica el texto real")
            print(f"        interior antes de apartar libros a _BORRADOS_IDIOMA/ (nunca borra).")
            print(f"    {_UI.CYAN}[4]{_UI.RESET} {_UI.WHITE}Optimizar tamaño:{_UI.RESET} cuantiza PNG-8, limpia .epub anidados y recorta fuentes")
            print(f"        gigantes sin pérdida (fontTools). Solo reescribe si ahorra ≥5% y ≥50 KB,")
            print(f"        protege DRM/maquetación fija y valida con puerta anti-regresión.")
            print(f"    {_UI.CYAN}[5]{_UI.RESET} {_UI.WHITE}Estadísticas:{_UI.RESET} resumen de recuentos, pesos, autores únicos y formatos.")

            print(f"\n  {_UI.BOLD}{_UI.YELLOW}▸ CONTROL Y AJUSTES{_UI.RESET}")
            print(f"    {_UI.YELLOW}[6]{_UI.RESET} {_UI.WHITE}Simulación:{_UI.RESET} modo prueba (muestra cambios sin modificar ningún archivo).")
            print(f"    {_UI.YELLOW}[7]{_UI.RESET} {_UI.WHITE}Deshacer:{_UI.RESET} restaura los originales guardados en ORIGINAL/.")
            print(f"    {_UI.YELLOW}[8]{_UI.RESET} {_UI.WHITE}Recursivo:{_UI.RESET} alterna entre escanear solo la raíz o incluir subcarpetas.")
            print(f"    {_UI.YELLOW}[9]{_UI.RESET} {_UI.WHITE}Carpeta trabajo:{_UI.RESET} cambia la carpeta de biblioteca activa.")
            print(f"    {_UI.CYAN}[H]{_UI.RESET} {_UI.WHITE}Ayuda:{_UI.RESET} muestra esta pantalla (también accesible pulsando '?').")
            print(f"    {_UI.RED}[0]{_UI.RESET} {_UI.WHITE}Salir:{_UI.RESET} guarda caché y logs y cierra el programa.")

            print(f"\n  {_UI.DIM}Consejo: puedes automatizar desde consola (python EPUBMaster.py --help)")
            print(f"  o usar Incorporar_Lote_Mensual.bat para importar lotes nuevos en 1 clic.{_UI.RESET}")
        else:
            print(f"{_UI.CYAN}╔{'═' * w}╗{_UI.RESET}")
            print(f"{_UI.CYAN}║{_UI.RESET}{_UI.BOLD}{_UI.WHITE}{'HELP · EPUB MASTER SUITE'.center(w)}{_UI.RESET}{_UI.CYAN}║{_UI.RESET}")
            print(f"{_UI.CYAN}╚{'═' * w}╝{_UI.RESET}")

            print(f"\n  {_UI.BOLD}{_UI.WHITE}WHAT IS THIS PROGRAM FOR?{_UI.RESET}")
            print(
                f"  {_UI.DIM}EPUB Master Suite is an all-in-one toolkit to organize, audit, normalize,\n"
                f"  optimize, and search EPUB libraries (from dozens to 75,000+ books) safely\n"
                f"  and reversibly, keeping full compatibility with E-Ink readers, Calibre,\n"
                f"  and OPDS servers.{_UI.RESET}"
            )

            print(f"\n  {_UI.BOLD}{_UI.GREEN}▸ MAIN WORKFLOW (everyday use){_UI.RESET}")
            print(f"    {_UI.BOLD}{_UI.GREEN}[I]{_UI.RESET} {_UI.WHITE}Import new batch:{_UI.RESET} automates adding new books from a staging folder into")
            print(f"        your main library in 3 phases: (1) filters exact dupes & foreign books,")
            print(f"        normalizes L1–L3, renames & optimizes; (2) merges safely without")
            print(f"        overwriting; (3) unifies authors/genres/series, resolves old revisions,")
            print(f"        and updates the SQLite catalog. Rejections stay inside the source folder.")
            print(f"    {_UI.BOLD}{_UI.CYAN}[C]{_UI.RESET} {_UI.WHITE}Search catalog:{_UI.RESET} incrementally builds catalogo_biblioteca.sqlite (FTS5)")
            print(f"        for <10 ms accent-insensitive search across title, author, series,")
            print(f"        genres, and synopsis.")
            print(f"    {_UI.BOLD}{_UI.BLUE}[A]{_UI.RESET} {_UI.WHITE}Audit library:{_UI.RESET} 100% read-only 82-rule check (EPUBaudit) exporting an")
            print(f"        interactive HTML dashboard, Excel-ready CSVs, and JSON.")
            print(f"    {_UI.BOLD}{_UI.MAGENTA}[N]{_UI.RESET} {_UI.WHITE}Deep normalize:{_UI.RESET} leveled assistant (explains each level before running):")
            print(f"        L1 ZIP/OPF/TOC · L2 Metadata, genres, series & synopses ·")
            print(f"        L3 Mojibake, covers, CMYK & CSS · L4 Filenames & dupes · L5 Size.")

            print(f"\n  {_UI.BOLD}{_UI.CYAN}▸ INDIVIDUAL TOOLS (standalone actions){_UI.RESET}")
            print(f"    {_UI.CYAN}[1]{_UI.RESET} {_UI.WHITE}Rename & unify:{_UI.RESET} enforces 'Last, First - Title' / 'VV.AA.', unifies author")
            print(f"        variants (accents/dots/AA.VV.), moves [Series] after author, and strips")
            print(f"        junk edition tags.")
            print(f"    {_UI.CYAN}[2]{_UI.RESET} {_UI.WHITE}Manage duplicates:{_UI.RESET} auto-keeps newest revision (r1.0 → r1.2), protects")
            print(f"        distinct volumes (I)/(II)/(01)/(02) and language tags [GL]/[EN], and")
            print(f"        opens an interactive HTML Reviewer for ambiguous groups.")
            print(f"    {_UI.CYAN}[3]{_UI.RESET} {_UI.WHITE}Clean languages:{_UI.RESET} checks real interior text before moving foreign books")
            print(f"        to _BORRADOS_IDIOMA/ (never deletes).")
            print(f"    {_UI.CYAN}[4]{_UI.RESET} {_UI.WHITE}Optimize size:{_UI.RESET} PNG-8 quantization, nested .epub cleanup, and lossless")
            print(f"        font subsetting (fontTools). Only rewrites if savings >=5% & >=50 KB,")
            print(f"        with DRM/fixed-layout guards and anti-regression verification.")
            print(f"    {_UI.CYAN}[5]{_UI.RESET} {_UI.WHITE}Statistics:{_UI.RESET} overview of counts, sizes, unique authors, and formats.")

            print(f"\n  {_UI.BOLD}{_UI.YELLOW}▸ CONTROL & SETTINGS{_UI.RESET}")
            print(f"    {_UI.YELLOW}[6]{_UI.RESET} {_UI.WHITE}Simulation:{_UI.RESET} dry-run mode (previews actions without touching files).")
            print(f"    {_UI.YELLOW}[7]{_UI.RESET} {_UI.WHITE}Undo:{_UI.RESET} restores backed-up originals from ORIGINAL/.")
            print(f"    {_UI.YELLOW}[8]{_UI.RESET} {_UI.WHITE}Recursive:{_UI.RESET} toggles between root-only and subfolder scanning.")
            print(f"    {_UI.YELLOW}[9]{_UI.RESET} {_UI.WHITE}Work folder:{_UI.RESET} switches the active library folder.")
            print(f"    {_UI.CYAN}[H]{_UI.RESET} {_UI.WHITE}Help:{_UI.RESET} shows this screen (also accessible via '?').")
            print(f"    {_UI.RED}[0]{_UI.RESET} {_UI.WHITE}Exit:{_UI.RESET} saves cache & logs and closes the app.")

            print(f"\n  {_UI.DIM}Tip: use CLI mode (python EPUBMaster.py --help) or the 1-click")
            print(f"  Incorporar_Lote_Mensual.bat launcher for monthly batch imports.{_UI.RESET}")

    def show_menu(self) -> None:
        while True:
            self.run_diagnostics()
            dry_label = self._t("disable") if self.dry_run else self._t("enable")

            print(f"\n  {_UI.BOLD}{_UI.GREEN}{self._t('sec_main')}{_UI.RESET}")
            print(f"    {_UI.BOLD}{_UI.GREEN}[I]{_UI.RESET} {_UI.WHITE}{self._t('opt_i'):<23}{_UI.RESET} {_UI.DIM}{self._t('opt_i_d')}{_UI.RESET}")
            print(f"    {_UI.BOLD}{_UI.CYAN}[C]{_UI.RESET} {_UI.WHITE}{self._t('opt_c'):<23}{_UI.RESET} {_UI.DIM}{self._t('opt_c_d')}{_UI.RESET}")
            print(f"    {_UI.BOLD}{_UI.BLUE}[A]{_UI.RESET} {_UI.WHITE}{self._t('opt_a'):<23}{_UI.RESET} {_UI.DIM}{self._t('opt_a_d')}{_UI.RESET}")
            print(f"    {_UI.BOLD}{_UI.MAGENTA}[N]{_UI.RESET} {_UI.WHITE}{self._t('opt_n'):<23}{_UI.RESET} {_UI.DIM}{self._t('opt_n_d')}{_UI.RESET}")

            print(f"\n  {_UI.BOLD}{_UI.CYAN}{self._t('sec_tools')}{_UI.RESET}")
            print(f"    {_UI.CYAN}[1]{_UI.RESET} {self._t('opt_1'):<23} {_UI.DIM}{self._t('opt_1_d')}{_UI.RESET}")
            print(f"    {_UI.CYAN}[2]{_UI.RESET} {self._t('opt_2'):<23} {_UI.DIM}{self._t('opt_2_d')}{_UI.RESET}")
            print(f"    {_UI.CYAN}[3]{_UI.RESET} {self._t('opt_3'):<23} {_UI.DIM}{self._t('opt_3_d')}{_UI.RESET}")
            print(f"    {_UI.CYAN}[4]{_UI.RESET} {self._t('opt_4'):<23} {_UI.DIM}{self._t('opt_4_d')}{_UI.RESET}")
            print(f"    {_UI.CYAN}[5]{_UI.RESET} {self._t('opt_5'):<23} {_UI.DIM}{self._t('opt_5_d')}{_UI.RESET}")

            print(f"\n  {_UI.BOLD}{_UI.YELLOW}{self._t('sec_ctrl')}{_UI.RESET}")
            print(
                f"    {_UI.YELLOW}[6]{_UI.RESET} {dry_label} {self._t('sim_lbl')}   "
                f"{_UI.YELLOW}[7]{_UI.RESET} {self._t('undo_lbl')}   "
                f"{_UI.YELLOW}[8]{_UI.RESET} {self._t('rec_lbl')}   "
                f"{_UI.YELLOW}[9]{_UI.RESET} {self._t('folder_lbl')}   "
                f"{_UI.CYAN}[H]{_UI.RESET} {self._t('help_lbl')}   "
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
                elif choice in ('H', '?'):
                    self.show_help()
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

            if choice in ['1', '2', '3', '4', '5', '6', '7', '8', 'A', 'N', 'C', 'I', 'H', '?']:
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
