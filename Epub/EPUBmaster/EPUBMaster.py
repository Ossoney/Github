import os
import sys
import time
import argparse
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from typing import Optional, Tuple, Dict, Any, List

from epub_modules.utils import (
    logger, get_system_language, clear_screen, print_banner,
    input_path, load_config, save_config, metadata_cache
)
from epub_modules.renamer import RenamerModule
from epub_modules.optimizer import OptimizerModule
from epub_modules.lang_cleaner import LangCleanerModule
from epub_modules.dupe_finder import DupeFinderModule
from epub_modules.stats import StatsModule
from epub_modules.audit_bridge import AuditNormModule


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

        # Cache de diagnóstico
        self._diag_cache = None
        self._diag_cache_time = 0
        self.diagnostics_ttl = int(self.config.get("diagnostics_cache_ttl", 30))

    def select_folder(self) -> None:
        clear_screen()
        print_banner("EPUB MASTER SUITE - CONFIGURACIÓN")
        print("Por favor, selecciona la carpeta donde tienes tu biblioteca de libros.")
        self.folder_path = input_path("Ruta de la carpeta (Enter para actual): ")
        logger.set_folder(self.folder_path)
        self._invalidate_cache()

    def _invalidate_cache(self) -> None:
        self._diag_cache = None
        self._diag_cache_time = 0

    def _render_header(self) -> None:
        w = 72
        dry_pill = _UI.badge("SIMULACIÓN ACTIVA", _UI.YELLOW) if self.dry_run else _UI.badge("MODO REAL", _UI.GREEN)
        rec_pill = _UI.badge("RECURSIVO: SÍ", _UI.CYAN) if self.recursive else _UI.badge("SOLO RAÍZ", _UI.GRAY)
        folder_disp = str(self.folder_path or "")
        if len(folder_disp) > 54:
            folder_disp = "..." + folder_disp[-51:]

        print(f"{_UI.CYAN}╔{'═' * w}╗{_UI.RESET}")
        title = "EPUB MASTER SUITE  ·  Gestión, Auditoría y Normalización"
        print(f"{_UI.CYAN}║{_UI.RESET}{_UI.BOLD}{_UI.WHITE}{title.center(w)}{_UI.RESET}{_UI.CYAN}║{_UI.RESET}")
        print(f"{_UI.CYAN}╠{'═' * w}╣{_UI.RESET}")
        print(f"{_UI.CYAN}║{_UI.RESET}  {_UI.DIM}Biblioteca:{_UI.RESET} {_UI.WHITE}{folder_disp:<57}{_UI.RESET} {_UI.CYAN}║{_UI.RESET}")
        print(f"{_UI.CYAN}║{_UI.RESET}  {_UI.DIM}Estado:{_UI.RESET}     {dry_pill}  {rec_pill}")
        print(f"{_UI.CYAN}╚{'═' * w}╝{_UI.RESET}")

    def _render_diag_panel(self, stats_rename, stats_dupe, stats_lang, stats_opt) -> None:
        w = 72
        print(f"\n{_UI.BLUE}╭─{_UI.RESET} {_UI.BOLD}{_UI.BLUE}DIAGNÓSTICO RÁPIDO{_UI.RESET} {_UI.BLUE}{'─' * (w - 21)}╮{_UI.RESET}")
        rows = [
            ("Nombres",    stats_rename["needs_action"], stats_rename["description"]),
            ("Duplicados", stats_dupe["needs_action"],   stats_dupe["description"]),
            ("Idiomas",    stats_lang["needs_action"],   stats_lang["description"]),
            ("Optimizar",  stats_opt["needs_action"],    stats_opt["description"]),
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
        print(f"\n{_UI.DIM}  Analizando biblioteca en paralelo...{_UI.RESET}", end="\r")
        with ThreadPoolExecutor(max_workers=4) as _ex:
            _f1 = _ex.submit(self.renamer.analyze, self.folder_path, None, self.recursive)
            _f2 = _ex.submit(self.dupe_finder.analyze, self.folder_path, None, self.recursive)
            _f3 = _ex.submit(self.cleaner.analyze, self.folder_path, None, self.recursive)
            _f4 = _ex.submit(self.optimizer.analyze, self.folder_path, 2.0, self.recursive)
            stats_rename = _f1.result()
            stats_dupe   = _f2.result()
            stats_lang   = _f3.result()
            stats_opt    = _f4.result()

        clear_screen()
        self._render_header()
        self._render_diag_panel(stats_rename, stats_dupe, stats_lang, stats_opt)

        self._diag_cache = (stats_rename, stats_dupe, stats_lang, stats_opt)
        self._diag_cache_time = now
        return self._diag_cache

    def _show_dry_run_status(self) -> str:
        return " [MODO SIMULACIÓN ACTIVO]" if self.dry_run else ""

    def show_menu(self) -> None:
        while True:
            self.run_diagnostics()
            dry_label = "Desactivar" if self.dry_run else "Activar"

            print(f"\n  {_UI.BOLD}{_UI.CYAN}▸ GESTIÓN Y LIMPIEZA{_UI.RESET}")
            print(f"    {_UI.CYAN}[1]{_UI.RESET} Renombrar archivos       {_UI.DIM}Apellido, Nombre - Título / VV.AA.{_UI.RESET}")
            print(f"    {_UI.CYAN}[2]{_UI.RESET} Gestionar duplicados     {_UI.DIM}Auto-versiones + Revisor HTML interactivo{_UI.RESET}")
            print(f"    {_UI.CYAN}[3]{_UI.RESET} Limpiar idiomas          {_UI.DIM}Verifica texto real antes de mover a _BORRADOS_IDIOMA{_UI.RESET}")
            print(f"    {_UI.CYAN}[4]{_UI.RESET} Optimizar EPUBs          {_UI.DIM}Comprime imágenes + guardia DRM/fixed-layout + verifier{_UI.RESET}")
            print(f"    {_UI.CYAN}[5]{_UI.RESET} Estadísticas             {_UI.DIM}Resumen general de autores, tamaños y formatos{_UI.RESET}")

            print(f"\n  {_UI.BOLD}{_UI.MAGENTA}▸ AUDITORÍA Y NORMALIZACIÓN AVANZADA (EPUBaudit){_UI.RESET}")
            print(f"    {_UI.MAGENTA}[A]{_UI.RESET} Auditar biblioteca       {_UI.DIM}Solo lectura · 81 reglas · Panel HTML + CSV{_UI.RESET}")
            print(f"    {_UI.MAGENTA}[N]{_UI.RESET} Normalizar biblioteca    {_UI.DIM}Niveles L1-L4 · ORIGINAL/ o directo + anti-regresión{_UI.RESET}")

            print(f"\n  {_UI.BOLD}{_UI.GRAY}▸ CONTROL Y CONFIGURACIÓN{_UI.RESET}")
            print(
                f"    {_UI.YELLOW}[6]{_UI.RESET} {dry_label} Simulación   "
                f"{_UI.YELLOW}[7]{_UI.RESET} Restaurar   "
                f"{_UI.YELLOW}[8]{_UI.RESET} Recursivo   "
                f"{_UI.YELLOW}[9]{_UI.RESET} Carpeta   "
                f"{_UI.RED}[0]{_UI.RESET} Salir"
            )

            choice = input(f"\n  {_UI.BOLD}Selecciona una opción ❯ {_UI.RESET}").strip().upper()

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
                    self.optimizer.run(self.folder_path, dry_run=self.dry_run, recursive=self.recursive)
                    self._invalidate_cache()
                elif choice == '5':
                    self.stats.run(self.folder_path, recursive=self.recursive)
                elif choice == 'A':
                    prof = input("Perfil de auditoría ([F]ast rápido / [D]eep completo, Enter=Fast): ").strip().lower()
                    profile = "deep" if prof.startswith("d") else "fast"
                    self.audit_norm.run_audit(self.folder_path, profile=profile, recursive=self.recursive)
                elif choice == 'N':
                    raw_lvl = input("Niveles a aplicar (ej. 1,2 o 1,2,3,4 | Enter=1,2): ").strip()
                    lvls = [int(x) for x in raw_lvl.split(",") if x.strip() in ("1", "2", "3", "4")] or [1, 2]
                    nb = input("¿Omitir copia ORIGINAL/ para ahorrar espacio en disco? (s/N): ").strip().lower() in ("s", "y")
                    self.audit_norm.run_normalize(
                        self.folder_path, levels=lvls, dry_run=self.dry_run, recursive=self.recursive, no_backup=nb
                    )
                    self._invalidate_cache()
                elif choice == '6':
                    self.dry_run = not self.dry_run
                    estado = "ACTIVADO" if self.dry_run else "DESACTIVADO"
                    print(f"\nModo Simulación {estado}.")
                    if self.dry_run:
                        print("Las operaciones mostrarán lo que harían SIN modificar ningún archivo.")
                elif choice == '7':
                    self.renamer.restore_originals(self.folder_path, dry_run=self.dry_run)
                    self._invalidate_cache()
                elif choice == '8':
                    self.recursive = not self.recursive
                    self.config['recursive_scan'] = self.recursive
                    save_config(self.config)
                    estado = "ACTIVADO (incluye subcarpetas)" if self.recursive else "DESACTIVADO (solo raíz)"
                    print(f"\nEscaneo recursivo {estado}.")
                    self._invalidate_cache()
                elif choice == '9':
                    self.select_folder()
                elif choice == '0':
                    print("¡Hasta luego!")
                    metadata_cache.save()
                    logger.close()
                    sys.exit(0)
                else:
                    input("Opción no válida. Enter para continuar...")
                    continue
            except Exception as e:
                logger.log(f"Error inesperado en la opción {choice}: {e}")
                print(f"\n[Error inesperado] {e}")

            if choice in ['1', '2', '3', '4', '5', '6', '7', '8', 'A', 'N']:
                input("\nPresiona ENTER para volver al menú...")

    def run_cli_action(
        self,
        action: str,
        profile: str = "fast",
        levels: Optional[List[int]] = None,
        no_backup: bool = False,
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
            self.optimizer.run(self.folder_path, dry_run=self.dry_run, recursive=self.recursive)
        elif act in ('stats', 'estadisticas', '5'):
            self.stats.run(self.folder_path, recursive=self.recursive)
        elif act in ('audit', 'auditar', 'a'):
            self.audit_norm.run_audit(self.folder_path, profile=profile, recursive=self.recursive)
        elif act in ('normalize', 'normalizar', 'n'):
            self.audit_norm.run_normalize(
                self.folder_path, levels=levels or [1, 2], dry_run=self.dry_run, recursive=self.recursive, no_backup=no_backup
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
            print("\n\nSalida forzada por el usuario.")
            metadata_cache.save()
            logger.close()
            sys.exit(0)

def main() -> None:
    parser = argparse.ArgumentParser(description="EPUB Master Suite - Gestión masiva de bibliotecas EPUB")
    parser.add_argument("--folder", "-f", type=str, help="Ruta de la carpeta con los libros EPUB")
    parser.add_argument("--action", "-a", type=str, choices=['rename', 'dupes', 'clean-lang', 'optimize', 'stats', 'audit', 'normalize', 'restore'],
                        help="Acción automática a ejecutar en modo CLI (sin menú interactivo)")
    parser.add_argument("--profile", choices=['fast', 'deep'], default='fast', help="Perfil para --action audit")
    parser.add_argument("--levels", type=str, default='1,2', help="Niveles para --action normalize (ej. 1,2 o 1,2,3,4)")
    parser.add_argument("--no-backup", action="store_true", help="Omitir carpeta ORIGINAL/ en --action normalize")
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
        lvls = [int(x) for x in args.levels.split(",") if x.strip() in ("1", "2", "3", "4")] or [1, 2]
        app.run_cli_action(args.action, profile=args.profile, levels=lvls, no_backup=args.no_backup)
    else:
        app.start()

if __name__ == "__main__":
    main()
