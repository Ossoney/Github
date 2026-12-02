import sys
import os
import re
import hashlib
import posixpath
import shutil
import threading
import time
import urllib.parse
import warnings
import zipfile
import logging
from logging.handlers import RotatingFileHandler
import locale
import builtins
import concurrent.futures
from pathlib import Path
import tempfile
import json
import argparse

# =========================================================
# RUTAS BASE
# =========================================================
SCRIPT_DIR = Path(__file__).resolve().parent
LOG_PATH = SCRIPT_DIR / 'EPUBtoXteink.log'
CONFIG_PATH = SCRIPT_DIR / 'config.json'

# =========================================================
# CONFIGURACIÓN PERSISTENTE (config.json)
# =========================================================
def load_config():
    """Carga la configuración guardada del usuario si existe."""
    if CONFIG_PATH.is_file():
        try:
            with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_config(config_dict):
    """Guarda la configuración del usuario en config.json."""
    try:
        current = load_config()
        current.update(config_dict)
        with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
            json.dump(current, f, indent=4, ensure_ascii=False)
    except Exception as e:
        logging.warning("No se pudo guardar config.json: %s", e)


# =========================================================
# LOGGER CON ROTACIÓN: guardado en la carpeta del programa
# =========================================================
_log_handler = RotatingFileHandler(
    str(LOG_PATH),
    maxBytes=2 * 1024 * 1024,  # 2 MB por archivo
    backupCount=3,
    encoding='utf-8'
)
_log_handler.setFormatter(logging.Formatter('%(asctime)s | %(message)s'))

_root_logger = logging.getLogger()
_root_logger.setLevel(logging.INFO)
_root_logger.handlers.clear()
_root_logger.addHandler(_log_handler)

# Redirige TODOS los warnings de Python al log (no a la consola)
logging.captureWarnings(True)

_print_lock = threading.Lock()
original_print = builtins.print


def log_print(*args, **kwargs):
    text = " ".join(str(arg) for arg in args)
    if text and not text.startswith('='):
        clean_text = text.replace('\r', '').replace('\n', '').strip()
        if clean_text:
            if '[ERROR]' in clean_text or 'Error:' in clean_text:
                logging.error(clean_text)
            else:
                logging.info(clean_text)
    with _print_lock:
        original_print(*args, **kwargs)


builtins.print = log_print

# =========================================================
# DEPENDENCIAS EXTERNAS
# =========================================================
try:
    from bs4 import BeautifulSoup
    try:
        from bs4 import XMLParsedAsHTMLWarning
        warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
    except ImportError:
        pass
except ImportError:
    print("Error: Install BeautifulSoup4 → pip install beautifulsoup4")
    sys.exit(1)

try:
    from PIL import Image, ImageEnhance, ImageOps, ImageStat
    # Protección contra Decompression Bombs (200 millones de píxeles)
    Image.MAX_IMAGE_PIXELS = 200_000_000
except ImportError:
    print("Error: Install Pillow → pip install Pillow")
    sys.exit(1)

# Detección del parser más veloz (lxml). El aviso se imprime después
# de cargar el idioma, dentro de start().
try:
    import lxml  # noqa: F401
    import lxml.etree as _lxml_etree
    HTML_PARSER = 'lxml'
    _LXML_AVAILABLE = True
except ImportError:
    _lxml_etree = None
    HTML_PARSER = 'html.parser'
    _LXML_AVAILABLE = False

# =========================================================
# PERFILES DE DISPOSITIVO Y CONSTANTES
# =========================================================
# Ambos dispositivos usan el mismo procesador ESP32 y tienen 128 MB de RAM,
# por lo que el umbral de splitting de capítulos es idéntico (300 KB).
# La diferencia relevante para la optimización de imágenes es la resolución
# de pantalla nativa de cada modelo.
#
# Xteink X3: pantalla 3.7" — resolución ~480 × 640 px (≈250 PPI)
# Xteink X4 / X4 Pro: pantalla 4.3" — resolución ~480 × 800 px (≈220 PPI)

DEVICE_PROFILES = {
    'X3': {
        'max_width':  480,
        'max_height': 640,
    },
    'X4': {
        'max_width':  480,
        'max_height': 800,
    },
    'X4p': {
        'max_width':  480,
        'max_height': 800,
    },
}

DEFAULT_WALLPAPER_OPTS = {
    'brightness': 1.0,
    'contrast':   1.0,
    'rotate':     0,
    'invert':     False,
    'fit_mode':   'fit',    # 'fit' (mantener proporción) | 'fill' (recorte centrado)
    'dither':     'floyd',  # 'floyd' (Floyd-Steinberg) | 'none' (4 grises puros)
}

IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp'}
FONT_EXTS = {'.ttf', '.otf', '.woff', '.woff2'}
HTML_EXTS = {'.html', '.xhtml', '.htm'}

# Algoritmos estándar de ofuscación de fuentes en EPUB (NO son DRM)
FONT_OBFUSCATION_ALGORITHMS = {
    'http://www.idpf.org/2008/embedding',
    'http://ns.adobe.com/pdf/enc#RC',
}

# Paleta de 4 grises nativos del panel E-Ink (#000000, #555555, #AAAAAA, #FFFFFF).
# Para el modo 'P' de Pillow, la paleta debe contener exactamente 256 colores * 3 canales = 768 valores.
EINK_4GRAY_PALETTE = [0, 0, 0,  85, 85, 85,  170, 170, 170,  255, 255, 255] + [0] * (768 - 12)


def create_4gray_palette_image():
    """Crea una imagen modo 'P' con la paleta exacta de 4 grises para Pillow."""
    pal_img = Image.new('P', (1, 1))
    pal_img.putpalette(EINK_4GRAY_PALETTE)
    return pal_img


def clean_mojibake_and_typography(text: str) -> str:
    """
    Detecta y repara mojibake habitual (UTF-8 interpretado como Windows-1252 / ISO-8859-1)
    y elimina marcas BOM residuales que rompen la visualización en paneles E-Ink.
    Ejemplo: 'camiÃ³n' -> 'camión', 'Â¿QuÃ©?' -> '¿Qué?'
    """
    if not text:
        return text

    if 'Ã' in text or 'Â' in text or 'â€' in text:
        replacements = [
            # Vocales acentuadas y diéresis minúsculas
            ('Ã¡', 'á'), ('Ã©', 'é'), ('Ã\xad', 'í'), ('Ã­', 'í'), ('Ã³', 'ó'), ('Ãº', 'ú'),
            ('Ã\xa0', 'à'), ('Ã¨', 'è'), ('Ã¬', 'ì'), ('Ã²', 'ò'), ('Ã¹', 'ù'),
            ('Ã¤', 'ä'), ('Ã«', 'ë'), ('Ã¯', 'ï'), ('Ã¶', 'ö'), ('Ã¼', 'ü'),
            ('Ã¢', 'â'), ('Ãª', 'ê'), ('Ã®', 'î'), ('Ã´', 'ô'), ('Ã»', 'û'),
            # Vocales mayúsculas
            ('Ã\x81', 'Á'), ('Ã\x89', 'É'), ('Ã\x8d', 'Í'), ('Ã\x93', 'Ó'), ('Ã\x9a', 'Ú'),
            ('Ã\x80', 'À'), ('Ã\x88', 'È'), ('Ã\x8c', 'Ì'), ('Ã\x92', 'Ò'), ('Ã\x99', 'Ù'),
            ('Ã\x84', 'Ä'), ('Ã\x8b', 'Ë'), ('Ã\x8f', 'Ï'), ('Ã\x96', 'Ö'), ('Ã\x9c', 'Ü'),
            # Letra eñe y cedilla
            ('Ã±', 'ñ'), ('Ã\x91', 'Ñ'), ('Ã§', 'ç'), ('Ã\x87', 'Ç'),
            # Signos de puntuación y apertura en español
            ('Â¿', '¿'), ('Â¡', '¡'), ('Â«', '«'), ('Â»', '»'),
            # Comillas y guiones tipográficos corruptos
            ('â€“', '–'), ('â€”', '—'), ('â€˜', '‘'), ('â€™', '’'),
            ('â€œ', '“'), ('â€\x9d', '”'), ('â€¦', '…'),
            ('Â ', ' '), ('Â·', '·'), ('Â°', '°'),
        ]
        for bad, good in replacements:
            text = text.replace(bad, good)

    # Eliminar marcas de orden de bytes (BOM) residuales
    text = text.replace('\ufeff', '')
    return text


def _file_sha256(path: Path) -> str:
    """Calcula el hash SHA-256 de un fichero leyendo por bloques."""
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


def _resolve_rel_posix(base_dir: Path, raw_ref: str, temp_root: Path):
    """
    Resuelve léxicamente una referencia relativa (href/src) decodificando %XX y eliminando
    #fragment / ?query, devolviendo su ruta POSIX relativa a temp_root sin consultar el
    sistema de archivos (evita alteraciones de mayúsculas/minúsculas tras renombrados en Windows).
    """
    if not raw_ref:
        return None
    ref_clean = raw_ref.split('#')[0].split('?')[0].strip()
    if not ref_clean or ref_clean.startswith(('http://', 'https://', 'mailto:', 'data:', 'javascript:')):
        return None
    ref_decoded = urllib.parse.unquote(ref_clean).replace('\\', '/')
    try:
        base_rel = base_dir.resolve().relative_to(temp_root.resolve()).as_posix()
    except ValueError:
        return None
    joined = (posixpath.normpath(posixpath.join(base_rel, ref_decoded))
              if base_rel not in ('', '.') else posixpath.normpath(ref_decoded))
    if joined.startswith('..') or joined in ('', '.'):
        return None
    return joined


def _replace_ref_ext(raw_ref: str, new_ext: str) -> str:
    """Reemplaza la extensión en un href/src preservando directorio, %XX y #fragment/?query."""
    m = re.match(r'^([^?#]+)(.*)$', raw_ref)
    if not m:
        return raw_ref
    path_part, tail = m.group(1), m.group(2)
    base, _old_ext = posixpath.splitext(path_part)
    return f"{base}{new_ext}{tail}"


def _replace_ref_filename(raw_ref: str, new_filename: str) -> str:
    """Reemplaza el nombre de archivo en un href/src (descartando #fragment/?query)."""
    path_part = raw_ref.split('#')[0].split('?')[0]
    dir_part = posixpath.dirname(path_part)
    encoded_name = urllib.parse.quote(new_filename) if '%' in path_part else new_filename
    return f"{dir_part}/{encoded_name}" if dir_part else encoded_name


def _is_valid_xml(content: str) -> bool:
    """Comprueba si un texto XHTML es XML bien formado usando lxml (sin resolver entidades)."""
    if not _LXML_AVAILABLE or _lxml_etree is None:
        return False
    try:
        parser = _lxml_etree.XMLParser(resolve_entities=False, no_network=True)
        _lxml_etree.fromstring(content.encode('utf-8'), parser=parser)
        return True
    except Exception:
        return False


def _save_image_exact_case(img: Image.Image, orig_path: Path, out_path: Path, fmt: str, **save_kwargs):
    """
    Guarda una imagen asegurando que el nombre en disco coincida EXACTAMENTE en
    mayúsculas/minúsculas con out_path (evita desajustes Cover.JPG vs Cover.jpg en Windows).
    """
    orig_str = str(orig_path)
    out_str = str(out_path)
    same_case_insensitive = (orig_path.parent.resolve() == out_path.parent.resolve()
                             and orig_path.name.lower() == out_path.name.lower())

    if same_case_insensitive and orig_path.name != out_path.name:
        # En Windows, guardar directamente sobre 'Cover.jpg' mantendría 'Cover.JPG'.
        # Usamos archivo temporal intermedio + borrado + replace para fijar minúsculas.
        tmp_path = out_path.with_name(f"._xteink_tmp_{out_path.name}")
        img.save(str(tmp_path), fmt, **save_kwargs)
        try:
            os.remove(orig_str)
        except OSError:
            pass
        os.replace(str(tmp_path), out_str)
    else:
        img.save(out_str, fmt, **save_kwargs)
        if not same_case_insensitive and orig_path.exists():
            try:
                os.remove(orig_str)
            except OSError:
                pass


# =========================================================
# LOCALIZACIÓN
# =========================================================

def get_ui_language():
    """Devuelve 'es' si el sistema está en español, 'en' en el resto de casos."""
    try:
        lang = locale.getlocale()[0]
        if not lang:
            lang = os.environ.get('LANG', '')
        if lang:
            lang = lang.lower()
            if lang.startswith('es') or 'spanish' in lang:
                return 'es'
    except Exception:
        pass
    return 'en'


TEXTS = {
    'es': {
        # Detección de motor HTML
        'LXML_ON':  "[INFO] Motor lxml detectado. ¡Modo de Alto Rendimiento Activado!",
        'LXML_OFF': "[INFO] Usando html.parser (Para más velocidad, instala 'lxml')",

        # Pantalla de inicio
        'PROMO_START': (
            "EPUBtoXteink es un programa freeware que adapta tus archivos EPUB\n"
            "para lectores de tinta electrónica con hardware limitado (como el Xteink X3/X4).\n"
            "En resumen: convierte imágenes a escala de grises con dithering Floyd-Steinberg,\n"
            "elimina fuentes, CSS pesado y páginas en blanco, repara mojibake, y divide\n"
            "capítulos gigantes para evitar cuelgues de RAM.\n"
            "Los archivos originales se conservan intactos en la carpeta ORIGINAL/."
        ),
        'PROMO_END': (
            "---------------------------------------------------------------\n"
            "Si el programa te ha sido útil invítame a un café en paypal.me/ossoney.\n"
            "Envíame 1$ - 2$ - 3$ o lo que te apetezca.\n"
            "---------------------------------------------------------------"
        ),
        'CONTINUE_PROMPT': "\n¿Deseas continuar (S/N)?: ",
        'GOODBYE':         "\nOperación cancelada. ¡Gracias por usar EPUBtoXteink!",
        'INTERRUPT':       "\n\n(x) Salida forzada por el usuario.",

        # Banners
        'BANNER_CONFIG': "EPUB TO XTEINK - CONFIGURACIÓN",
        'BANNER_MENU':   "EPUB TO XTEINK - MENÚ PRINCIPAL",

        # Selección de dispositivo
        'DEVICE_INTRO':  (
            "Selecciona el modelo de tu lector Xteink.\n"
            "  [1] Xteink X3      (3.7\" — 480×640 px — ≈250 PPI)\n"
            "  [2] Xteink X4      (4.3\" — 480×800 px — ≈220 PPI)\n"
            "  [3] Xteink X4 Pro  (4.3\" — 480×800 px — ≈220 PPI)"
        ),
        'DEVICE_PROMPT':  "Modelo (1, 2 o 3, Enter para mantener '{}'): ",
        'DEVICE_INVALID': "Opción inválida. Selecciona 1 (X3), 2 (X4) o 3 (X4 Pro): ",
        'DEVICE_SET':     "[INFO] Perfil activo: Xteink {} — máx. {}×{} px",

        # Selección de carpeta
        'FOLDER_INTRO':  "Selecciona la carpeta o archivo de trabajo.",
        'FOLDER_PROMPT': "Ruta de carpeta o archivo .epub (Enter para '{}'): ",

        # Menú
        'ACTIVE_FOLDER':  "Carpeta activa: {}",
        'ACTIVE_DEVICE':  "Dispositivo:    Xteink {} ({}×{} px)",
        'SIM_LABEL':      " [ESTADO DE SIMULACIÓN]",
        'ACTIONS_HEADER': "\nACCIONES DISPONIBLES{}:",
        'MENU_1':         " [1] Iniciar Optimización Híper-acelerada de EPUBs (Multihilo + Splitting de RAM)",
        'MENU_2_ON':      " [2] Desactivar Modo Simulación (Dry-Run)",
        'MENU_2_OFF':     " [2] Activar Modo Simulación (Dry-Run)",
        'MENU_3':         " [3] Cambiar Carpeta de Trabajo",
        'MENU_4':         " [4] Cambiar Modelo de Dispositivo",
        'MENU_5':         " [5] Optimizar Imágenes para Fondos de Pantalla (X3/X4/X4p)",
        'MENU_6_ON':      " [6] Escaneo Recursivo: SÍ (incluye subcarpetas)",
        'MENU_6_OFF':     " [6] Escaneo Recursivo: NO (solo carpeta raíz)",
        'MENU_0':         " [0] Salir",
        'SELECT_OPTION':  "\nSelecciona una opción: ",
        'PRESS_ENTER':    "\nPresiona ENTER para volver al menú...",
        'UNKNOWN_CMD':    "Comando no reconocido. Presiona ENTER para continuar...",
        'EXIT_MSG':       "\n¡Desconectando sistemas! Hasta luego.",

        # Optimizador de fondos de pantalla
        'NO_IMAGES':          "\nNo se encontraron imágenes en esta carpeta.",
        'FOUND_IMAGES':       "\n[INFO] Se encontraron {} imágenes. Procesando...",
        'IMG_SKIPPED':        " -> [OMITIDA] Imagen demasiado pequeña: {}",
        'IMG_ERROR':          " -> [ERROR] Falló {}: {}",
        'IMG_SUCCESS':        "\n -> [ÉXITO] Imágenes optimizadas correctamente.",
        'WP_OPTS_CURRENT':    "Ajustes actuales de fondo: Brillo={:.2f} | Contraste={:.2f} | Giro={}° | Invertir={} | Ajuste={} | Tramado={}",
        'WP_OPTS_CHANGE':     "¿Modificar ajustes de fondo antes de procesar? (s/N): ",
        'WP_PROMPT_BRIGHT':   "  Brillo (0.5 - 2.0, Enter para {:.2f}): ",
        'WP_PROMPT_CONTRAST': "  Contraste (0.5 - 2.0, Enter para {:.2f}): ",
        'WP_PROMPT_ROTATE':   "  Giro en grados (0, 90, 180, 270 — Enter para {}): ",
        'WP_PROMPT_INVERT':   "  ¿Invertir colores (modo oscuro)? (s/n, Enter para {}): ",
        'WP_PROMPT_FIT':      "  Modo de ajuste: [1] Ajustar completo (fit) | [2] Rellenar recortando (fill) (Enter para {}): ",
        'WP_PROMPT_DITHER':   "  Tramado: [1] Difusión Floyd-Steinberg | [2] 4 grises puros sin tramado (Enter para {}): ",
        'YES':                "SÍ",
        'NO':                 "NO",

        # Procesamiento
        'INVALID_PATH':       "\nError: La ruta seleccionada no es válida.",
        'NO_EPUBS':           "\nNo se encontraron archivos EPUB originales en esta carpeta.",
        'FOUND_EPUBS':        "\n[INFO] Se encontraron {} libros. Arrancando motores...",
        'SUCCESS_ALL':        "\n -> [ÉXITO TOTAL] Optimización terminada.",
        'SIM_EPUB':           "[{}/{}] [SIMULACIÓN] Optimizaría usando Multihilo y Splitting: {}",
        'SIM_IMG':            "[{}/{}] [SIMULACIÓN] Optimizaría imagen: {}",
        'SIM_MOVE':           "   -> Trasladaría original a: ORIGINAL/{}",
        'PROCESSING':         "\n[{}/{}] Procesando: {}",
        'PROCESSING_ETA':     "\n[{}/{} | ETA {}] Procesando: {}",
        'SAVED_OK_STATS':     " -> [OK] Guardado: {} ({} → {}, {})",
        'MOVED_OK':           " -> [OK] Original trasladado a: ORIGINAL/{}",
        'MOVED_DUP_OK':       " -> [OK] Original idéntico ya existía en ORIGINAL/{} (duplicado limpiado)",
        'MOVE_ERROR':         " -> [AVISO] No se pudo trasladar el original: {}",
        'DRM_SKIP':           " -> [OMITIDO] DRM detectado (archivo protegido, no se modifica): {}",
        'NOT_ZIP_SKIP':       " -> [OMITIDO] No es un archivo EPUB/ZIP válido: {}",
        'BLANK_REMOVED':      "   [LIMPIEZA] {} páginas en blanco/vacías eliminadas",
        'PROC_ERROR':         " -> [ERROR] Falló el procesamiento de {}: {}",
        'SPLIT_MSG':          "   [SPLIT] Capítulo dividido: {} → {} partes",

        # CLI
        'CLI_DESC':           "Optimizador de EPUBs y fondos de pantalla para dispositivos Xteink (X3, X4, X4 Pro).",
        'CLI_HELP_PATH':      "Ruta a una carpeta de EPUBs/imágenes o a un archivo .epub individual.",
        'CLI_HELP_DEVICE':    "Modelo objetivo (X3, X4, X4p).",
        'CLI_HELP_DRYRUN':    "Ejecutar en modo simulación sin modificar archivos.",
        'CLI_HELP_REC':       "Incluir subcarpetas en el escaneo.",
        'CLI_HELP_NOREC':     "Solo carpeta raíz (sin subcarpetas).",
        'CLI_HELP_WP':        "Optimizar imágenes de la carpeta como fondos de pantalla.",
        'CLI_HELP_JOBS':      "Número de libros a procesar en paralelo (por defecto 1).",
        'CLI_HELP_BRIGHT':    "Brillo para fondos de pantalla (0.5 - 2.0, por defecto 1.0).",
        'CLI_HELP_CONTRAST':  "Contraste para fondos de pantalla (0.5 - 2.0, por defecto 1.0).",
        'CLI_HELP_ROTATE':    "Giro de fondos en grados (0, 90, 180, 270).",
        'CLI_HELP_INVERT':    "Invertir colores de fondos de pantalla.",
        'CLI_HELP_FILL':      "Recortar fondos de pantalla para llenar exactamente la resolución.",
        'CLI_HELP_NODITHER':  "Desactivar tramado Floyd-Steinberg en fondos (4 grises puros).",
        'CLI_NOT_FOUND':      "[ERROR] Ruta no encontrada: {}",
        'CLI_BANNER':         "[CLI] Modo directo: {} | Dispositivo: Xteink {} | Recursivo: {} | Dry-run: {}",

        # Estadísticas finales
        'SUMMARY_TITLE':           "RESUMEN DEL PROCESO",
        'SUMMARY_SIM_TAG':         " [SIMULACIÓN]",
        'SUMMARY_TREATED':         "Archivos tratados:",
        'SUMMARY_ANALYZED':        "Archivos analizados:",
        'SUMMARY_ERROR_SG':        "1 error",
        'SUMMARY_ERROR_PL':        "{} errores",
        'SUMMARY_SKIPPED_SG':      "1 omitido",
        'SUMMARY_SKIPPED_PL':      "{} omitidos",
        'SUMMARY_MOVED':           "Originales movidos:",
        'SUMMARY_ORIG_SIZE':       "Peso original total:",
        'SUMMARY_NEW_SIZE':        "Peso optimizado total:",
        'SUMMARY_RESULT':          "Resultado de tamaño:",
        'SUMMARY_LIGHTER':         "Se han aligerado un {:.1f}% ({} ahorrados)",
        'SUMMARY_HEAVIER':         "Han aumentado un {:.1f}% (+{})",
        'SUMMARY_SAME':            "Sin variación de tamaño (0 B)",
        'SUMMARY_DETAIL':          "Detalle por archivo:",
        'SUMMARY_DETAIL_LIGHT_SG': "1 más ligero",
        'SUMMARY_DETAIL_LIGHT_PL': "{} más ligeros",
        'SUMMARY_DETAIL_HEAVY_SG': "1 más pesado",
        'SUMMARY_DETAIL_HEAVY_PL': "{} más pesados",
        'SUMMARY_DETAIL_SAME':     "{} sin cambio",
        'SUMMARY_TIME':            "Tiempo total:",
        'SUMMARY_DRY_NOTE':        "Modo simulación activo: no se modificó ni trasladó ningún archivo.",
    },
    'en': {
        # HTML engine detection
        'LXML_ON':  "[INFO] lxml engine detected. High-Performance Mode Activated!",
        'LXML_OFF': "[INFO] Using html.parser (For more speed, install 'lxml')",

        # Startup screen
        'PROMO_START': (
            "EPUBtoXteink is freeware that adapts your EPUB files\n"
            "for e-ink readers with limited hardware (such as the Xteink X3/X4).\n"
            "In short: converts images to grayscale with Floyd-Steinberg dithering,\n"
            "removes heavy fonts, CSS and blank pages, fixes mojibake, and splits\n"
            "large chapters to prevent RAM crashes.\n"
            "Original files are kept safe in the ORIGINAL/ folder."
        ),
        'PROMO_END': (
            "---------------------------------------------------------------\n"
            "If the program was useful, invite me for a coffee at paypal.me/ossoney.\n"
            "Send $1 - $2 - $3 or whatever you feel like.\n"
            "---------------------------------------------------------------"
        ),
        'CONTINUE_PROMPT': "\nDo you want to continue (Y/N)?: ",
        'GOODBYE':         "\nOperation cancelled. Thank you for using EPUBtoXteink!",
        'INTERRUPT':       "\n\n(x) Forced exit by user.",

        # Banners
        'BANNER_CONFIG': "EPUB TO XTEINK - SETUP",
        'BANNER_MENU':   "EPUB TO XTEINK - MAIN MENU",

        # Device selection
        'DEVICE_INTRO':  (
            "Select your Xteink reader model.\n"
            "  [1] Xteink X3      (3.7\" — 480×640 px — ≈250 PPI)\n"
            "  [2] Xteink X4      (4.3\" — 480×800 px — ≈220 PPI)\n"
            "  [3] Xteink X4 Pro  (4.3\" — 480×800 px — ≈220 PPI)"
        ),
        'DEVICE_PROMPT':  "Model (1, 2 or 3, Enter to keep '{}'): ",
        'DEVICE_INVALID': "Invalid option. Select 1 (X3), 2 (X4) or 3 (X4 Pro): ",
        'DEVICE_SET':     "[INFO] Active profile: Xteink {} — max {}×{} px",

        # Folder selection
        'FOLDER_INTRO':  "Select working folder or EPUB file.",
        'FOLDER_PROMPT': "Folder path or .epub file (Enter for '{}'): ",

        # Menu
        'ACTIVE_FOLDER':  "Active folder: {}",
        'ACTIVE_DEVICE':  "Device:        Xteink {} ({}×{} px)",
        'SIM_LABEL':      " [SIMULATION MODE]",
        'ACTIONS_HEADER': "\nAVAILABLE ACTIONS{}:",
        'MENU_1':         " [1] Start Hyper-Accelerated EPUB Optimization (Multithreading + RAM Splitting)",
        'MENU_2_ON':      " [2] Disable Simulation Mode (Dry-Run)",
        'MENU_2_OFF':     " [2] Enable Simulation Mode (Dry-Run)",
        'MENU_3':         " [3] Change Working Folder",
        'MENU_4':         " [4] Change Device Model",
        'MENU_5':         " [5] Optimize Images for Wallpapers (X3/X4/X4p)",
        'MENU_6_ON':      " [6] Recursive Scan: YES (includes subfolders)",
        'MENU_6_OFF':     " [6] Recursive Scan: NO (root folder only)",
        'MENU_0':         " [0] Exit",
        'SELECT_OPTION':  "\nSelect an option: ",
        'PRESS_ENTER':    "\nPress ENTER to return to the menu...",
        'UNKNOWN_CMD':    "Unknown command. Press ENTER to continue...",
        'EXIT_MSG':       "\nShutting down! Goodbye.",

        # Wallpaper optimizer
        'NO_IMAGES':          "\nNo images found in this folder.",
        'FOUND_IMAGES':       "\n[INFO] Found {} images. Processing...",
        'IMG_SKIPPED':        " -> [SKIPPED] Image too small (decorative): {}",
        'IMG_ERROR':          " -> [ERROR] Failed {}: {}",
        'IMG_SUCCESS':        "\n -> [DONE] Images optimized successfully.",
        'WP_OPTS_CURRENT':    "Current wallpaper settings: Brightness={:.2f} | Contrast={:.2f} | Rotate={}° | Invert={} | Fit={} | Dither={}",
        'WP_OPTS_CHANGE':     "Modify wallpaper settings before processing? (y/N): ",
        'WP_PROMPT_BRIGHT':   "  Brightness (0.5 - 2.0, Enter for {:.2f}): ",
        'WP_PROMPT_CONTRAST': "  Contrast (0.5 - 2.0, Enter for {:.2f}): ",
        'WP_PROMPT_ROTATE':   "  Rotation degrees (0, 90, 180, 270 — Enter for {}): ",
        'WP_PROMPT_INVERT':   "  Invert colors (dark mode)? (y/n, Enter for {}): ",
        'WP_PROMPT_FIT':      "  Fit mode: [1] Fit inside screen (fit) | [2] Crop to fill (fill) (Enter for {}): ",
        'WP_PROMPT_DITHER':   "  Dithering: [1] Floyd-Steinberg diffusion | [2] Pure 4-gray no dither (Enter for {}): ",
        'YES':                "YES",
        'NO':                 "NO",

        # Processing
        'INVALID_PATH':       "\nError: The selected path is not valid.",
        'NO_EPUBS':           "\nNo original EPUB files found in this folder.",
        'FOUND_EPUBS':        "\n[INFO] Found {} books. Starting engines...",
        'SUCCESS_ALL':        "\n -> [COMPLETE] Optimization finished.",
        'SIM_EPUB':           "[{}/{}] [SIMULATION] Would optimize using Multithreading and Splitting: {}",
        'SIM_IMG':            "[{}/{}] [SIMULATION] Would optimize image: {}",
        'SIM_MOVE':           "   -> Would move original to: ORIGINAL/{}",
        'PROCESSING':         "\n[{}/{}] Processing: {}",
        'PROCESSING_ETA':     "\n[{}/{} | ETA {}] Processing: {}",
        'SAVED_OK_STATS':     " -> [OK] Saved: {} ({} → {}, {})",
        'MOVED_OK':           " -> [OK] Original moved to: ORIGINAL/{}",
        'MOVED_DUP_OK':       " -> [OK] Identical original already in ORIGINAL/{} (duplicate cleaned)",
        'MOVE_ERROR':         " -> [WARNING] Could not move original: {}",
        'DRM_SKIP':           " -> [SKIPPED] DRM detected (protected file, left untouched): {}",
        'NOT_ZIP_SKIP':       " -> [SKIPPED] Not a valid EPUB/ZIP archive: {}",
        'BLANK_REMOVED':      "   [CLEANUP] {} blank/empty pages removed",
        'PROC_ERROR':         " -> [ERROR] Failed to process {}: {}",
        'SPLIT_MSG':          "   [SPLIT] Chapter split: {} → {} parts",

        # CLI
        'CLI_DESC':           "EPUB and wallpaper optimizer for Xteink e-readers (X3, X4, X4 Pro).",
        'CLI_HELP_PATH':      "Path to an EPUB/images folder or a single .epub file.",
        'CLI_HELP_DEVICE':    "Target device model (X3, X4, X4p).",
        'CLI_HELP_DRYRUN':    "Run in simulation mode without modifying files.",
        'CLI_HELP_REC':       "Include subfolders in scan.",
        'CLI_HELP_NOREC':     "Scan root folder only (no subfolders).",
        'CLI_HELP_WP':        "Optimize folder images as wallpapers.",
        'CLI_HELP_JOBS':      "Number of books to process in parallel (default 1).",
        'CLI_HELP_BRIGHT':    "Wallpaper brightness (0.5 - 2.0, default 1.0).",
        'CLI_HELP_CONTRAST':  "Wallpaper contrast (0.5 - 2.0, default 1.0).",
        'CLI_HELP_ROTATE':    "Wallpaper rotation in degrees (0, 90, 180, 270).",
        'CLI_HELP_INVERT':    "Invert wallpaper colors.",
        'CLI_HELP_FILL':      "Center-crop wallpapers to fill exact screen resolution.",
        'CLI_HELP_NODITHER':  "Disable Floyd-Steinberg dithering on wallpapers (pure 4-gray).",
        'CLI_NOT_FOUND':      "[ERROR] Path not found: {}",
        'CLI_BANNER':         "[CLI] Direct mode: {} | Device: Xteink {} | Recursive: {} | Dry-run: {}",

        # Final statistics
        'SUMMARY_TITLE':           "PROCESS SUMMARY",
        'SUMMARY_SIM_TAG':         " [SIMULATION]",
        'SUMMARY_TREATED':         "Files processed:",
        'SUMMARY_ANALYZED':        "Files analyzed:",
        'SUMMARY_ERROR_SG':        "1 error",
        'SUMMARY_ERROR_PL':        "{} errors",
        'SUMMARY_SKIPPED_SG':      "1 skipped",
        'SUMMARY_SKIPPED_PL':      "{} skipped",
        'SUMMARY_MOVED':           "Originals moved:",
        'SUMMARY_ORIG_SIZE':       "Total original size:",
        'SUMMARY_NEW_SIZE':        "Total optimized size:",
        'SUMMARY_RESULT':          "Size result:",
        'SUMMARY_LIGHTER':         "Files got lighter by {:.1f}% ({} saved)",
        'SUMMARY_HEAVIER':         "Files got heavier by {:.1f}% (+{})",
        'SUMMARY_SAME':            "No size change (0 B)",
        'SUMMARY_DETAIL':          "Per-file breakdown:",
        'SUMMARY_DETAIL_LIGHT_SG': "1 lighter",
        'SUMMARY_DETAIL_LIGHT_PL': "{} lighter",
        'SUMMARY_DETAIL_HEAVY_SG': "1 heavier",
        'SUMMARY_DETAIL_HEAVY_PL': "{} heavier",
        'SUMMARY_DETAIL_SAME':     "{} unchanged",
        'SUMMARY_TIME':            "Total time:",
        'SUMMARY_DRY_NOTE':        "Simulation mode active: no files were modified or moved.",
    },
}

# =========================================================
# HERRAMIENTAS DE ESTÉTICA Y FORMATO
# =========================================================

def clear_screen():
    os.system('cls' if os.name == 'nt' else 'clear')


def print_banner(text):
    print("=" * 64)
    print(f" {text}")
    print("=" * 64)


def input_path(prompt):
    ruta = input(prompt).strip()
    return ruta.strip('"\'')


def format_size(num_bytes: int) -> str:
    """Formatea un tamaño en bytes de forma legible (B, KB, MB, GB)."""
    abs_bytes = abs(num_bytes)
    sign = "-" if num_bytes < 0 else ""
    if abs_bytes < 1024:
        return f"{sign}{abs_bytes} B"
    elif abs_bytes < 1024 * 1024:
        return f"{sign}{abs_bytes / 1024:.1f} KB"
    elif abs_bytes < 1024 * 1024 * 1024:
        return f"{sign}{abs_bytes / (1024 * 1024):.2f} MB"
    else:
        return f"{sign}{abs_bytes / (1024 * 1024 * 1024):.2f} GB"


def format_duration(seconds: float) -> str:
    """Formatea una duración en segundos de forma legible."""
    if seconds < 60:
        return f"{seconds:.1f}s"
    mins, secs = divmod(int(seconds), 60)
    if mins < 60:
        return f"{mins}m {secs:02d}s"
    hours, mins = divmod(mins, 60)
    return f"{hours}h {mins:02d}m {secs:02d}s"


# =========================================================
# LÓGICA PRINCIPAL - OPTIMIZADOR
# =========================================================

class XteinkOptimizerApp:
    EXCLUDED_DIRS = {'ORIGINAL', 'DOUBT', 'QUARANTINE', 'POSIBLES_DUPLICADOS', '_BORRADOS_IDIOMA', '.git'}
    EXCLUDED_DIRS_UPPER = {d.upper() for d in EXCLUDED_DIRS}

    def __init__(self, T: dict):
        self.T = T
        saved_config = load_config()

        # Ruta por defecto desde config o directorio actual
        saved_folder = saved_config.get('folder_path')
        if saved_folder and (Path(saved_folder).is_dir() or Path(saved_folder).is_file()):
            self.folder_path = saved_folder
        else:
            self.folder_path = os.getcwd()

        self.dry_run = False
        self.recursive = bool(saved_config.get('recursive_scan', True))
        self.jobs = 1

        # Perfil de dispositivo desde config o por defecto 'X4p'
        saved_device = saved_config.get('device_name', 'X4p')
        if saved_device in DEVICE_PROFILES:
            self.device_name = saved_device
        else:
            self.device_name = 'X4p'

        self.max_width  = DEVICE_PROFILES[self.device_name]['max_width']
        self.max_height = DEVICE_PROFILES[self.device_name]['max_height']

        # Opciones de fondos de pantalla (con valores por defecto persistentes)
        saved_wp = saved_config.get('wallpaper_opts', {})
        self.wallpaper_opts = dict(DEFAULT_WALLPAPER_OPTS)
        if isinstance(saved_wp, dict):
            for k in DEFAULT_WALLPAPER_OPTS:
                if k in saved_wp:
                    self.wallpaper_opts[k] = saved_wp[k]

        # Tamaño crítico a partir del cual el lector crashea (~300 KB).
        # Idéntico en X3, X4 y X4p ya que montan 128 MB de RAM con ESP32.
        self.max_html_size = 300 * 1024
        self._stats_lock = threading.Lock()

    # ----------------------------------------------------------
    # UI: selección de dispositivo
    # ----------------------------------------------------------
    def select_device(self):
        """Muestra el selector de modelo (X3 / X4 / X4 Pro) y actualiza el perfil activo."""
        T = self.T
        print()
        print(T['DEVICE_INTRO'])
        while True:
            choice = input(T['DEVICE_PROMPT'].format(self.device_name)).strip()
            if not choice:
                break
            elif choice == '1':
                self.device_name = 'X3'
                break
            elif choice == '2':
                self.device_name = 'X4'
                break
            elif choice == '3':
                self.device_name = 'X4p'
                break
            else:
                print(T['DEVICE_INVALID'], end='')

        profile = DEVICE_PROFILES[self.device_name]
        self.max_width  = profile['max_width']
        self.max_height = profile['max_height']
        save_config({'device_name': self.device_name})
        print(T['DEVICE_SET'].format(self.device_name, self.max_width, self.max_height))

    # ----------------------------------------------------------
    # SEGURIDAD ZIP Y DETECCIÓN DE DRM
    # ----------------------------------------------------------
    @staticmethod
    def _safe_extract_zip(zf: zipfile.ZipFile, dest_dir: str):
        """Extrae un ZIP validando contra ataques Zip Slip (path traversal)."""
        dest_root = Path(dest_dir).resolve()
        for member in zf.infolist():
            member_path = (dest_root / member.filename).resolve()
            try:
                member_path.relative_to(dest_root)
            except ValueError:
                raise ValueError(f"Unsafe path in EPUB archive: {member.filename}")
        zf.extractall(dest_dir)

    @staticmethod
    def _has_drm(zf: zipfile.ZipFile) -> bool:
        """
        Comprueba si el EPUB contiene cifrado DRM en META-INF/encryption.xml.
        Ignora la ofuscación estándar de fuentes (IDPF / Adobe) porque no es DRM.
        """
        enc_entry = None
        for name in zf.namelist():
            if name.replace('\\', '/').lower() == 'meta-inf/encryption.xml':
                enc_entry = name
                break
        if not enc_entry:
            return False

        try:
            raw = zf.read(enc_entry)
            soup = BeautifulSoup(raw, 'xml')
            enc_nodes = soup.find_all('EncryptedData')
            if not enc_nodes:
                return False
            for node in enc_nodes:
                method = node.find('EncryptionMethod')
                alg = method.get('Algorithm', '').strip() if method else ''
                if alg not in FONT_OBFUSCATION_ALGORITHMS:
                    return True
            return False
        except Exception as e:
            logging.warning("[DRM CHECK] %s", e)
            return False

    @staticmethod
    def _find_opf_path(temp_dir: str):
        """Localiza el archivo .opf leyendo META-INF/container.xml (con fallback por escaneo)."""
        temp_root = Path(temp_dir)
        container_path = temp_root / 'META-INF' / 'container.xml'
        if container_path.is_file():
            try:
                with open(container_path, 'r', encoding='utf-8', errors='ignore') as f:
                    soup = BeautifulSoup(f.read(), 'xml')
                rootfile = soup.find('rootfile')
                if rootfile and rootfile.get('full-path'):
                    candidate = (temp_root / urllib.parse.unquote(rootfile['full-path'])).resolve()
                    if candidate.is_file():
                        return str(candidate)
            except Exception:
                pass

        for root_dir, _, files in os.walk(temp_dir):
            for file in files:
                if file.lower().endswith('.opf'):
                    return os.path.join(root_dir, file)
        return None

    @staticmethod
    def _extract_cover_rels(opf_path: str, temp_root: Path) -> set:
        """Devuelve el conjunto de rutas POSIX relativas a temp_root correspondientes a portadas."""
        cover_rels = set()
        if not opf_path or not os.path.isfile(opf_path):
            return cover_rels
        opf_dir = Path(opf_path).parent
        try:
            with open(opf_path, 'r', encoding='utf-8', errors='ignore') as f:
                soup = BeautifulSoup(f.read(), 'xml')
            meta_cover = soup.find('meta', attrs={'name': 'cover'})
            if meta_cover and meta_cover.get('content'):
                cover_item = soup.find('item', id=meta_cover.get('content'))
                if cover_item and cover_item.get('href'):
                    rel = _resolve_rel_posix(opf_dir, cover_item.get('href'), temp_root)
                    if rel:
                        cover_rels.add(rel)
            for item in soup.find_all('item'):
                props = (item.get('properties') or '').split()
                if 'cover-image' in props and item.get('href'):
                    rel = _resolve_rel_posix(opf_dir, item.get('href'), temp_root)
                    if rel:
                        cover_rels.add(rel)
        except Exception as e:
            logging.warning("[OPF COVER READ] %s: %s", opf_path, e)
        return cover_rels

    # ----------------------------------------------------------
    # IMAGEN: Grises + EXIF + Alpha flatten + Resize + Floyd-Steinberg
    # ----------------------------------------------------------
    def _optimize_image(self, file_path: str, temp_root: Path, is_cover: bool = False):
        """
        Pipeline completo de imagen para e-readers (100% thread-safe):
          1. Aplica orientación EXIF y elimina miniaturas decorativas (<= 15 px).
          2. Reduce resolución al máximo del dispositivo seleccionado.
          3. Aplana canal Alpha sobre fondo blanco (evita fondo negro).
          4. Descarta imágenes interiores completamente blancas o negras sólidas.
          5. Si es portada: guarda como JPEG escala de grises limpia (calidad 95).
             Si es interior: dithering Floyd-Steinberg a 4 grises nativos en BMP 24-bits.
          6. Garantiza mayúsculas/minúsculas exactas en disco (incluso en Windows).

        Devuelve dict con: status ('optimized' | 'deleted' | 'skipped'),
        orig_rel, new_rel, dims (para portadas).
        """
        orig_path = Path(file_path)
        orig_rel = orig_path.resolve().relative_to(temp_root.resolve()).as_posix()

        try:
            with Image.open(orig_path) as raw_img:
                img = ImageOps.exif_transpose(raw_img)

                # 1. Imágenes decorativas minúsculas: eliminar directamente
                if img.width <= 15 or img.height <= 15:
                    img.close()
                    os.remove(orig_path)
                    return {'status': 'deleted', 'orig_rel': orig_rel, 'new_rel': None, 'dims': None}

                # 2. Reducción de resolución conservando relación de aspecto
                img.thumbnail((self.max_width, self.max_height), Image.Resampling.LANCZOS)

                # 3. Aplanar canal Alpha sobre fondo blanco
                if img.mode in ('RGBA', 'LA', 'PA') or (img.mode == 'P' and 'transparency' in img.info):
                    background = Image.new('RGB', img.size, (255, 255, 255))
                    if img.mode in ('P', 'PA'):
                        img = img.convert('RGBA')
                    background.paste(img, mask=img.split()[-1])
                    img = background

                # 4. Descartar imágenes interiores totalmente blancas o negras sólidas
                if not is_cover:
                    gray_check = img.convert('L')
                    stat = ImageStat.Stat(gray_check)
                    if stat.var and stat.var[0] < 0.5 and (stat.mean[0] >= 250 or stat.mean[0] <= 5):
                        img.close()
                        os.remove(orig_path)
                        return {'status': 'deleted', 'orig_rel': orig_rel, 'new_rel': None, 'dims': None}

                # 5. Guardar según tipo
                dims = img.size
                if is_cover:
                    out_img = img.convert('L')
                    out_path = orig_path.with_suffix('.jpg')
                    _save_image_exact_case(out_img, orig_path, out_path, 'JPEG', quality=95, optimize=True)
                else:
                    # NOTA: quantize(palette=...) requiere modo RGB en Pillow; convertimos L -> RGB antes.
                    pal_img = create_4gray_palette_image()
                    out_img = img.convert('L').convert('RGB').quantize(
                        palette=pal_img, dither=Image.Dither.FLOYDSTEINBERG
                    ).convert('RGB')
                    out_path = orig_path.with_suffix('.bmp')
                    _save_image_exact_case(out_img, orig_path, out_path, 'BMP')

            new_rel = out_path.resolve().relative_to(temp_root.resolve()).as_posix()
            # Asegurar minúsculas en la extensión reportada
            new_rel = str(Path(orig_rel).with_suffix(out_path.suffix)).replace('\\', '/')
            return {
                'status':   'optimized',
                'orig_rel': orig_rel,
                'new_rel':  new_rel,
                'dims':     dims if is_cover else None,
            }
        except Exception as e:
            logging.warning("[IMG SKIP] %s: %s", file_path, e)
            return {'status': 'skipped', 'orig_rel': orig_rel, 'new_rel': None, 'dims': None}

    # ----------------------------------------------------------
    # HTML: detección de páginas vacías, limpieza y splitting exacto
    # ----------------------------------------------------------
    @staticmethod
    def _parse_html_preserving_xml(content: str):
        """
        Parsea contenido XHTML con parser XML si está bien formado (preserva <br/>,
        atributos SVG viewBox/xlink:href y declaración XML); si no, cae al parser HTML.
        Devuelve (soup, is_xml_mode).
        """
        if _is_valid_xml(content):
            return BeautifulSoup(content, 'xml'), True
        return BeautifulSoup(content, HTML_PARSER), False

    def _is_empty_or_blank_html(self, soup, file_path: Path, temp_root: Path,
                                cover_rels: set, deleted_images: set) -> bool:
        """
        Determina si un documento XHTML es una página vacía o sin contenido real
        (solo espacios/&nbsp; o únicamente imágenes que fueron eliminadas).
        Preserva portadas, archivos de navegación (nav/toc) y páginas con texto/tablas/imágenes válidas.
        """
        fname_lower = file_path.name.lower()
        if fname_lower in ('nav.xhtml', 'nav.html', 'toc.xhtml', 'toc.html') or 'cover' in fname_lower:
            return False

        if not soup.body:
            return True

        if soup.find('nav'):
            return False

        # Comprobar texto legible
        body_text = soup.body.get_text(strip=True)
        clean_text = body_text.replace('\xa0', '').replace('\u200b', '').replace('\u3000', '').strip()
        if clean_text:
            return False

        # Si hay tablas con celdas, preservar
        if soup.body.find('table'):
            return False

        # Comprobar si queda alguna imagen real que siga existiendo
        html_dir = file_path.parent
        img_tags = soup.body.find_all(['img', 'image'])
        if img_tags:
            for tag in img_tags:
                raw_ref = tag.get('src') or tag.get('xlink:href') or tag.get('href') or ''
                rel = _resolve_rel_posix(html_dir, raw_ref, temp_root)
                if rel and (rel in cover_rels):
                    return False
                if rel and rel not in deleted_images:
                    candidate = temp_root / rel
                    if candidate.exists() or candidate.with_suffix('.bmp').exists() or candidate.with_suffix('.jpg').exists():
                        return False
            return True

        # Si hay un SVG vectorial sin <image> (p.ej. diagrama o gráfico), preservar
        if soup.body.find('svg'):
            return False

        return True

    def _purge_html_soup(self, soup, html_dir: Path, temp_root: Path,
                         converted_images: dict, deleted_images: set,
                         cover_rels: set, cover_dimensions: dict):
        """
        Elimina scripts, estilos, CSS externos (<link rel="stylesheet">), iframes y multimedia.
        Reescribe únicamente las imágenes efectivamente convertidas, y elimina las etiquetas
        de imágenes borradas (<= 15 px o sólidas) para no dejar referencias rotas.
        """
        # 1. Eliminar etiquetas pesadas / no soportadas
        for tag in soup(["script", "style", "iframe", "base", "canvas", "video", "audio"]):
            tag.decompose()

        # 2. Eliminar enlaces a hojas de estilo CSS externas
        for link_tag in list(soup.find_all('link')):
            rel_attr = link_tag.get('rel') or []
            if isinstance(rel_attr, str):
                rel_tokens = rel_attr.lower().split()
            else:
                rel_tokens = [r.lower() for r in rel_attr]
            href = (link_tag.get('href') or '').lower()
            if 'stylesheet' in rel_tokens or href.split('?')[0].endswith('.css'):
                link_tag.decompose()

        # 3. Limpiar atributos style y class
        for tag in soup.find_all(True):
            if tag.has_attr('style'):
                del tag['style']
            if tag.has_attr('class'):
                del tag['class']

        # 4. Reescribir <img> (solo las convertidas; eliminar las borradas)
        for tag in list(soup.find_all('img')):
            src = tag.get('src', '')
            if not src:
                continue
            rel = _resolve_rel_posix(html_dir, src, temp_root)
            if rel in deleted_images:
                tag.decompose()
                continue
            if rel in converted_images:
                new_ext = Path(converted_images[rel]).suffix
                tag['src'] = _replace_ref_ext(src, new_ext)

        # 5. Reescribir <image> dentro de SVG
        for tag in list(soup.find_all('image')):
            decomposed = False
            for attr in ('xlink:href', 'href', 'src'):
                val = tag.get(attr, '')
                if not val:
                    continue
                rel = _resolve_rel_posix(html_dir, val, temp_root)
                if rel in deleted_images:
                    tag.decompose()
                    decomposed = True
                    break
                if rel in converted_images:
                    new_ext = Path(converted_images[rel]).suffix
                    tag[attr] = _replace_ref_ext(val, new_ext)
                    if rel in cover_rels and rel in cover_dimensions:
                        cw, ch = cover_dimensions[rel]
                        tag['width'] = str(cw)
                        tag['height'] = str(ch)
                        svg_parent = tag.find_parent('svg')
                        if svg_parent:
                            if svg_parent.has_attr('viewbox'):
                                del svg_parent['viewbox']
                            svg_parent['viewBox'] = f"0 0 {cw} {ch}"
                            svg_parent['width'] = "100%"
                            svg_parent['height'] = "100%"
            if decomposed:
                continue

        return soup

    def _optimize_and_split_html(self, file_path: str, temp_root: Path,
                                 converted_images: dict, deleted_images: set,
                                 cover_rels: set, cover_dimensions: dict):
        """
        Limpia mojibake, purga HTML y detecta páginas en blanco.
        Si el archivo resultante supera max_html_size (300 KB), reparte los nodos
        hijos por tamaño acumulado en bytes en 2, 3, ... partes en una sola pasada,
        garantizando que TODAS las partes (incluida la parte 1) queden bajo el umbral.

        Devuelve (is_empty_deleted: bool, split_parts_rels: list[str]).
        """
        T = self.T
        path_obj = Path(file_path)
        orig_rel = path_obj.resolve().relative_to(temp_root.resolve()).as_posix()

        try:
            with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
                content = f.read()

            # Reparar mojibake y BOM
            content = clean_mojibake_and_typography(content)

            soup, is_xml = self._parse_html_preserving_xml(content)
            soup = self._purge_html_soup(
                soup, path_obj.parent, temp_root,
                converted_images, deleted_images, cover_rels, cover_dimensions
            )

            # Detectar y eliminar páginas en blanco/vacías
            if self._is_empty_or_blank_html(soup, path_obj, temp_root, cover_rels, deleted_images):
                try:
                    os.remove(file_path)
                except OSError:
                    pass
                return True, []

            purged_bytes = str(soup).encode('utf-8')
            split_rels = []

            if len(purged_bytes) > self.max_html_size and soup.body:
                children = list(soup.body.find_all(recursive=False))

                # Desempaquetar contenedores únicos si envuelven todo el capítulo
                while len(children) == 1 and children[0].name in ('div', 'section', 'article', 'main'):
                    children[0].unwrap()
                    children = list(soup.body.find_all(recursive=False))

                if len(children) > 1:
                    head_tag = soup.find('head')
                    head_html = str(head_tag) if head_tag else '<head></head>'
                    overhead = len(head_html.encode('utf-8')) + 512
                    # Margen de seguridad del 8% para espacios/saltos de línea entre nodos
                    chunk_budget = max(32 * 1024, int(self.max_html_size * 0.92) - overhead)

                    # Agrupar nodos hijos por tamaño real en bytes
                    chunks = []
                    current_chunk = []
                    current_bytes = 0

                    for child in children:
                        child_bytes = len(str(child).encode('utf-8')) + 2
                        if current_chunk and (current_bytes + child_bytes > chunk_budget):
                            chunks.append(current_chunk)
                            current_chunk = [child]
                            current_bytes = child_bytes
                        else:
                            current_chunk.append(child)
                            current_bytes += child_bytes

                    if current_chunk:
                        chunks.append(current_chunk)

                    if len(chunks) > 1:
                        parser_for_parts = 'xml' if is_xml else HTML_PARSER
                        for part_idx, chunk_nodes in enumerate(chunks[1:], start=2):
                            part_name = f"{path_obj.stem}_part{part_idx}{path_obj.suffix}"
                            part_path = path_obj.with_name(part_name)

                            if is_xml:
                                template = (
                                    f'<?xml version="1.0" encoding="utf-8"?>'
                                    f'<!DOCTYPE html>'
                                    f'<html xmlns="http://www.w3.org/1999/xhtml">'
                                    f'{head_html}<body></body></html>'
                                )
                            else:
                                template = f'<!DOCTYPE html><html>{head_html}<body></body></html>'

                            part_soup = BeautifulSoup(template, parser_for_parts)
                            for node in chunk_nodes:
                                part_soup.body.append(node.extract())

                            with open(part_path, 'w', encoding='utf-8', newline='\n') as f_part:
                                f_part.write(str(part_soup))

                            part_rel = part_path.resolve().relative_to(temp_root.resolve()).as_posix()
                            split_rels.append(part_rel)

                        print(T['SPLIT_MSG'].format(path_obj.name, len(chunks)))

            # Sobrescribir Parte 1 (ya depurada y con solo el primer bloque)
            with open(file_path, 'w', encoding='utf-8', newline='\n') as f:
                f.write(str(soup))

            return False, split_rels

        except Exception as e:
            logging.warning("[HTML SKIP] %s: %s", file_path, e)
            return False, []

    # ----------------------------------------------------------
    # OPF CONSOLIDADO: una única pasada de lectura y escritura
    # ----------------------------------------------------------
    def _update_opf(self, opf_path: str, temp_root: Path,
                    converted_images: dict, deleted_paths: set,
                    split_map: dict):
        """
        Actualiza content.opf en una sola pasada:
          1. Elimina <item> y <itemref> de fuentes, CSS, imágenes y páginas vacías borradas.
          2. Actualiza href y media-type únicamente de las imágenes efectivamente convertidas.
          3. Inserta <item> y <itemref> en orden exacto para todos los capítulos divididos.
        """
        if not opf_path or not os.path.isfile(opf_path):
            return

        opf_dir = Path(opf_path).parent

        try:
            if _LXML_AVAILABLE and _lxml_etree is not None:
                etree = _lxml_etree
                tree = etree.parse(opf_path)
                root_el = tree.getroot()
                opf_ns = root_el.nsmap.get(None, 'http://www.idpf.org/2007/opf')
                ns = f'{{{opf_ns}}}' if opf_ns else ''

                manifest = root_el.find(f'{ns}manifest')
                spine = root_el.find(f'{ns}spine')

                if manifest is not None:
                    removed_ids = set()
                    existing_ids = {item.get('id') for item in manifest if item.get('id')}

                    # 1 & 2. Limpiar borrados y actualizar imágenes convertidas
                    for item in list(manifest):
                        href = item.get('href', '')
                        rel = _resolve_rel_posix(opf_dir, href, temp_root)
                        if rel in deleted_paths:
                            item_id = item.get('id')
                            if item_id:
                                removed_ids.add(item_id)
                            manifest.remove(item)
                            continue
                        if rel in converted_images:
                            new_ext = Path(converted_images[rel]).suffix.lower()
                            item.set('href', _replace_ref_ext(href, new_ext))
                            item.set('media-type', 'image/jpeg' if new_ext == '.jpg' else 'image/bmp')

                    if spine is not None and removed_ids:
                        for itemref in list(spine):
                            if itemref.get('idref') in removed_ids:
                                spine.remove(itemref)

                    # 3. Insertar capítulos divididos (_part2, _part3, ...)
                    for orig_rel, part_rels in split_map.items():
                        orig_item = None
                        for item in manifest:
                            if _resolve_rel_posix(opf_dir, item.get('href', ''), temp_root) == orig_rel:
                                orig_item = item
                                break
                        if orig_item is None:
                            continue

                        orig_href = orig_item.get('href', '')
                        orig_id = orig_item.get('id', 'item')
                        media_type = orig_item.get('media-type', 'application/xhtml+xml')

                        insert_item_idx = list(manifest).index(orig_item) + 1
                        spine_idx = None
                        if spine is not None:
                            for idx_s, itemref in enumerate(list(spine)):
                                if itemref.get('idref') == orig_id:
                                    spine_idx = idx_s + 1
                                    break

                        for part_num, part_rel in enumerate(part_rels, start=2):
                            part_filename = Path(part_rel).name
                            part_href = _replace_ref_filename(orig_href, part_filename)
                            part_id = f"{orig_id}_part{part_num}"
                            while part_id in existing_ids:
                                part_id += "_x"
                            existing_ids.add(part_id)

                            new_item = etree.Element(f'{ns}item')
                            new_item.set('id', part_id)
                            new_item.set('href', part_href)
                            new_item.set('media-type', media_type)
                            manifest.insert(insert_item_idx, new_item)
                            insert_item_idx += 1

                            if spine is not None and spine_idx is not None:
                                new_ref = etree.Element(f'{ns}itemref')
                                new_ref.set('idref', part_id)
                                spine.insert(spine_idx, new_ref)
                                spine_idx += 1

                tree.write(opf_path, xml_declaration=True, encoding='UTF-8', pretty_print=True)

            else:  # Fallback BeautifulSoup
                with open(opf_path, 'r', encoding='utf-8', errors='ignore') as f:
                    soup = BeautifulSoup(f.read(), 'xml')

                manifest = soup.find('manifest')
                spine = soup.find('spine')
                if manifest:
                    removed_ids = set()
                    existing_ids = {item.get('id') for item in manifest.find_all('item') if item.get('id')}

                    for item in list(manifest.find_all('item')):
                        href = item.get('href', '')
                        rel = _resolve_rel_posix(opf_dir, href, temp_root)
                        if rel in deleted_paths:
                            item_id = item.get('id')
                            if item_id:
                                removed_ids.add(item_id)
                            item.decompose()
                            continue
                        if rel in converted_images:
                            new_ext = Path(converted_images[rel]).suffix.lower()
                            item['href'] = _replace_ref_ext(href, new_ext)
                            item['media-type'] = 'image/jpeg' if new_ext == '.jpg' else 'image/bmp'

                    if spine and removed_ids:
                        for itemref in list(spine.find_all('itemref')):
                            if itemref.get('idref') in removed_ids:
                                itemref.decompose()

                    for orig_rel, part_rels in split_map.items():
                        orig_item = None
                        for item in manifest.find_all('item'):
                            if _resolve_rel_posix(opf_dir, item.get('href', ''), temp_root) == orig_rel:
                                orig_item = item
                                break
                        if not orig_item:
                            continue

                        orig_href = orig_item.get('href', '')
                        orig_id = orig_item.get('id', 'item')
                        media_type = orig_item.get('media-type', 'application/xhtml+xml')

                        anchor_item = orig_item
                        anchor_spine = spine.find('itemref', idref=orig_id) if spine else None

                        for part_num, part_rel in enumerate(part_rels, start=2):
                            part_filename = Path(part_rel).name
                            part_href = _replace_ref_filename(orig_href, part_filename)
                            part_id = f"{orig_id}_part{part_num}"
                            while part_id in existing_ids:
                                part_id += "_x"
                            existing_ids.add(part_id)

                            new_el = soup.new_tag('item', href=part_href, id=part_id, **{'media-type': media_type})
                            anchor_item.insert_after(new_el)
                            anchor_item = new_el

                            if anchor_spine:
                                new_ref = soup.new_tag('itemref', idref=part_id)
                                anchor_spine.insert_after(new_ref)
                                anchor_spine = new_ref

                with open(opf_path, 'w', encoding='utf-8') as f:
                    f.write(str(soup))

        except Exception as e:
            logging.warning('[OPF ERROR] %s: %s', opf_path, e)

    # ----------------------------------------------------------
    # NCX (EPUB 2): limpiar vacías e insertar splits
    # ----------------------------------------------------------
    def _patch_ncx(self, temp_dir: str, temp_root: Path, deleted_html_rels: set, split_map: dict):
        """Actualiza toc.ncx: elimina entradas de páginas vacías, inserta partes divididas y renumera playOrder."""
        if not deleted_html_rels and not split_map:
            return

        ncx_path = None
        for root_dir, _, files in os.walk(temp_dir):
            for file in files:
                if file.lower().endswith('.ncx'):
                    ncx_path = os.path.join(root_dir, file)
                    break
            if ncx_path:
                break
        if not ncx_path:
            return

        ncx_dir = Path(ncx_path).parent

        try:
            if _LXML_AVAILABLE and _lxml_etree is not None:
                etree = _lxml_etree
                tree = etree.parse(ncx_path)
                root_el = tree.getroot()
                ncx_ns = root_el.nsmap.get(None, 'http://www.daisy.org/z3986/2005/ncx/')
                ns = f'{{{ncx_ns}}}' if ncx_ns else ''

                # 1. Eliminar navPoints de páginas vacías
                if deleted_html_rels:
                    for nav_point in list(root_el.findall(f'.//{ns}navPoint')):
                        content_el = nav_point.find(f'{ns}content')
                        if content_el is None:
                            continue
                        rel = _resolve_rel_posix(ncx_dir, content_el.get('src', ''), temp_root)
                        if rel in deleted_html_rels:
                            parent = nav_point.getparent()
                            if parent is not None:
                                parent.remove(nav_point)

                # 2. Insertar navPoints de capítulos divididos
                for orig_rel, part_rels in split_map.items():
                    for nav_point in root_el.findall(f'.//{ns}navPoint'):
                        content_el = nav_point.find(f'{ns}content')
                        if content_el is None:
                            continue
                        src = content_el.get('src', '')
                        if _resolve_rel_posix(ncx_dir, src, temp_root) != orig_rel:
                            continue

                        label_el = nav_point.find(f'{ns}navLabel/{ns}text')
                        orig_label = label_el.text if label_el is not None else Path(orig_rel).name
                        parent = nav_point.getparent()
                        if parent is None:
                            break
                        insert_idx = list(parent).index(nav_point) + 1

                        for part_num, part_rel in enumerate(part_rels, start=2):
                            part_filename = Path(part_rel).name
                            new_nav = etree.Element(f'{ns}navPoint')
                            new_nav.set('id', f"{nav_point.get('id', 'navPoint')}_part{part_num}")
                            lbl = etree.SubElement(new_nav, f'{ns}navLabel')
                            txt = etree.SubElement(lbl, f'{ns}text')
                            suffix_lbl = "(cont.)" if len(part_rels) == 1 else f"(part {part_num})"
                            txt.text = f'{orig_label} {suffix_lbl}'
                            cnt = etree.SubElement(new_nav, f'{ns}content')
                            cnt.set('src', _replace_ref_filename(src, part_filename))
                            parent.insert(insert_idx, new_nav)
                            insert_idx += 1
                        break

                for i, np in enumerate(root_el.findall(f'.//{ns}navPoint'), start=1):
                    np.set('playOrder', str(i))

                tree.write(ncx_path, xml_declaration=True, encoding='UTF-8', pretty_print=True)

            else:  # Fallback BeautifulSoup
                with open(ncx_path, 'r', encoding='utf-8', errors='ignore') as f:
                    soup = BeautifulSoup(f.read(), 'xml')

                if deleted_html_rels:
                    for nav_point in list(soup.find_all('navPoint')):
                        content_el = nav_point.find('content')
                        if content_el and _resolve_rel_posix(ncx_dir, content_el.get('src', ''), temp_root) in deleted_html_rels:
                            nav_point.decompose()

                for orig_rel, part_rels in split_map.items():
                    for nav_point in soup.find_all('navPoint'):
                        content_el = nav_point.find('content')
                        if not content_el:
                            continue
                        src = content_el.get('src', '')
                        if _resolve_rel_posix(ncx_dir, src, temp_root) != orig_rel:
                            continue

                        label_el = nav_point.find('text')
                        orig_label = label_el.string if label_el else Path(orig_rel).name
                        anchor_nav = nav_point

                        for part_num, part_rel in enumerate(part_rels, start=2):
                            part_filename = Path(part_rel).name
                            new_nav = soup.new_tag('navPoint', id=f"{nav_point.get('id', 'navPoint')}_part{part_num}")
                            lbl = soup.new_tag('navLabel')
                            txt = soup.new_tag('text')
                            suffix_lbl = "(cont.)" if len(part_rels) == 1 else f"(part {part_num})"
                            txt.string = f'{orig_label} {suffix_lbl}'
                            lbl.append(txt)
                            new_nav.append(lbl)
                            cnt = soup.new_tag('content', src=_replace_ref_filename(src, part_filename))
                            new_nav.append(cnt)
                            anchor_nav.insert_after(new_nav)
                            anchor_nav = new_nav
                        break

                for i, np in enumerate(soup.find_all('navPoint'), start=1):
                    np['playOrder'] = str(i)

                with open(ncx_path, 'w', encoding='utf-8') as f:
                    f.write(str(soup))

        except Exception as e:
            logging.warning('[NCX ERROR] %s: %s', ncx_path, e)

    # ----------------------------------------------------------
    # NAV (EPUB 3): limpiar vacías e insertar splits
    # ----------------------------------------------------------
    def _patch_nav(self, temp_dir: str, temp_root: Path, deleted_html_rels: set, split_map: dict):
        """Actualiza nav.xhtml / toc.xhtml (EPUB 3) eliminando páginas vacías e insertando splits."""
        if not deleted_html_rels and not split_map:
            return

        nav_candidates = []
        for root_dir, _, files in os.walk(temp_dir):
            for file in files:
                if file.lower() in ('nav.xhtml', 'nav.html', 'toc.xhtml', 'toc.html'):
                    nav_candidates.append(os.path.join(root_dir, file))

        for nav_path in nav_candidates:
            try:
                with open(nav_path, 'r', encoding='utf-8', errors='ignore') as f:
                    content = f.read()

                if '<nav' not in content.lower():
                    continue

                nav_dir = Path(nav_path).parent
                soup, is_xml = self._parse_html_preserving_xml(content)
                parser_used = 'xml' if is_xml else HTML_PARSER
                modified = False

                # 1. Eliminar enlaces a páginas vacías
                if deleted_html_rels:
                    for a_tag in list(soup.find_all('a')):
                        rel = _resolve_rel_posix(nav_dir, a_tag.get('href', ''), temp_root)
                        if rel in deleted_html_rels:
                            parent_li = a_tag.find_parent('li')
                            if parent_li and not parent_li.find('ol') and not parent_li.find('ul'):
                                parent_li.decompose()
                                modified = True

                # 2. Insertar enlaces de capítulos divididos
                for orig_rel, part_rels in split_map.items():
                    for a_tag in soup.find_all('a'):
                        href = a_tag.get('href', '')
                        if _resolve_rel_posix(nav_dir, href, temp_root) != orig_rel:
                            continue
                        parent_li = a_tag.find_parent('li')
                        if not parent_li:
                            continue
                        anchor_li = parent_li
                        base_text = a_tag.get_text()
                        for part_num, part_rel in enumerate(part_rels, start=2):
                            part_filename = Path(part_rel).name
                            suffix_lbl = "(cont.)" if len(part_rels) == 1 else f"(part {part_num})"
                            new_li = BeautifulSoup(
                                f'<li><a href="{_replace_ref_filename(href, part_filename)}">'
                                f'{base_text} {suffix_lbl}</a></li>',
                                parser_used
                            ).find('li')
                            if new_li:
                                anchor_li.insert_after(new_li)
                                anchor_li = new_li
                                modified = True
                        break

                if modified:
                    with open(nav_path, 'w', encoding='utf-8') as f:
                        f.write(str(soup))
            except Exception as e:
                logging.warning('[NAV ERROR] %s: %s', nav_path, e)

    # ----------------------------------------------------------
    # ESTADÍSTICAS Y TRASLADO SEGURO DE ORIGINALES
    # ----------------------------------------------------------
    @staticmethod
    def _new_stats(total=0):
        return {
            'total':      total,
            'processed':  0,
            'analyzed':   0,
            'skipped':    0,
            'errors':     0,
            'moved':      0,
            'orig_bytes': 0,
            'new_bytes':  0,
            'lighter':    0,
            'heavier':    0,
            'unchanged':  0,
            'elapsed':    0.0,
        }

    def _record_size_stat(self, stats, orig_size, new_size):
        with self._stats_lock:
            stats['processed']  += 1
            stats['orig_bytes'] += orig_size
            stats['new_bytes']  += new_size
            if new_size < orig_size:
                stats['lighter'] += 1
            elif new_size > orig_size:
                stats['heavier'] += 1
            else:
                stats['unchanged'] += 1

    def _inc_stat(self, stats, key, amount=1):
        if stats is None:
            return
        with self._stats_lock:
            stats[key] += amount

    @staticmethod
    def _format_pct_delta(orig_size, new_size):
        if orig_size <= 0:
            return "0.0%"
        pct = ((new_size - orig_size) / orig_size) * 100.0
        if abs(pct) < 0.05:
            return "0.0%"
        return f"{pct:+.1f}%"

    @staticmethod
    def _is_inside_original(file_path: Path) -> bool:
        return 'ORIGINAL' in {p.upper() for p in file_path.parts[:-1]}

    @staticmethod
    def _get_original_rel(file_path: Path, base_root: Path = None) -> Path:
        """Calcula la ruta relativa dentro de ORIGINAL/ preservando el árbol de subcarpetas."""
        if base_root is not None and base_root.is_dir():
            try:
                return file_path.resolve().relative_to(base_root.resolve())
            except ValueError:
                pass
        return Path(file_path.name)

    def _move_to_original(self, file_path: Path, stats=None, base_root: Path = None):
        """
        Traslada el archivo original procesado a ORIGINAL/ preservando el árbol exacto
        de subcarpetas respecto a base_root.
        Si ya existe un fichero en destino:
          - Si es idéntico (SHA-256), elimina el duplicado sin sobrescribir.
          - Si es distinto, guarda el nuevo con sufijo único ' (1)', ' (2)', etc.
            para NO perder nunca datos.
        """
        T = self.T
        if self._is_inside_original(file_path):
            return
        try:
            root_for_orig = (base_root.resolve()
                             if (base_root is not None and base_root.is_dir())
                             else file_path.parent.resolve())
            rel = self._get_original_rel(file_path, base_root)
            dest_path = root_for_orig / 'ORIGINAL' / rel
            dest_path.parent.mkdir(parents=True, exist_ok=True)

            if not dest_path.exists():
                shutil.move(str(file_path), str(dest_path))
                print(T['MOVED_OK'].format(str(rel)))
            else:
                if _file_sha256(file_path) == _file_sha256(dest_path):
                    file_path.unlink(missing_ok=True)
                    print(T['MOVED_DUP_OK'].format(str(rel)))
                else:
                    counter = 1
                    while True:
                        candidate = dest_path.with_name(f"{dest_path.stem} ({counter}){dest_path.suffix}")
                        if not candidate.exists():
                            break
                        counter += 1
                    shutil.move(str(file_path), str(candidate))
                    rel_saved = candidate.relative_to(root_for_orig / 'ORIGINAL')
                    print(T['MOVED_OK'].format(str(rel_saved)))

            self._inc_stat(stats, 'moved')
        except Exception as e:
            logging.warning("[MOVE ERROR] %s: %s", file_path, e)
            print(T['MOVE_ERROR'].format(e))

    def _print_summary(self, stats):
        """Muestra un resumen sencillo con el recuento de archivos y variación de tamaño."""
        T = self.T
        title = T['SUMMARY_TITLE'] + (T['SUMMARY_SIM_TAG'] if self.dry_run else "")
        print()
        print_banner(title)

        if self.dry_run:
            print(f" {T['SUMMARY_ANALYZED']:<24} {stats['analyzed']}")
            print(f" {T['SUMMARY_ORIG_SIZE']:<24} {format_size(stats['orig_bytes'])}")
            print(f" {T['SUMMARY_DRY_NOTE']}")
            print("=" * 64)
            return

        extra_parts = []
        if stats['errors'] > 0:
            err_txt = T['SUMMARY_ERROR_SG'] if stats['errors'] == 1 else T['SUMMARY_ERROR_PL'].format(stats['errors'])
            extra_parts.append(err_txt)
        if stats['skipped'] > 0:
            skip_txt = T['SUMMARY_SKIPPED_SG'] if stats['skipped'] == 1 else T['SUMMARY_SKIPPED_PL'].format(stats['skipped'])
            extra_parts.append(skip_txt)
        extra_str = f" ({', '.join(extra_parts)})" if extra_parts else f" ({T['SUMMARY_ERROR_PL'].format(0)})"

        print(f" {T['SUMMARY_TREATED']:<24} {stats['processed']} / {stats['total']}{extra_str}")
        if stats['moved'] > 0:
            print(f" {T['SUMMARY_MOVED']:<24} {stats['moved']} -> ORIGINAL/")

        if stats['processed'] > 0:
            orig_b = stats['orig_bytes']
            new_b  = stats['new_bytes']
            diff_b = new_b - orig_b

            print(f" {T['SUMMARY_ORIG_SIZE']:<24} {format_size(orig_b)}")
            print(f" {T['SUMMARY_NEW_SIZE']:<24} {format_size(new_b)}")

            if diff_b < 0:
                pct = (abs(diff_b) / orig_b * 100.0) if orig_b > 0 else 0.0
                result_str = T['SUMMARY_LIGHTER'].format(pct, format_size(abs(diff_b)))
            elif diff_b > 0:
                pct = (diff_b / orig_b * 100.0) if orig_b > 0 else 0.0
                result_str = T['SUMMARY_HEAVIER'].format(pct, format_size(diff_b))
            else:
                result_str = T['SUMMARY_SAME']

            print(f" {T['SUMMARY_RESULT']:<24} {result_str}")

            if stats['processed'] > 1:
                light_txt = (T['SUMMARY_DETAIL_LIGHT_SG'] if stats['lighter'] == 1
                             else T['SUMMARY_DETAIL_LIGHT_PL'].format(stats['lighter']))
                heavy_txt = (T['SUMMARY_DETAIL_HEAVY_SG'] if stats['heavier'] == 1
                             else T['SUMMARY_DETAIL_HEAVY_PL'].format(stats['heavier']))
                detail_parts = [light_txt, heavy_txt]
                if stats['unchanged'] > 0:
                    detail_parts.append(T['SUMMARY_DETAIL_SAME'].format(stats['unchanged']))
                print(f" {T['SUMMARY_DETAIL']:<24} {' | '.join(detail_parts)}")

        print(f" {T['SUMMARY_TIME']:<24} {format_duration(stats['elapsed'])}")
        print("=" * 64)

    # ----------------------------------------------------------
    # PIPELINE PRINCIPAL: 1 EPUB
    # ----------------------------------------------------------
    def process_single_epub(self, epub: Path, current: int = 1, total: int = 1,
                            stats=None, base_root: Path = None,
                            eta_str: str = None, max_img_workers: int = None):
        """Orquesta validación DRM/ZIP, extracción segura, procesado, limpieza, split y reempaquetado."""
        T = self.T
        orig_size = epub.stat().st_size if epub.exists() else 0

        if self.dry_run:
            print(T['SIM_EPUB'].format(current, total, epub.name))
            if not self._is_inside_original(epub):
                rel_sim = self._get_original_rel(epub, base_root)
                print(T['SIM_MOVE'].format(str(rel_sim)))
            self._inc_stat(stats, 'analyzed')
            self._inc_stat(stats, 'orig_bytes', orig_size)
            return

        if eta_str:
            print(T['PROCESSING_ETA'].format(current, total, eta_str, epub.name))
        else:
            print(T['PROCESSING'].format(current, total, epub.name))

        if not zipfile.is_zipfile(epub):
            print(T['NOT_ZIP_SKIP'].format(epub.name))
            self._inc_stat(stats, 'skipped')
            return

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp_dir:
            temp_root = Path(temp_dir).resolve()
            try:
                # 1. Validar DRM y descomprimir de forma segura (anti Zip Slip)
                with zipfile.ZipFile(epub, 'r') as zf:
                    if self._has_drm(zf):
                        print(T['DRM_SKIP'].format(epub.name))
                        self._inc_stat(stats, 'skipped')
                        return
                    self._safe_extract_zip(zf, temp_dir)

                # 1b. Localizar OPF y detectar portadas (con rutas relativas decodificadas)
                opf_path = self._find_opf_path(temp_dir)
                cover_rels = self._extract_cover_rels(opf_path, temp_root)

                # Clasificar archivos internos por tipo
                image_tasks = []
                html_tasks = []
                assets_to_delete = []  # fuentes y CSS externos

                for root_dir, _, files in os.walk(temp_dir):
                    for file in files:
                        full_path = os.path.join(root_dir, file)
                        ext = Path(file).suffix.lower()
                        if ext in HTML_EXTS:
                            html_tasks.append(full_path)
                        elif ext in IMAGE_EXTS:
                            image_tasks.append(full_path)
                        elif ext in FONT_EXTS or ext == '.css':
                            assets_to_delete.append(full_path)

                # Borrar fuentes y hojas de estilo CSS pesadas y registrar sus rutas para limpiar el OPF
                deleted_paths = set()
                for asset_path in assets_to_delete:
                    rel = Path(asset_path).resolve().relative_to(temp_root).as_posix()
                    try:
                        os.remove(asset_path)
                        deleted_paths.add(rel)
                    except OSError:
                        pass

                # 2. MULTIHILO: imágenes en paralelo (100% thread-safe)
                workers = max_img_workers or min(8, os.cpu_count() or 2)

                def optimize_wrapper(img_full_path):
                    rel = Path(img_full_path).resolve().relative_to(temp_root).as_posix()
                    is_cover = rel in cover_rels
                    return self._optimize_image(img_full_path, temp_root, is_cover=is_cover)

                converted_images = {}   # orig_rel -> new_rel
                deleted_images = set()  # orig_rel
                cover_dimensions = {}   # orig_rel -> (w, h)

                if image_tasks:
                    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
                        results = list(executor.map(optimize_wrapper, image_tasks))
                    for res in results:
                        if res['status'] == 'optimized':
                            converted_images[res['orig_rel']] = res['new_rel']
                            if res['dims']:
                                cover_dimensions[res['orig_rel']] = res['dims']
                        elif res['status'] == 'deleted':
                            deleted_images.add(res['orig_rel'])
                            deleted_paths.add(res['orig_rel'])

                # 3. HTML: mojibake, purga, eliminación de vacías y splitting multi-bloque por bytes
                deleted_html_rels = set()
                split_map = {}  # orig_rel -> [part2_rel, part3_rel, ...]

                for html_path in sorted(html_tasks):
                    orig_rel = Path(html_path).resolve().relative_to(temp_root).as_posix()
                    was_empty, part_rels = self._optimize_and_split_html(
                        html_path, temp_root,
                        converted_images, deleted_images,
                        cover_rels, cover_dimensions
                    )
                    if was_empty:
                        deleted_html_rels.add(orig_rel)
                        deleted_paths.add(orig_rel)
                    elif part_rels:
                        split_map[orig_rel] = part_rels

                if deleted_html_rels:
                    print(T['BLANK_REMOVED'].format(len(deleted_html_rels)))

                # 4. Actualizar OPF (en una sola pasada), toc.ncx (EPUB 2) y nav.xhtml (EPUB 3)
                self._update_opf(opf_path, temp_root, converted_images, deleted_paths, split_map)
                self._patch_ncx(temp_dir, temp_root, deleted_html_rels, split_map)
                self._patch_nav(temp_dir, temp_root, deleted_html_rels, split_map)

                # 5. Empaquetar respetando el estándar EPUB (escritura atómica vía .tmp)
                out_name = f"{epub.stem}_{self.device_name}.epub"
                out_path = epub.parent / out_name
                tmp_out  = epub.parent / f".{out_name}.tmp"

                try:
                    with zipfile.ZipFile(tmp_out, 'w', zipfile.ZIP_DEFLATED) as zf:
                        mimetype_path = os.path.join(temp_dir, 'mimetype')
                        if os.path.exists(mimetype_path):
                            zf.write(mimetype_path, 'mimetype', compress_type=zipfile.ZIP_STORED)

                        for root, _, files in os.walk(temp_dir):
                            for file in files:
                                if file == 'mimetype' and root == temp_dir:
                                    continue
                                file_path = os.path.join(root, file)
                                arcname = Path(file_path).relative_to(temp_dir).as_posix()
                                zf.write(file_path, arcname)
                    os.replace(str(tmp_out), str(out_path))
                except Exception:
                    if tmp_out.exists():
                        try:
                            tmp_out.unlink()
                        except OSError:
                            pass
                    raise

                new_size = out_path.stat().st_size
                delta_str = self._format_pct_delta(orig_size, new_size)
                print(T['SAVED_OK_STATS'].format(
                    out_name, format_size(orig_size), format_size(new_size), delta_str
                ))

                if stats is not None:
                    self._record_size_stat(stats, orig_size, new_size)

                # 6. Trasladar original a ORIGINAL/ de forma segura preservando subcarpetas
                self._move_to_original(epub, stats, base_root=base_root)

            except Exception as e:
                print(T['PROC_ERROR'].format(epub.name, e))
                self._inc_stat(stats, 'errors')

    # ----------------------------------------------------------
    # IMÁGENES: optimizador de fondos de pantalla
    # ----------------------------------------------------------
    def configure_wallpaper_options(self):
        """Permite ajustar brillo, contraste, giro, inversión, recorte y tramado para fondos."""
        T = self.T
        opts = self.wallpaper_opts
        inv_lbl = T['YES'] if opts['invert'] else T['NO']
        print(T['WP_OPTS_CURRENT'].format(
            opts['brightness'], opts['contrast'], opts['rotate'],
            inv_lbl, opts['fit_mode'], opts['dither']
        ))
        ans = input(T['WP_OPTS_CHANGE']).strip().upper()
        if ans not in ('S', 'Y'):
            return

        # Brillo
        val = input(T['WP_PROMPT_BRIGHT'].format(opts['brightness'])).strip()
        if val:
            try:
                opts['brightness'] = max(0.5, min(2.0, float(val.replace(',', '.'))))
            except ValueError:
                pass

        # Contraste
        val = input(T['WP_PROMPT_CONTRAST'].format(opts['contrast'])).strip()
        if val:
            try:
                opts['contrast'] = max(0.5, min(2.0, float(val.replace(',', '.'))))
            except ValueError:
                pass

        # Giro
        val = input(T['WP_PROMPT_ROTATE'].format(opts['rotate'])).strip()
        if val in ('0', '90', '180', '270'):
            opts['rotate'] = int(val)

        # Invertir
        val = input(T['WP_PROMPT_INVERT'].format(inv_lbl)).strip().upper()
        if val in ('S', 'Y'):
            opts['invert'] = True
        elif val == 'N':
            opts['invert'] = False

        # Modo ajuste (fit vs fill)
        val = input(T['WP_PROMPT_FIT'].format(opts['fit_mode'])).strip()
        if val == '1':
            opts['fit_mode'] = 'fit'
        elif val == '2':
            opts['fit_mode'] = 'fill'

        # Tramado (floyd vs none)
        val = input(T['WP_PROMPT_DITHER'].format(opts['dither'])).strip()
        if val == '1':
            opts['dither'] = 'floyd'
        elif val == '2':
            opts['dither'] = 'none'

        save_config({'wallpaper_opts': dict(opts)})

    def optimize_wallpapers(self, folder_path):
        """
        Optimiza imágenes sueltas (.jpg/.png/.bmp/.webp/.gif) como fondos de pantalla
        para el dispositivo activo (X3, X4 o X4p):
          1. Aplica orientación EXIF y descarta miniaturas decorativas (<= 15 px).
          2. Aplica rotación opcional, ajuste fit/fill, aplanado Alpha, brillo/contraste e inversión.
          3. Convierte a 4 grises nativos del panel E-Ink (Floyd-Steinberg o puro).
          4. Guarda como BMP 24 bits RGB evitando colisiones (p.ej. foto.jpg + foto.png)
             y traslada el original de forma segura a ORIGINAL/.
        """
        T = self.T
        if not folder_path:
            print(T['INVALID_PATH'])
            return
        path = Path(folder_path)
        if not path.is_dir():
            print(T['INVALID_PATH'])
            return

        suffix = f"_{self.device_name}"

        if self.recursive:
            found_imgs = []
            for root_dir, dirnames, filenames in os.walk(path):
                dirnames[:] = [d for d in dirnames if d.upper() not in self.EXCLUDED_DIRS_UPPER]
                for fname in filenames:
                    f = Path(root_dir) / fname
                    if f.suffix.lower() in IMAGE_EXTS and not f.stem.endswith(('_X3', '_X4', '_X4p')):
                        found_imgs.append(f)
            images = sorted(found_imgs)
        else:
            images = sorted(
                f for f in path.iterdir()
                if f.is_file()
                and f.suffix.lower() in IMAGE_EXTS
                and not f.stem.endswith(('_X3', '_X4', '_X4p'))
            )

        if not images:
            print(T['NO_IMAGES'])
            return

        print(T['FOUND_IMAGES'].format(len(images)))

        stats = self._new_stats(total=len(images))
        start_time = time.time()
        palette_img = create_4gray_palette_image()
        opts = self.wallpaper_opts

        # Detectar colisiones de stem (ej. foto.jpg + foto.png en la misma carpeta)
        stem_counts = {}
        for img_path in images:
            key = (img_path.parent.resolve(), img_path.stem.lower())
            stem_counts[key] = stem_counts.get(key, 0) + 1

        for idx, img_path in enumerate(images, start=1):
            orig_size = img_path.stat().st_size if img_path.exists() else 0

            if self.dry_run:
                print(T['SIM_IMG'].format(idx, len(images), img_path.name))
                if not self._is_inside_original(img_path):
                    rel_sim = self._get_original_rel(img_path, path)
                    print(T['SIM_MOVE'].format(str(rel_sim)))
                stats['analyzed']   += 1
                stats['orig_bytes'] += orig_size
                continue

            try:
                with Image.open(img_path) as raw_img:
                    img = ImageOps.exif_transpose(raw_img)

                    # 1. Descartar miniaturas decorativas
                    if img.width <= 15 or img.height <= 15:
                        stats['skipped'] += 1
                        print(f"[{idx}/{len(images)}]" + T['IMG_SKIPPED'].format(img_path.name))
                        continue

                    # 2. Rotación manual opcional
                    rot = int(opts.get('rotate', 0)) % 360
                    if rot:
                        img = img.rotate(-rot, expand=True)

                    # 3. Aplanar canal Alpha sobre fondo blanco
                    if img.mode in ('RGBA', 'LA', 'PA') or (img.mode == 'P' and 'transparency' in img.info):
                        background = Image.new('RGB', img.size, (255, 255, 255))
                        if img.mode in ('P', 'PA'):
                            img = img.convert('RGBA')
                        background.paste(img, mask=img.split()[-1])
                        img = background

                    # 4. Ajustar a resolución del dispositivo (fit vs fill)
                    if opts.get('fit_mode') == 'fill':
                        img = ImageOps.fit(img, (self.max_width, self.max_height), method=Image.Resampling.LANCZOS)
                    else:
                        img.thumbnail((self.max_width, self.max_height), Image.Resampling.LANCZOS)

                    # 5. Escala de grises + brillo / contraste / invertir
                    img = img.convert('L')
                    brightness = float(opts.get('brightness', 1.0))
                    if abs(brightness - 1.0) > 0.01:
                        img = ImageEnhance.Brightness(img).enhance(brightness)
                    contrast = float(opts.get('contrast', 1.0))
                    if abs(contrast - 1.0) > 0.01:
                        img = ImageEnhance.Contrast(img).enhance(contrast)
                    if opts.get('invert', False):
                        img = ImageOps.invert(img)

                    # 6. Cuantización a 4 grises nativos (con o sin Floyd-Steinberg)
                    dither_mode = (Image.Dither.NONE if opts.get('dither') == 'none'
                                   else Image.Dither.FLOYDSTEINBERG)
                    img = img.convert('RGB').quantize(palette=palette_img, dither=dither_mode).convert('RGB')

                    # 7. Resolver nombre de salida evitando colisiones entre extensiones
                    key = (img_path.parent.resolve(), img_path.stem.lower())
                    if stem_counts.get(key, 1) > 1:
                        ext_tag = img_path.suffix.lstrip('.').lower()
                        out_name = f"{img_path.stem}_{ext_tag}{suffix}.bmp"
                    else:
                        out_name = f"{img_path.stem}{suffix}.bmp"
                    out_path = img_path.parent / out_name
                    img.save(str(out_path), 'BMP')

                new_size = out_path.stat().st_size
                delta_str = self._format_pct_delta(orig_size, new_size)
                print(f"[{idx}/{len(images)}]" + T['SAVED_OK_STATS'].format(
                    out_name, format_size(orig_size), format_size(new_size), delta_str
                ))

                self._record_size_stat(stats, orig_size, new_size)
                self._move_to_original(img_path, stats, base_root=path)

            except Exception as e:
                stats['errors'] += 1
                logging.warning("[WALLPAPER SKIP] %s: %s", img_path.name, e)
                print(f"[{idx}/{len(images)}]" + T['IMG_ERROR'].format(img_path.name, e))

        stats['elapsed'] = time.time() - start_time
        self._print_summary(stats)
        print(T['IMG_SUCCESS'])

    def run_wallpaper_optimization(self):
        """Flujo UI para optimizar imágenes sueltas como fondos de pantalla."""
        T = self.T
        clear_screen()
        print_banner(T['BANNER_CONFIG'])
        if not self.folder_path or not Path(self.folder_path).is_dir():
            print(T['INVALID_PATH'])
            return
        self.configure_wallpaper_options()
        self.optimize_wallpapers(self.folder_path)

    # ----------------------------------------------------------
    # OPTIMIZACIÓN: lote de EPUBs o archivo individual
    # ----------------------------------------------------------
    def run_optimization(self):
        T    = self.T
        path = Path(self.folder_path)
        if not path.exists():
            print(T['INVALID_PATH'])
            return

        # Si el usuario seleccionó un único archivo .epub
        if path.is_file():
            if path.suffix.lower() == '.epub':
                stats = self._new_stats(total=1)
                start_time = time.time()
                self.process_single_epub(path, current=1, total=1, stats=stats)
                stats['elapsed'] = time.time() - start_time
                self._print_summary(stats)
                print(T['SUCCESS_ALL'])
            else:
                print(T['INVALID_PATH'])
            return

        if self.recursive:
            found_epubs = []
            for root_dir, dirnames, filenames in os.walk(path):
                dirnames[:] = [d for d in dirnames if d.upper() not in self.EXCLUDED_DIRS_UPPER]
                for fname in filenames:
                    if fname.lower().endswith('.epub'):
                        p_ep = Path(root_dir) / fname
                        if not p_ep.stem.endswith(('_X3', '_X4', '_X4p')):
                            found_epubs.append(p_ep)
            epubs = sorted(found_epubs)
        else:
            epubs = sorted(
                e for e in path.glob('*.epub')
                if not e.stem.endswith(('_X3', '_X4', '_X4p'))
            )

        if not epubs:
            print(T['NO_EPUBS'])
            return

        print(T['FOUND_EPUBS'].format(len(epubs)))

        total = len(epubs)
        stats = self._new_stats(total=total)
        start_time = time.time()

        jobs = max(1, int(self.jobs))
        if jobs > 1 and total > 1 and not self.dry_run:
            # Procesamiento paralelo de libros repartiendo hilos internos de imagen
            cpu_count = os.cpu_count() or 2
            img_workers = max(1, cpu_count // jobs)

            def _worker(args_tuple):
                idx, epub_item = args_tuple
                self.process_single_epub(
                    epub_item, current=idx, total=total,
                    stats=stats, base_root=path, max_img_workers=img_workers
                )

            with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
                list(pool.map(_worker, enumerate(epubs, start=1)))
        else:
            for idx, epub in enumerate(epubs, start=1):
                eta_str = None
                if not self.dry_run and idx > 1 and total > 2:
                    elapsed_so_far = time.time() - start_time
                    avg_per_book = elapsed_so_far / (idx - 1)
                    remaining = avg_per_book * (total - idx + 1)
                    eta_str = format_duration(remaining)
                self.process_single_epub(
                    epub, current=idx, total=total,
                    stats=stats, base_root=path, eta_str=eta_str
                )

        stats['elapsed'] = time.time() - start_time
        self._print_summary(stats)
        print(T['SUCCESS_ALL'])

    # ----------------------------------------------------------
    # UI: selección de carpeta o archivo
    # ----------------------------------------------------------
    def select_folder(self):
        T = self.T
        clear_screen()
        print_banner(T['BANNER_CONFIG'])
        print(T['FOLDER_INTRO'])
        entered = input_path(T['FOLDER_PROMPT'].format(self.folder_path))
        if entered:
            self.folder_path = entered
        if not self.folder_path:
            self.folder_path = os.getcwd()
        save_config({'folder_path': str(self.folder_path)})

    # ----------------------------------------------------------
    # UI: menú interactivo
    # ----------------------------------------------------------
    def show_menu(self):
        T = self.T
        while True:
            clear_screen()
            print_banner(T['BANNER_MENU'])
            print(T['ACTIVE_FOLDER'].format(self.folder_path))
            print(T['ACTIVE_DEVICE'].format(self.device_name, self.max_width, self.max_height))

            sim_label = T['SIM_LABEL'] if self.dry_run else ""
            print(T['ACTIONS_HEADER'].format(sim_label))
            print(T['MENU_1'])
            print(T['MENU_2_ON'] if self.dry_run else T['MENU_2_OFF'])
            print(T['MENU_3'])
            print(T['MENU_4'])
            print(T['MENU_5'])
            print(T['MENU_6_ON'] if self.recursive else T['MENU_6_OFF'])
            print(T['MENU_0'])

            choice = input(T['SELECT_OPTION']).strip()

            if choice == '1':
                self.run_optimization()
                input(T['PRESS_ENTER'])
            elif choice == '2':
                self.dry_run = not self.dry_run
            elif choice == '3':
                self.select_folder()
            elif choice == '4':
                self.select_device()
                input(T['PRESS_ENTER'])
            elif choice == '5':
                self.run_wallpaper_optimization()
                input(T['PRESS_ENTER'])
            elif choice == '6':
                self.recursive = not self.recursive
                save_config({'recursive_scan': self.recursive})
            elif choice == '0':
                print(T['EXIT_MSG'])
                sys.exit(0)
            else:
                input(T['UNKNOWN_CMD'])

    # ----------------------------------------------------------
    # PUNTO DE ENTRADA INTERACTIVO
    # ----------------------------------------------------------
    def start(self):
        T = self.T
        try:
            saved_config = load_config()

            # Si ya se ha configurado anteriormente, saltamos directamente al menú
            if not saved_config.get('onboarding_done', False):
                clear_screen()
                print(T['LXML_ON'] if _LXML_AVAILABLE else T['LXML_OFF'])
                print()
                print(T['PROMO_START'])
                print(f"\n{T['PROMO_END']}")

                user_choice = input(T['CONTINUE_PROMPT']).strip().upper()
                if user_choice not in ('S', 'Y'):
                    print(T['GOODBYE'])
                    sys.exit(0)

                self.select_device()
                self.select_folder()
                save_config({'onboarding_done': True})

            self.show_menu()
        except KeyboardInterrupt:
            print(T['INTERRUPT'])
            sys.exit(0)


def main():
    lang = get_ui_language()
    T = TEXTS[lang]

    parser = argparse.ArgumentParser(description=T['CLI_DESC'])
    parser.add_argument("path", nargs="?", default=None, help=T['CLI_HELP_PATH'])
    parser.add_argument("--device", "-d", choices=["X3", "X4", "X4p"], default=None, help=T['CLI_HELP_DEVICE'])
    parser.add_argument("--dry-run", action="store_true", help=T['CLI_HELP_DRYRUN'])

    rec_group = parser.add_mutually_exclusive_group()
    rec_group.add_argument("--recursive", action="store_true", help=T['CLI_HELP_REC'])
    rec_group.add_argument("--no-recursive", action="store_true", help=T['CLI_HELP_NOREC'])

    parser.add_argument("--jobs", "-j", type=int, default=1, help=T['CLI_HELP_JOBS'])
    parser.add_argument("--wallpapers", "-w", action="store_true", help=T['CLI_HELP_WP'])
    parser.add_argument("--brightness", type=float, default=None, help=T['CLI_HELP_BRIGHT'])
    parser.add_argument("--contrast", type=float, default=None, help=T['CLI_HELP_CONTRAST'])
    parser.add_argument("--rotate", type=int, choices=[0, 90, 180, 270], default=None, help=T['CLI_HELP_ROTATE'])
    parser.add_argument("--invert", action="store_true", help=T['CLI_HELP_INVERT'])
    parser.add_argument("--fill", action="store_true", help=T['CLI_HELP_FILL'])
    parser.add_argument("--no-dither", action="store_true", help=T['CLI_HELP_NODITHER'])

    args = parser.parse_args()

    app = XteinkOptimizerApp(T)
    if args.recursive:
        app.recursive = True
    elif args.no_recursive:
        app.recursive = False

    if args.jobs and args.jobs > 0:
        app.jobs = args.jobs

    if args.brightness is not None:
        app.wallpaper_opts['brightness'] = max(0.5, min(2.0, args.brightness))
    if args.contrast is not None:
        app.wallpaper_opts['contrast'] = max(0.5, min(2.0, args.contrast))
    if args.rotate is not None:
        app.wallpaper_opts['rotate'] = args.rotate
    if args.invert:
        app.wallpaper_opts['invert'] = True
    if args.fill:
        app.wallpaper_opts['fit_mode'] = 'fill'
    if args.no_dither:
        app.wallpaper_opts['dither'] = 'none'

    # Modo CLI no interactivo si se pasa argumento de ruta
    if args.path:
        target_path = Path(args.path.strip('"\'')).resolve()
        if not target_path.exists():
            print(T['CLI_NOT_FOUND'].format(target_path))
            sys.exit(1)

        app.folder_path = str(target_path)
        if args.device:
            app.device_name = args.device
            profile = DEVICE_PROFILES[app.device_name]
            app.max_width = profile['max_width']
            app.max_height = profile['max_height']

        app.dry_run = args.dry_run
        print(T['CLI_BANNER'].format(app.folder_path, app.device_name, app.recursive, app.dry_run))
        if args.wallpapers:
            app.optimize_wallpapers(app.folder_path)
        else:
            app.run_optimization()
    else:
        app.start()


if __name__ == "__main__":
    main()
