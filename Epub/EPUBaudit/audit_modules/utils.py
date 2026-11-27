"""
Utilidades comunes para EPUBaudit: configuración, logging unificado,
descubrimiento seguro de EPUBs y helpers de consola Windows/POSIX.
"""

import os
import sys
import json
import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Union

CONFIG_FILENAME = "config.json"
LOG_FILENAME = "epubaudit.log"

DEFAULT_CONFIG: Dict[str, Any] = {
    "profile": "deep",
    "recursive_scan": True,
    "workers": 0,
    "max_chapter_kb": 300,
    "max_image_width_px": 2000,
    "max_image_size_kb": 1500,
    "min_cover_width_px": 300,
    "min_book_words": 300,
    "max_windows_path_len": 255,
    "max_xhtml_sample_per_book": 60,
    "max_images_check_per_book": 80,
    "enable_cache": True,
    "excluded_dirs": [
        "ORIGINAL",
        "DOUBT",
        "_BORRADOS_IDIOMA",
        "POSIBLES_DUPLICADOS",
        "_PORTADAS",
        ".git",
        "reports",
    ],
    "html_max_rows": 5000,
    "last_folder": "",
}


def get_project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def load_config(config_path: Optional[Path] = None) -> Dict[str, Any]:
    path = config_path or (get_project_root() / CONFIG_FILENAME)
    cfg = dict(DEFAULT_CONFIG)
    if path.exists():
        try:
            with open(path, "r", encoding="utf-8") as f:
                user_cfg = json.load(f)
                if isinstance(user_cfg, dict):
                    cfg.update(user_cfg)
        except Exception:
            pass
    else:
        save_config(cfg, path)
    return cfg


def save_config(cfg: Dict[str, Any], config_path: Optional[Path] = None) -> None:
    path = config_path or (get_project_root() / CONFIG_FILENAME)
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
    except Exception:
        pass


class AuditLogger:
    """Logger sencillo a fichero sin interceptar stdout (seguro con multiprocessing)."""

    def __init__(self, log_path: Optional[Path] = None):
        self.log_path = log_path or (get_project_root() / LOG_FILENAME)

    def write(self, message: str) -> None:
        ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(f"[{ts}] {message}\n")
        except Exception:
            pass


logger = AuditLogger()


def clear_screen() -> None:
    if sys.stdout.isatty():
        os.system("cls" if os.name == "nt" else "clear")


def print_banner(title: str, char: str = "=", width: int = 68) -> None:
    print(f"\n{char * width}")
    print(title.center(width))
    print(f"{char * width}\n")


def bytes_to_human(num_bytes: int) -> str:
    if num_bytes >= 1024**3:
        return f"{num_bytes / 1024**3:.2f} GB"
    if num_bytes >= 1024**2:
        return f"{num_bytes / 1024**2:.2f} MB"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes} B"


def print_progress(current: int, total: int, prefix: str = "", suffix: str = "", length: int = 26) -> None:
    if total <= 0:
        return
    pct = (current / total) * 100.0
    filled = int(length * current // total)
    bar = "█" * filled + "░" * (length - filled)
    line = f"\r{prefix} [{bar}] {pct:5.1f}% ({current:,}/{total:,}) {suffix}"
    sys.stdout.write(line.ljust(95))
    sys.stdout.flush()
    if current >= total:
        sys.stdout.write("\n")
        sys.stdout.flush()


def find_epub_files(
    folder_path: Union[str, Path],
    recursive: bool = True,
    excluded_dirs: Optional[Set[str]] = None,
) -> List[Path]:
    """
    Descubre todos los .epub en la carpeta objetivo en modo estrictamente solo lectura.
    Ignora directorios de trabajo/respaldo configurados.
    """
    folder = Path(folder_path)
    if not folder.exists() or not folder.is_dir():
        return []

    excluded = {d.lower() for d in (excluded_dirs or set(DEFAULT_CONFIG["excluded_dirs"]))}

    if not recursive:
        return sorted(
            [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == ".epub"],
            key=lambda p: p.name.lower(),
        )

    results: List[Path] = []
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d.lower() not in excluded]
        for fname in files:
            if fname.lower().endswith(".epub"):
                results.append(Path(root) / fname)

    results.sort(key=lambda p: str(p).lower())
    return results


def input_path(prompt: str, default_value: str = "") -> str:
    while True:
        raw = input(prompt).strip().strip('"').strip("'")
        if not raw and default_value:
            raw = default_value
        if not raw:
            raw = os.getcwd()
        if os.path.isdir(raw):
            return os.path.abspath(raw)
        print(f"Error: '{raw}' no es una carpeta válida.")
