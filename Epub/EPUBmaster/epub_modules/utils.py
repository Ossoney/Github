import os
import sys
import re
import json
import stat
import time
import shutil
import locale
import datetime
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional, Tuple, Dict, Any, List, Set, Union

# =========================================================
# CONFIGURACIÓN GLOBAL
# =========================================================

LOG_FILENAME = "epubmaster.log"
CONFIG_FILENAME = "config.json"
CACHE_FILENAME = ".epub_metadata_cache.json"

EXCLUDED_DIRS: Set[str] = {
    'ORIGINAL', 'DOUBT', '_BORRADOS_IDIOMA',
    'POSIBLES_DUPLICADOS', '_PORTADAS', '.git'
}

DEFAULT_CONFIG: Dict[str, Any] = {
    "quality_compression": 75,
    "max_image_width": 1000,
    "umbral_similitud": 0.85,
    "recursive_scan": False,
    "diagnostics_cache_ttl": 30,
    "enable_metadata_cache": True
}

def get_project_root() -> Path:
    """Devuelve la ruta absoluta del directorio raíz del programa."""
    return Path(__file__).resolve().parent.parent

def load_config() -> Dict[str, Any]:
    """Carga config.json combinándolo con los valores por defecto."""
    config_path = get_project_root() / CONFIG_FILENAME
    cfg = DEFAULT_CONFIG.copy()
    if config_path.exists():
        try:
            with open(config_path, 'r', encoding='utf-8') as f:
                user_cfg = json.load(f)
                if isinstance(user_cfg, dict):
                    cfg.update(user_cfg)
        except Exception:
            pass
    else:
        save_config(cfg)
    return cfg

def save_config(config_data: Dict[str, Any]) -> None:
    """Guarda la configuración actual en config.json."""
    config_path = get_project_root() / CONFIG_FILENAME
    try:
        with open(config_path, 'w', encoding='utf-8') as f:
            json.dump(config_data, f, indent=2, ensure_ascii=False)
    except Exception:
        pass

# =========================================================
# GESTIÓN DE IDIOMA
# =========================================================

def get_system_language() -> str:
    """Detecta el idioma del sistema. Devuelve 'es' si es español, 'en' si no."""
    try:
        lang_code = locale.getlocale()[0]
        if lang_code and lang_code.lower().startswith('es'):
            return 'es'
    except Exception:
        pass
    lang_env = os.environ.get('LANG', 'en_US')
    if lang_env and lang_env.lower().startswith('es'):
        return 'es'
    return 'en'

# =========================================================
# LOGGING UNIFICADO
# =========================================================

class _TeeStream:
    """Duplica la salida: escribe en la consola original Y en el fichero de log."""
    def __init__(self, original_stream, file_handle):
        self._original = original_stream
        self._file = file_handle

    def write(self, data: str) -> None:
        self._original.write(data)
        if self._file and not self._file.closed:
            try:
                self._file.write(data)
            except Exception:
                pass

    def flush(self) -> None:
        self._original.flush()
        if self._file and not self._file.closed:
            try:
                self._file.flush()
            except Exception:
                pass

    def fileno(self) -> int:
        return self._original.fileno()

    def isatty(self) -> bool:
        return self._original.isatty()


class Logger:
    def __init__(self):
        self.doc_dir = str(get_project_root())
        self.log_file_path = os.path.join(self.doc_dir, LOG_FILENAME)
        self.file_handle = None
        self._original_stdout = sys.stdout

        try:
            self.file_handle = open(self.log_file_path, 'a', encoding='utf-8')
            sys.stdout = _TeeStream(self._original_stdout, self.file_handle)
            timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self.file_handle.write(f"\n{'='*60}\n")
            self.file_handle.write(f"  SESIÓN INICIADA: {timestamp}\n")
            self.file_handle.write(f"{'='*60}\n")
            self.file_handle.flush()
        except Exception as e:
            sys.stderr.write(f"[LOG ERROR] No se pudo crear archivo de log: {e}\n")

    def set_folder(self, folder_path: Union[str, Path]) -> None:
        print(f"[LOG] Carpeta de trabajo: {folder_path}")

    def log(self, message: str) -> None:
        print(message)

    def file_only(self, message: str) -> None:
        """Escribe exclusivamente en el archivo de log sin imprimir en la consola."""
        if self.file_handle and not self.file_handle.closed:
            try:
                self.file_handle.write(f"{message}\n")
                self.file_handle.flush()
            except Exception:
                pass

    def close(self) -> None:
        if self.file_handle and not self.file_handle.closed:
            timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            try:
                self.file_handle.write(f"{'='*60}\n")
                self.file_handle.write(f"  SESIÓN FINALIZADA: {timestamp}\n")
                self.file_handle.write(f"{'='*60}\n")
                self.file_handle.flush()
            except Exception:
                pass
            sys.stdout = self._original_stdout
            self.file_handle.close()
            self.file_handle = None

logger = Logger()

# =========================================================
# UI HELPERS & PROGRESO
# =========================================================

def clear_screen() -> None:
    os.system('cls' if os.name == 'nt' else 'clear')

def print_banner(title: str, char: str = '=') -> None:
    width = 60
    print(f"\n{char * width}")
    print(f"{title.center(width)}")
    print(f"{char * width}\n")

def ask_yes_no(question: str, lang: str = 'es') -> bool:
    opts = "S/N" if lang == 'es' else "Y/N"
    affirmative = ['S', 'Y']
    while True:
        response = input(f"{question} ({opts}): ").strip().upper()
        if not response:
            continue
        if response in affirmative:
            return True
        if response in ['N']:
            return False

def input_path(prompt: str, default_current: bool = True) -> str:
    while True:
        path_str = input(prompt).strip()
        if not path_str and default_current:
            return os.getcwd()
        if os.path.isdir(path_str):
            return path_str
        else:
            print(f"Error: '{path_str}' no es un directorio válido.")

def print_progress(current: int, total: int, prefix: str = "", suffix: str = "", length: int = 25) -> None:
    """Imprime una barra de progreso limpia con retorno de carro."""
    if total <= 0:
        return
    percent = (current / total) * 100
    filled = int(length * current // total)
    bar = '█' * filled + '░' * (length - filled)
    line = f"\r{prefix} [{bar}] {percent:5.1f}% ({current}/{total}) {suffix}"
    sys.stdout.write(line.ljust(85))
    sys.stdout.flush()
    if current >= total:
        sys.stdout.write("\n")
        sys.stdout.flush()

# =========================================================
# OPERACIONES DE ARCHIVO SEGURAS EN WINDOWS
# =========================================================

def safe_replace(src: Union[str, Path], dst: Union[str, Path], retries: int = 5, delay: float = 0.1) -> None:
    """
    Reemplaza dst con src de forma robusta y segura en Windows.
    Limpia atributos de solo lectura (FILE_ATTRIBUTE_READONLY) y gestiona
    bloqueos transitorios del sistema (Windows Search Indexer, antivirus).
    """
    src_p = Path(src)
    dst_p = Path(dst)

    for p in (dst_p, src_p):
        try:
            if p.exists():
                os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
        except Exception:
            pass

    for attempt in range(retries):
        try:
            src_p.replace(dst_p)
            return
        except PermissionError:
            if attempt < retries - 1:
                time.sleep(delay)
            else:
                try:
                    if dst_p.exists():
                        os.chmod(dst_p, stat.S_IWRITE | stat.S_IREAD)
                    shutil.copyfile(str(src_p), str(dst_p))
                    src_p.unlink(missing_ok=True)
                    return
                except Exception as ex:
                    raise ex

# =========================================================
# BÚSQUEDA UNIFICADA DE ARCHIVOS EPUB
# =========================================================

def find_epub_files(folder_path: Union[str, Path], recursive: bool = False) -> List[Path]:
    """
    Encuentra todos los archivos EPUB en la carpeta objetivo.
    Si recursive=True, busca en subdirectorios ignorando carpetas reservadas.
    """
    folder = Path(folder_path)
    if not folder.exists():
        return []

    if not recursive:
        return [f for f in folder.glob("*.epub") if f.is_file()]

    results: List[Path] = []
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in EXCLUDED_DIRS]
        for file in files:
            if file.lower().endswith('.epub'):
                results.append(Path(root) / file)
    return results

# =========================================================
# CACHÉ PERSISTENTE DE METADATOS
# =========================================================

class MetadataCache:
    """Caché persistente en disco (JSON) de metadatos de libros (título, autor, mtime, tamaño)."""
    def __init__(self):
        self.cache_file = get_project_root() / CACHE_FILENAME
        self._cache: Dict[str, Dict[str, Any]] = {}
        self._dirty: bool = False
        self._load()

    def _load(self) -> None:
        if self.cache_file.exists():
            try:
                with open(self.cache_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        self._cache = data
            except Exception:
                self._cache = {}

    def get(self, epub_path: Union[str, Path]) -> Tuple[Optional[str], Optional[str]]:
        path = Path(epub_path)
        try:
            st = path.stat()
            key = str(path.resolve())
            cached = self._cache.get(key)
            if cached and cached.get('mtime') == st.st_mtime and cached.get('size') == st.st_size:
                return cached.get('title'), cached.get('author')
        except Exception:
            pass
        return None, None

    def set(self, epub_path: Union[str, Path], title: Optional[str], author: Optional[str]) -> None:
        path = Path(epub_path)
        try:
            st = path.stat()
            key = str(path.resolve())
            self._cache[key] = {
                'title': title,
                'author': author,
                'mtime': st.st_mtime,
                'size': st.st_size
            }
            self._dirty = True
        except Exception:
            pass

    def save(self) -> None:
        if not self._dirty:
            return
        tmp_file = self.cache_file.with_suffix('.tmp')
        try:
            with open(tmp_file, 'w', encoding='utf-8') as f:
                json.dump(self._cache, f, indent=2, ensure_ascii=False)
            tmp_file.replace(self.cache_file)
            self._dirty = False
        except Exception:
            if tmp_file.exists():
                try:
                    tmp_file.unlink()
                except Exception:
                    pass

metadata_cache = MetadataCache()

# =========================================================
# EXTRACCIÓN RÁPIDA DE METADATOS EPUB (ZIP + XML)
# =========================================================

def get_epub_metadata_fast(epub_path: Union[str, Path]) -> Tuple[Optional[str], Optional[str]]:
    """
    Extrae título y autor directamente leyendo el archivo OPF del ZIP.
    Es de 15 a 50 veces más rápido que ebooklib.read_epub().
    """
    try:
        with zipfile.ZipFile(str(epub_path), 'r') as z:
            opf_rel = None
            try:
                container_data = z.read('META-INF/container.xml')
                root = ET.fromstring(container_data)
                for elem in root.iter():
                    if elem.tag.endswith('rootfile'):
                        opf_rel = elem.attrib.get('full-path')
                        if opf_rel:
                            break
            except Exception:
                pass

            if not opf_rel:
                for name in z.namelist():
                    if name.lower().endswith('.opf'):
                        opf_rel = name
                        break

            if not opf_rel or opf_rel not in z.namelist():
                return None, None

            opf_data = z.read(opf_rel)
            opf_root = ET.fromstring(opf_data)

            title = ""
            creator = ""

            for elem in opf_root.iter():
                tag_lower = elem.tag.lower()
                if tag_lower.endswith('title') and not title:
                    title = (elem.text or "").strip()
                elif tag_lower.endswith('creator') and not creator:
                    creator = (elem.text or "").strip()
                if title and creator:
                    break

            return (title if title else None), (creator if creator else None)
    except Exception:
        return None, None

def get_epub_metadata_cached(epub_path: Union[str, Path], use_cache: bool = True) -> Tuple[Optional[str], Optional[str]]:
    """Obtiene metadatos usando caché en disco si está activado, o extrayendo y guardando."""
    if use_cache:
        title, author = metadata_cache.get(epub_path)
        if title is not None or author is not None:
            return title, author

    title, author = get_epub_metadata_fast(epub_path)
    if use_cache and (title is not None or author is not None):
        metadata_cache.set(epub_path, title, author)
    return title, author

def update_epub_author_metadata(epub_path: Union[str, Path], new_author: str = "VV.AA.") -> bool:
    """
    Actualiza el metadato de autor (dc:creator) dentro del OPF del archivo EPUB.
    Preserva mimetype al inicio sin comprimir y realiza reemplazo atómico.
    """
    path = Path(epub_path)
    tmp_path = path.with_suffix(".tmp_meta")

    try:
        with zipfile.ZipFile(str(path), 'r') as zin:
            opf_rel = None
            try:
                container_data = zin.read('META-INF/container.xml')
                root = ET.fromstring(container_data)
                for elem in root.iter():
                    if elem.tag.endswith('rootfile'):
                        opf_rel = elem.attrib.get('full-path')
                        if opf_rel:
                            break
            except Exception:
                pass

            if not opf_rel:
                for name in zin.namelist():
                    if name.lower().endswith('.opf'):
                        opf_rel = name
                        break

            if not opf_rel or opf_rel not in zin.namelist():
                return False

            opf_content = zin.read(opf_rel).decode('utf-8', errors='replace')

            creator_pattern = re.compile(
                r'(<[^:>]*:?creator\b[^>]*>)(.*?)(</[^:>]*:?creator>)',
                re.IGNORECASE | re.DOTALL
            )

            if creator_pattern.search(opf_content):
                updated_opf = creator_pattern.sub(rf'\g<1>{new_author}\g<3>', opf_content)
                updated_opf = re.sub(
                    r'(file-as\s*=\s*["\'])([^"\']*)(["\'])',
                    rf'\g<1>{new_author}\g<3>',
                    updated_opf,
                    flags=re.IGNORECASE
                )
            else:
                metadata_match = re.search(r'(<[^:>]*:?metadata\b[^>]*>)', opf_content, re.IGNORECASE)
                if metadata_match:
                    insert_tag = f"\n    <dc:creator>{new_author}</dc:creator>"
                    pos = metadata_match.end()
                    updated_opf = opf_content[:pos] + insert_tag + opf_content[pos:]
                else:
                    return False

            updated_opf_bytes = updated_opf.encode('utf-8')

            with zipfile.ZipFile(str(tmp_path), 'w', zipfile.ZIP_DEFLATED) as zout:
                if 'mimetype' in zin.namelist():
                    zout.writestr('mimetype', zin.read('mimetype'), compress_type=zipfile.ZIP_STORED)

                for item in zin.infolist():
                    if item.filename == 'mimetype':
                        continue
                    if item.filename == opf_rel:
                        zout.writestr(item, updated_opf_bytes)
                    else:
                        zout.writestr(item, zin.read(item.filename))

        safe_replace(tmp_path, path)
        # Actualizar en caché si está disponible
        metadata_cache.set(path, None, new_author)
        return True
    except Exception as e:
        logger.log(f"[METADATA ERROR] {path.name}: {e}")
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except Exception:
                pass
        return False

COMMON_TEXTS = {
    'es': {
        'continue_prompt': "¿Desea continuar?",
        'operation_cancelled': "Operación cancelada.",
        'process_finished': "Proceso finalizado.",
        'press_enter': "Presione ENTER para continuar...",
        'invalid_option': "Opción no válida."
    },
    'en': {
        'continue_prompt': "Do you wish to continue?",
        'operation_cancelled': "Operation cancelled.",
        'process_finished': "Process finished.",
        'press_enter': "Press ENTER to continue...",
        'invalid_option': "Invalid option."
    }
}
