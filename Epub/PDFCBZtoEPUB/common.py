"""
common.py - Utilidades comunes para la suite PDFCBZtoEPUB
Contiene perfiles de dispositivos, generadores de EPUB, división de páginas dobles,
extracción de cómics (CBZ y CBR), selector gráfico de carpetas y utilidades de log/consola.
"""

import difflib
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from xml.sax.saxutils import escape as xml_escape

from PIL import Image, ImageOps

try:
    import numpy as np
    HAS_NUMPY = True
except ImportError:
    HAS_NUMPY = False

# =========================================================
# PERFILES DE DISPOSITIVOS
# =========================================================
DEVICE_PROFILES = {
    'default': {
        'name': 'Estándar / Genérico (1600x2400)',
        'max_width': 1600,
        'max_height': 2400,
        'quality': 82,
    },
    'kindle_oasis': {
        'name': 'Kindle Oasis / Paperwhite (1264x1680)',
        'max_width': 1264,
        'max_height': 1680,
        'quality': 80,
    },
    'kindle_basic': {
        'name': 'Kindle Básico (1072x1448)',
        'max_width': 1072,
        'max_height': 1448,
        'quality': 78,
    },
    'kobo_forma': {
        'name': 'Kobo Forma / Sage / Elipsa (1440x1920)',
        'max_width': 1440,
        'max_height': 1920,
        'quality': 82,
    },
    'kobo_clara': {
        'name': 'Kobo Clara / Nia (1072x1448)',
        'max_width': 1072,
        'max_height': 1448,
        'quality': 78,
    },
    'tablet_hd': {
        'name': 'Tablet HD / iPad (2048x2732)',
        'max_width': 2048,
        'max_height': 2732,
        'quality': 85,
    },
}

# =========================================================
# UTILIDADES DE CONSOLA Y CARPETAS
# =========================================================
def clear_screen():
    os.system('cls' if os.name == 'nt' else 'clear')

def print_banner(text: str):
    print("=" * 64)
    print(f" {text}")
    print("=" * 64)

def sanitize_filename(name: str) -> str:
    name = re.sub(r'[\\/*?:"<>|]', "", name).strip()
    return name[:200]

def select_folder_dialog(initial_dir: Optional[str] = None) -> Optional[str]:
    """Abre un diálogo nativo de Windows/SO para elegir carpeta con Tkinter."""
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes('-topmost', True)
        selected = filedialog.askdirectory(
            initialdir=initial_dir or os.getcwd(),
            title="Selecciona la carpeta de cómics / libros"
        )
        root.destroy()
        if selected:
            return os.path.normpath(selected)
    except Exception:
        pass
    return None

def input_path_with_fallback(prompt: str, allow_dialog: bool = True) -> str:
    """
    Solicita ruta por consola. Si se escribe 'g' o se deja vacío con allow_dialog,
    intenta abrir el selector gráfico.
    """
    entrada = input(prompt).strip().strip('"\'')
    if entrada.lower() in ('g', 'gui', 'd', 'dialog') and allow_dialog:
        gui_folder = select_folder_dialog()
        if gui_folder:
            print(f" -> Carpeta seleccionada: {gui_folder}")
            return gui_folder
    return entrada

# =========================================================
# SOPORTE DE ARCHIVOS CBZ Y CBR
# =========================================================
SEVEN_ZIP_PATH = None
for candidate in [
    Path(os.environ.get("ProgramFiles", "C:\\Program Files")) / "7-Zip" / "7z.exe",
    Path(os.environ.get("ProgramFiles(x86)", "C:\\Program Files (x86)")) / "7-Zip" / "7z.exe",
    Path("C:/Program Files/7-Zip/7z.exe"),
    Path("C:/Program Files (x86)/7-Zip/7z.exe"),
]:
    if candidate.exists():
        SEVEN_ZIP_PATH = str(candidate)
        break

def extract_archive_images(archive_path: Path, output_dir: Path) -> List[Path]:
    """
    Extrae imágenes tanto de CBZ (ZIP) como de CBR (RAR vía 7-zip o rarfile).
    Retorna la lista de rutas de imágenes extraídas en orden natural.
    """
    IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp', '.tiff'}
    output_dir.mkdir(parents=True, exist_ok=True)
    suffix = archive_path.suffix.lower()

    if suffix in ('.cbz', '.zip'):
        with zipfile.ZipFile(archive_path, 'r') as zf:
            for name in zf.namelist():
                if Path(name).suffix.lower() in IMAGE_EXTS and not Path(name).name.startswith('.') and '__MACOSX' not in name:
                    zf.extract(name, output_dir)

    elif suffix in ('.cbr', '.rar'):
        extracted = False
        # Intento 1: 7-Zip si está disponible
        if SEVEN_ZIP_PATH:
            try:
                cmd = [SEVEN_ZIP_PATH, "x", "-y", f"-o{str(output_dir)}", str(archive_path)]
                subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
                extracted = True
            except Exception:
                extracted = False

        # Intento 2: rarfile si 7z falló
        if not extracted:
            try:
                import rarfile
                with rarfile.RarFile(archive_path, 'r') as rf:
                    for name in rf.namelist():
                        if Path(name).suffix.lower() in IMAGE_EXTS and not Path(name).name.startswith('.') and '__MACOSX' not in name:
                            rf.extract(name, output_dir)
                extracted = True
            except Exception as e:
                raise RuntimeError(f"No se pudo extraer CBR ({archive_path.name}). Asegúrate de tener 7-Zip o WinRAR instalado.")

    # Buscar todas las imágenes extraídas y ordenarlas naturalmente
    found_images = []
    for root, _, files in os.walk(output_dir):
        for f in files:
            p = Path(root) / f
            if p.suffix.lower() in IMAGE_EXTS and not p.name.startswith('.'):
                found_images.append(p)

    def _natural_sort_key(p: Path):
        return [int(text) if text.isdigit() else text.lower() for text in re.split(r'(\d+)', p.name)]

    found_images.sort(key=_natural_sort_key)
    return found_images

# =========================================================
# DETECCIÓN DE PÁGINAS EN BLANCO / EN NEGRO / VACÍAS
# =========================================================
def is_blank_or_black_page(img: Image.Image, tol_std: float = 3.5) -> bool:
    """
    Determina si una imagen es una página en blanco o en negro sin contenido sustancial.
    Utiliza submuestreo ::8 para máxima velocidad en la comprobación.
    tol_std: desviación estándar máxima para considerar la página uniforme/vacía.
    """
    try:
        gray_img = img.convert('L')
        if HAS_NUMPY:
            gray_sample = np.array(gray_img)[::8, ::8]
            std_val = float(np.std(gray_sample))
            mean_val = float(np.mean(gray_sample))
        else:
            small = gray_img.resize((50, 50), Image.Resampling.BILINEAR)
            pixels = list(small.getdata())
            mean_val = sum(pixels) / len(pixels)
            variance = sum((p - mean_val) ** 2 for p in pixels) / len(pixels)
            std_val = variance ** 0.5

        # Si la desviación estándar es muy baja (página prácticamente uniforme)
        if std_val < tol_std:
            # Página en negro puro o casi negro (media < 25)
            if mean_val < 25.0:
                return True
            # Página en blanco puro o casi blanco (media > 230)
            if mean_val > 230.0:
                return True
    except Exception:
        pass
    return False

# =========================================================
# OPTIMIZACIONES PARA HOJAS ESCANEADAS (DESKEW, AUTOCROP, LIMPIEZA)
# =========================================================
def estimate_skew_angle(img: Image.Image) -> float:
    """
    Estima el ángulo de inclinación (skew) de una página de texto escaneada
    utilizando el perfil de proyección horizontal sobre una versión reducida.
    Rango de búsqueda: -4.0 a +4.0 grados.
    """
    try:
        w, h = img.size
        target_h = 400
        target_w = max(100, int(w * (target_h / max(1, h))))
        small = img.convert('L').resize((target_w, target_h), Image.Resampling.BILINEAR)

        if HAS_NUMPY:
            arr_small = np.array(small)
            bin_small = (arr_small < 200).astype(np.int32)
            if np.sum(bin_small) < 50:
                return 0.0

            angles = np.linspace(-4.0, 4.0, 17)
            best_score = -1.0
            best_angle = 0.0

            for a in angles:
                rot = small.rotate(a, resample=Image.Resampling.BILINEAR, fillcolor=255)
                rot_arr = (np.array(rot) < 200).astype(np.int32)
                score = float(np.sum(np.sum(rot_arr, axis=1) ** 2))
                if score > best_score:
                    best_score = score
                    best_angle = a

            return float(best_angle)
    except Exception:
        pass
    return 0.0

def deskew_image_if_needed(img: Image.Image) -> Image.Image:
    """Endereza una imagen escaneada si detecta una inclinación >= 0.5 grados."""
    try:
        angle = estimate_skew_angle(img)
        if abs(angle) >= 0.5:
            return img.rotate(angle, resample=Image.Resampling.BICUBIC, fillcolor=(255, 255, 255) if img.mode == 'RGB' else 255)
    except Exception:
        pass
    return img

def autocrop_margins(img: Image.Image, padding: int = 15, white_threshold: int = 240) -> Image.Image:
    """
    Recorta automáticamente márgenes blancos excesivos en páginas escaneadas
    para aprovechar la pantalla completa del lector digital.
    """
    try:
        w, h = img.size
        gray = img.convert('L')
        if HAS_NUMPY:
            arr = np.array(gray)
            content_coords = np.where(arr < white_threshold)
            if content_coords[0].size < 100:
                return img
            ymin, ymax = int(content_coords[0].min()), int(content_coords[0].max())
            xmin, xmax = int(content_coords[1].min()), int(content_coords[1].max())
        else:
            from PIL import ImageOps
            bbox = ImageOps.invert(gray).getbbox()
            if not bbox:
                return img
            xmin, ymin, xmax, ymax = bbox

        box = (
            max(0, xmin - padding),
            max(0, ymin - padding),
            min(w, xmax + 1 + padding),
            min(h, ymax + 1 + padding)
        )
        crop_w = box[2] - box[0]
        crop_h = box[3] - box[1]

        # Solo recortar si se elimina al menos un 5% de margen y no es un recorte destructivo (>40% mantenido)
        if crop_w >= w * 0.4 and crop_h >= h * 0.4:
            if crop_w < w * 0.95 or crop_h < h * 0.95:
                return img.crop(box)
    except Exception:
        pass
    return img

def preprocess_image_for_ocr(img: Image.Image) -> Image.Image:
    """
    Preprocesa una imagen escaneada para maximizar la precisión de Tesseract OCR:
    1. Conversión a escala de grises
    2. Enderezado de inclinación (Deskew)
    3. Limpieza de bordes oscuros / sombras de lomo del escáner
    4. Conservación de escala de grises para el binarizador adaptativo de Leptonica/Tesseract
    """
    try:
        gray = img.convert('L')
        # Enderezar primero
        angle = estimate_skew_angle(gray)
        if abs(angle) >= 0.5:
            gray = gray.rotate(angle, resample=Image.Resampling.BICUBIC, fillcolor=255)

        if HAS_NUMPY:
            arr = np.array(gray)
            h, w = arr.shape
            # Limpiar bordes extremos oscuros (sombra del lomo o margen del escáner en bordes de ~2.5%)
            border_x = max(8, int(w * 0.025))
            if arr[:, :border_x].mean() < 210:
                arr[:, :border_x] = 255
            if arr[:, -border_x:].mean() < 210:
                arr[:, -border_x:] = 255
            return Image.fromarray(arr)
        return gray
    except Exception:
        pass
    return img.convert('L')

def repair_damaged_text_artifacts(text: str) -> str:
    """
    Restaura caracteres corrompidos (\ufffd / rombo ) debidos a fuentes PDF sin
    tabla ToUnicode o colisiones de codificación habituales en libros en español:
    - Palabras con letras espaciadas (ej: C o n t e n i d o -> Contenido, P r ó l o g o -> Prólogo)
    - Comillas de apertura y cierre (ej: De inmigrante... EXITOSO -> “De inmigrante... EXITOSO”)
    - Tildes perdidas en palabras comunes (ms -> más, est -> está, etc.)
    - Desinencias verbales y sustantivos regulares (-cin -> -ción, -sin -> -sión)
    """
    if not text:
        return text

    # Restaurar palabras con letras artificialmente espaciadas por maquetación de títulos
    if re.search(r'\b[a-zA-ZáéíóúüñÁÉÍÓÚÜÑ]\s+[a-zA-ZáéíóúüñÁÉÍÓÚÜÑ]\s+[a-zA-ZáéíóúüñÁÉÍÓÚÜÑ]\s+[a-zA-ZáéíóúüñÁÉÍÓÚÜÑ]\b', text):
        def _fix_spaced_line(line: str) -> str:
            tokens = re.split(r'(\s{2,})', line)
            def _fix_tok(tok: str) -> str:
                parts = tok.split(' ')
                if len(parts) >= 2 and sum(len(p) == 1 for p in parts) >= len(parts) * 0.7:
                    return ''.join(parts)
                return tok
            return ''.join(_fix_tok(t) for t in tokens)
        text = '\n'.join(_fix_spaced_line(l) for l in text.splitlines())

    bad = '\ufffd'
    if bad not in text:
        return text

    # 1. Signos de apertura ortográficos (¿, ¡, “, ”)
    #  seguido de texto que termina en ? -> ¿
    text = re.sub(r'(^|[\s(\[{])' + bad + r'(?=[^.!?]*\?)', r'\1¿', text)
    #  seguido de texto que termina en ! -> ¡
    text = re.sub(r'(^|[\s(\[{])' + bad + r'(?=[^.!?]*\!)', r'\1¡', text)
    #  al inicio de cita o palabra -> comilla de apertura “
    text = re.sub(r'(^|[\s(\[{])' + bad + r'([a-zA-Z\u00C0-\u017F])', r'\1“\2', text)
    # Letra o puntuación seguida de  -> comilla de cierre ”
    text = re.sub(r'([a-zA-Z\u00C0-\u017F.!?])' + bad + r'($|[\s)\]}.,;:!?])', r'\1”\2', text)

    # 2. Desinencias y sufijos comunes en español
    text = re.sub(r'(\w+)ci' + bad + r'n\b', r'\g<1>ción', text, flags=re.IGNORECASE)
    text = re.sub(r'(\w+)si' + bad + r'n\b', r'\g<1>sión', text, flags=re.IGNORECASE)
    text = re.sub(r'(\w+)gi' + bad + r'n\b', r'\g<1>gión', text, flags=re.IGNORECASE)
    text = re.sub(r'(\w+)z' + bad + r'n\b', r'\g<1>zón', text, flags=re.IGNORECASE)
    text = re.sub(r'(\w+)tr' + bad + r'n\b', r'\g<1>trón', text, flags=re.IGNORECASE)
    text = re.sub(r'(\w+)dr' + bad + r'n\b', r'\g<1>drón', text, flags=re.IGNORECASE)
    text = re.sub(r'(\w+)ti' + bad + r'n\b', r'\g<1>tión', text, flags=re.IGNORECASE)
    # Desinencias verbales en condicional e imperfecto (-aría, -ería, -iría, -ía)
    text = re.sub(r'(\b\w{3,})(ar|er|ir|ur|ec|nd|ov|av|dr|br|qu|ll|ñ|g|v)' + bad + r'a\b', r'\1\2ía', text, flags=re.IGNORECASE)
    text = re.sub(r'(\b\w{3,})(ar|er|ir|ur|ec|nd|ov|av|dr|br|qu|ll|ñ|g|v)' + bad + r'as\b', r'\1\2ías', text, flags=re.IGNORECASE)
    text = re.sub(r'(\b\w{3,})(ar|er|ir|ur|ec|nd|ov|av|dr|br|qu|ll|ñ|g|v)' + bad + r'amos\b', r'\1\2íamos', text, flags=re.IGNORECASE)

    # 3. Palabras frecuentes con tilde o eñe
    common_fixes = [
        (r'\bm' + bad + r's\b', 'más'),
        (r'\best' + bad + r'\b', 'está'),
        (r'\best' + bad + r'n\b', 'están'),
        (r'\btambi' + bad + r'n\b', 'también'),
        (r'\bdespu' + bad + r's\b', 'después'),
        (r'\badem' + bad + r's\b', 'además'),
        (r'\bas' + bad + r'\b', 'así'),
        (r'\baqu' + bad + r'\b', 'aquí'),
        (r'\bs' + bad + r'\b', 'sí'),
        (r'\bqu' + bad + r'\b', 'qué'),
        (r'\bc' + bad + r'mo\b', 'cómo'),
        (r'\bcu' + bad + r'ndo\b', 'cuándo'),
        (r'\bd' + bad + r'nde\b', 'dónde'),
        (r'\bqui' + bad + r'n\b', 'quién'),
        (r'\bporqu' + bad + r'\b', 'porqué'),
        (r'\btodav' + bad + r'a\b', 'todavía'),
        (r'\bd' + bad + r'a\b', 'día'),
        (r'\bd' + bad + r'as\b', 'días'),
        (r'\bhab' + bad + r'a\b', 'había'),
        (r'\bhab' + bad + r'an\b', 'habían'),
        (r'\bpod' + bad + r'a\b', 'podía'),
        (r'\bten' + bad + r'a\b', 'tenía'),
        (r'\bser' + bad + r'a\b', 'sería'),
        (r'\ba' + bad + r'o\b', 'año'),
        (r'\ba' + bad + r'os\b', 'años'),
        (r'\bse' + bad + r'or\b', 'señor'),
        (r'\bse' + bad + r'ora\b', 'señora'),
        (r'\bni' + bad + r'o\b', 'niño'),
        (r'\bni' + bad + r'a\b', 'niña'),
        (r'\bpeque' + bad + r'o\b', 'pequeño'),
        (r'\bpeque' + bad + r'a\b', 'pequeña'),
        (r'\bp' + bad + r'gina\b', 'página'),
        (r'\bp' + bad + r'ginas\b', 'páginas'),
        (r'\bpr' + bad + r'logo\b', 'prólogo'),
        (r'\bep' + bad + r'grafe\b', 'epígrafe'),
        (r'\bcap' + bad + r'tulo\b', 'capítulo'),
        (r'\bcap' + bad + r'tulos\b', 'capítulos'),
        (r'\bt' + bad + r'tulo\b', 'título'),
        (r'\bt' + bad + r'tulos\b', 'títulos'),
        (r'\bespa' + bad + r'ol\b', 'español'),
        (r'\bespa' + bad + r'ola\b', 'española'),
        (r'\bespa' + bad + r'oles\b', 'españoles'),
        (r'\bespa' + bad + r'olas\b', 'españolas'),
        (r'\bcoraz' + bad + r'n\b', 'corazón'),
        (r'\braz' + bad + r'n\b', 'razón'),
        (r'\buni' + bad + r'n\b', 'unión'),
        (r'\bopini' + bad + r'n\b', 'opinión'),
        (r'\bpasici' + bad + r'n\b', 'posición'),
        (r'\bvisi' + bad + r'n\b', 'visión'),
        (r'\bpas' + bad + r'n\b', 'pasión'),
        (r'\billusi' + bad + r'n\b', 'ilusión'),
        (r'\b' + bad + r'l\b', 'él'),
        (r'(\ben|para|de|a|hacia|sobre)\s+' + bad + r'\b', r'\1 él'),
        (r'(\ben|para|de|hacia|sobre)\s+m' + bad + r'\b', r'\1 mí'),
        (r'(\ben|para|de|hacia|sobre)\s+t' + bad + r'\b', r'\1 ti'),
        (r'\bdar' + bad + r'\b', 'daré'),
        (r'\bestar' + bad + r'\b', 'estará'),
        (r'\btendr' + bad + r'\b', 'tendrá'),
        (r'\bhabr' + bad + r'\b', 'habrá'),
        (r'\bser' + bad + r'\b', 'será'),
        (r'\bvivi' + bad + r'\b', 'vivió'),
        (r'\bmuri' + bad + r'\b', 'murió'),
        (r'\bnaci' + bad + r'\b', 'nació'),
        (r'\bsurgi' + bad + r'\b', 'surgió'),
        (r'\blleg' + bad + r'\b', 'llegó'),
        (r'\bpas' + bad + r'\b', 'pasó'),
        (r'\bqued' + bad + r'\b', 'quedó'),
        (r'\bdej' + bad + r'\b', 'dejó'),
        (r'\btom' + bad + r'\b', 'tomó'),
    ]

    for pat, rep in common_fixes:
        text = re.sub(pat, rep, text, flags=re.IGNORECASE)

    return text

def clean_ocr_text_stream(raw_text: str, book_title: str = "", book_author: str = "") -> str:
    """
    Post-procesamiento y limpieza de texto OCR:
    1. Preserva separaciones naturales de párrafos y títulos (bloques entre dobles saltos de línea)
    2. Filtra cabeceras recurrentes (título del libro y autor), títulos repetidos y números de página aislados
    3. Une palabras partidas por guión de final de línea (de-hyphenation)
    4. Reconstruye párrafos continuos fluidos sin juntar títulos independientes con el cuerpo
    """
    if not raw_text:
        return ''

    # Normalizar saltos de línea
    text = raw_text.replace('\r\n', '\n').replace('\r', '\n')

    # Filtrar cabecera en las primeras líneas si es un número, título o autor recurrente
    lines = [l for l in text.split('\n')]
    core_title = re.split(r'\s*[-–—(]\s*', book_title)[0].strip() if book_title else ""
    norm_title = re.sub(r'\W+', '', core_title.lower()) if core_title else ""

    core_author = re.split(r'\s*[-–—(]\s*', book_author)[0].strip() if book_author else ""
    norm_author = re.sub(r'\W+', '', core_author.lower()) if core_author else ""
    author_parts = [re.sub(r'\W+', '', p.lower()) for p in core_author.split() if len(p) >= 3]

    def _is_running_header(l_str: str) -> bool:
        s = l_str.strip()
        if not s:
            return True
        s_clean = re.sub(r'^[\|\:\.\-\s«»=]+|[\|\:\.\-\s«»=]+$', '', s).strip()
        if not s_clean:
            return True
        # Ruido de borde de escáner en cabecera (líneas aisladas de 1 a 3 caracteres no alfanuméricos o mayúsculas sueltas como 'PEA', '==', '|')
        if len(s_clean) <= 3 and not s_clean.isdigit() and not re.match(r'^[ivxlcdm]+$', s_clean, re.I):
            return True
        if s_clean.isdigit() or re.match(r'^(p[aá]g\.?\s*\d+|\d+\s*[-/|]\s*\d+|[ivxlcdm]+)$', s_clean, re.IGNORECASE):
            return True
        # Encabezado con número y título del libro o autor (ej. "20 Ken BLANCHARD" o "40 El poder del pensamiento flexible" o "Tres tipos de mentes... 41")
        if re.match(r'^\d+\s+[A-Za-zÁÉÍÓÚáéíóúñÑ]', s_clean) or re.search(r'[A-Za-zÁÉÍÓÚáéíóúñÑ]\s+\d+$', s_clean):
            if len(s_clean) < 65:
                return True
        norm_s = re.sub(r'\W+', '', s_clean.lower())
        if norm_title and len(s_clean) < 70:
            if norm_s and (norm_s in norm_title or norm_title in norm_s):
                return True
            if len(norm_s) >= 8 and len(norm_title) >= 8:
                if difflib.SequenceMatcher(None, norm_s, norm_title).ratio() >= 0.65:
                    return True
        if (norm_author or author_parts) and len(s_clean) < 55:
            if norm_author and (norm_s in norm_author or norm_author in norm_s):
                return True
            if any(p in norm_s for p in author_parts):
                return True
            # Tolerancia a erratas tipográficas en el autor (ej: Schopenahuer vs Schopenhauer)
            if any(len(p) >= 5 and difflib.SequenceMatcher(None, norm_s, p).ratio() >= 0.70 for p in author_parts):
                return True
            if len(norm_s) >= 6 and len(norm_author) >= 6:
                if difflib.SequenceMatcher(None, norm_s, norm_author).ratio() >= 0.55:
                    return True
        return False

    while lines and _is_running_header(lines[0]):
        lines.pop(0)

    # Filtrar pie en las últimas líneas
    while lines and (not lines[-1].strip() or lines[-1].strip().isdigit() or re.match(r'^(p[aá]g\.?\s*\d+|\d+\s*[-/|]\s*\d+|[ivxlcdm]+)$', lines[-1].strip(), re.IGNORECASE)):
        lines.pop()

    if not lines:
        return ''

    text = '\n'.join(lines)

    # Dividir por bloques de párrafos separados por líneas en blanco
    raw_blocks = [b.strip() for b in re.split(r'\n\s*\n', text) if b.strip()]
    cleaned_paragraphs = []

    for block in raw_blocks:
        b_lines = [l.strip() for l in block.splitlines() if l.strip()]
        if not b_lines:
            continue

        # Limpiar ruido residual de margen al inicio de líneas (ej: "eS: —No sé" -> "—No sé")
        cleaned_b_lines = []
        for l in b_lines:
            cl = re.sub(r'^[a-zA-Z]{1,2}[:;.,\-~«»|]+\s*(?=[—–-]\s*|\b[A-ZÁÉÍÓÚ])', '', l)
            cleaned_b_lines.append(cl)

        # Si el bloque parece una lista o índice (líneas con puntos suspensivos, números al final, números romanos o líneas cortas)
        has_toc_lines = any(re.search(r'[\.·•…\-_~]{2,}|\.{2,}\s*\d+|\b\d{1,4}$', l) for l in cleaned_b_lines)
        has_roman_or_num = any(re.match(r'^(?:[ivxlcdm]+|\d+)[\.\-\s]', l, re.IGNORECASE) for l in cleaned_b_lines)
        is_list_block = (len(cleaned_b_lines) >= 2 and sum(len(l) < 65 for l in cleaned_b_lines) >= len(cleaned_b_lines) * 0.75 and any(re.match(r'^[A-ZÁÉÍÓÚÑ]', l) for l in cleaned_b_lines))
        if (has_toc_lines or has_roman_or_num or is_list_block) and len(cleaned_b_lines) >= 2:
            for l in cleaned_b_lines:
                if l:
                    cleaned_paragraphs.append(l)
            continue

        # Si el bloque es una sola línea corta (posible título o encabezado), mantenerlo aislado
        if len(cleaned_b_lines) == 1:
            cleaned_paragraphs.append(cleaned_b_lines[0])
            continue

        # Unir líneas dentro del bloque aplicando de-hyphenation
        joined = []
        for l in cleaned_b_lines:
            if joined and re.search(r'[\w\u00C0-\u017F][-\u2010\u2013\u2014]$', joined[-1]):
                joined[-1] = re.sub(r'[-\u2010\u2013\u2014]$', '', joined[-1]) + l
            else:
                joined.append(l)

        para_text = ' '.join(joined)
        if para_text:
            cleaned_paragraphs.append(para_text)

    return '\n\n'.join(cleaned_paragraphs)

# =========================================================
# DIVISIÓN DE PÁGINAS DOBLES (DOUBLE-PAGE SPLIT)
# =========================================================
def split_double_page_if_needed(img: Image.Image, reading_direction: str = 'ltr') -> List[Image.Image]:
    """
    Si una imagen es más ancha que alta con ratio >= 1.25, es una página doble.
    Se divide en dos mitades (izquierda y derecha).
    - ltr (occidental): página 1 = izquierda, página 2 = derecha
    - rtl (manga): página 1 = derecha, página 2 = izquierda
    """
    w, h = img.size
    if w / max(1, h) >= 1.25:
        mid = w // 2
        left_box = (0, 0, mid, h)
        right_box = (mid, 0, w, h)
        left_img = img.crop(left_box)
        right_img = img.crop(right_box)

        if reading_direction.lower() == 'rtl':
            return [right_img, left_img]
        else:
            return [left_img, right_img]
    return [img]

# =========================================================
# GENERADORES EPUB (OPF, NAV, XHTML, CSS)
# =========================================================
MIMETYPE = "application/epub+zip"

CONTAINER_XML = """<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>"""

CSS_FXL = """
html, body {
  margin: 0;
  padding: 0;
  width: 100%;
  height: 100%;
  background-color: #000000;
}
.fxl-page {
  display: flex;
  justify-content: center;
  align-items: center;
  width: 100%;
  height: 100%;
}
img {
  max-width: 100%;
  max-height: 100%;
  object-fit: contain;
}
"""

CSS_REFLOWABLE = """
@page { margin: 1cm; }
html { background-color: #1e1e1e; }
body { margin: 0; padding: 5% 8%; font-family: "Segoe UI", sans-serif; font-size: 1.15em; line-height: 1.6; color: #e0e0e0; background-color: #1e1e1e; text-align: justify; }
h1, h2, h3 { color: #ffffff; text-align: center; margin-top: 1.5em; border-bottom: 1px solid #333; padding-bottom: 0.3em; }
p { text-indent: 1.5em; margin: 0.5em 0; }
strong { font-weight: bold; } em { font-style: italic; }
blockquote { margin: 1.5em 1em; padding: 0.8em 1.2em; border-left: 3px solid #4a90e2; background-color: rgba(255, 255, 255, 0.05); font-style: italic; }
.pensamiento-minuto { margin: 1.5em 0.5em; padding: 1em 1.2em; border-left: 4px solid #4a90e2; background-color: rgba(255, 255, 255, 0.06); border-radius: 4px; font-style: italic; }
.pensamiento-titulo { font-weight: bold; font-style: normal; text-transform: uppercase; font-size: 0.9em; letter-spacing: 1px; color: #4a90e2; margin-bottom: 0.5em; text-indent: 0 !important; }
.img-container { text-align: center; margin: 2em 0; }
.img-container img { max-width: 100%; height: auto; border-radius: 8px; }

/* Estilos de páginas preliminares (Front Matter) */
.portadilla { text-align: center; margin: 3em 1em; }
.portadilla-autor { font-size: 1.1em; letter-spacing: 2px; text-transform: uppercase; color: #a0a0a0; text-indent: 0 !important; margin-bottom: 2em; }
.portadilla-titulo { font-size: 2em; font-weight: bold; color: #ffffff; border: none; margin: 1em 0; text-indent: 0 !important; }
.portadilla-original { font-size: 1em; font-style: italic; color: #888888; text-indent: 0 !important; margin-bottom: 1.5em; }
.portadilla-subtitulo { font-size: 1.15em; font-style: italic; color: #cccccc; text-indent: 0 !important; margin-bottom: 1.5em; }
.portadilla-desc { font-size: 0.95em; color: #aaaaaa; text-indent: 0 !important; margin-bottom: 2.5em; }
.portadilla-editorial { font-size: 0.9em; letter-spacing: 1px; text-transform: uppercase; color: #777777; text-indent: 0 !important; margin-top: 3em; }

.pagina-legal { font-size: 0.82em; line-height: 1.45; color: #a0a0a0; margin: 2em 1em; text-align: left; }
.pagina-legal h1 { font-size: 1.1em; text-align: left; border: none; color: #cccccc; margin-bottom: 1.5em; }
.pagina-legal p { text-indent: 0 !important; margin: 0.4em 0; }

.dedicatoria-box { margin: 3em 1.5em; font-style: italic; text-align: justify; }
.dedicatoria-box h1 { font-style: normal; margin-bottom: 1.5em; }
.dedicatoria-firma { text-align: right; font-style: normal; font-weight: bold; margin-top: 2em; text-indent: 0 !important; color: #cccccc; }
"""

def generate_opf_fxl(title: str, uid: str, pages: List[dict],
                      width: int, height: int,
                      author: str = '', language: str = 'es',
                      reading_direction: str = 'ltr') -> str:
    """Genera content.opf para Fixed-Layout con soporte para cover y dirección de lectura (ltr/rtl)."""
    manifest_lines = [
        '    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
        '    <item id="css" href="estilos.css" media-type="text/css"/>'
    ]
    spine_lines = []

    for idx, p in enumerate(pages):
        manifest_lines.append(
            f'    <item id="{p["page_id"]}" href="{p["page_href"]}" media-type="application/xhtml+xml"/>'
        )
        img_href = p["img_href"]
        if img_href.lower().endswith('.png'):
            img_mtype = "image/png"
        elif img_href.lower().endswith('.webp'):
            img_mtype = "image/webp"
        else:
            img_mtype = "image/jpeg"

        cover_prop = ' properties="cover-image"' if idx == 0 else ''
        manifest_lines.append(
            f'    <item id="{p["img_id"]}" href="{img_href}" media-type="{img_mtype}"{cover_prop}/>'
        )
        spine_lines.append(f'    <itemref idref="{p["page_id"]}"/>')

    author_tag = f"\n    <dc:creator>{xml_escape(author)}</dc:creator>" if author else ""
    page_progression = 'page-progression-direction="rtl"' if reading_direction.lower() == 'rtl' else 'page-progression-direction="ltr"'

    return f"""<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="uid">{xml_escape(uid)}</dc:identifier>
    <dc:title>{xml_escape(title)}</dc:title>{author_tag}
    <dc:language>{xml_escape(language)}</dc:language>
    <meta property="dcterms:modified">2026-01-01T00:00:00Z</meta>
    <meta property="rendition:layout">pre-paginated</meta>
    <meta property="rendition:spread">auto</meta>
    <meta name="viewport" content="width={width}, height={height}"/>
    <meta name="cover" content="img_0001"/>
  </metadata>
  <manifest>
{chr(10).join(manifest_lines)}
  </manifest>
  <spine {page_progression}>
{chr(10).join(spine_lines)}
  </spine>
</package>"""

def generate_nav_fxl(pages: List[dict]) -> str:
    li_lines = [f'        <li><a href="{p["page_href"]}">{xml_escape(p["label"])}</a></li>' for p in pages]
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
<head><title>Navigation</title></head>
<body>
  <nav epub:type="toc" id="toc">
    <h1>Contents</h1>
    <ol>
{chr(10).join(li_lines)}
    </ol>
  </nav>
</body>
</html>"""

def generate_fxl_page_xhtml(img_filename: str, width: int, height: int) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml">
<head>
  <title>Page</title>
  <meta name="viewport" content="width={width}, height={height}"/>
  <link rel="stylesheet" type="text/css" href="estilos.css"/>
</head>
<body style="margin:0;padding:0;">
  <div class="fxl-page">
    <img src="images/{img_filename}" alt="page" style="width:100%;height:100%;"/>
  </div>
</body>
</html>"""

def generate_opf_reflowable(title: str, author: str, uid: str, manifest_items: List[str],
                             spine_items: List[str], language: str = 'es',
                             cover_id: Optional[str] = None) -> str:
    """Genera content.opf para EPUB reflowable (texto). Soporta portada opcional."""
    author_tag = f"<dc:creator>{xml_escape(author)}</dc:creator>" if author else ""
    cover_meta = f'<meta name="cover" content="{cover_id}"/>' if cover_id else ""
    modified_tag = '<meta property="dcterms:modified">2026-01-01T00:00:00Z</meta>'
    return (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
        f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f'<dc:identifier id="uid">{xml_escape(uid)}</dc:identifier>'
        f'<dc:title>{xml_escape(title)}</dc:title>'
        f'{author_tag}'
        f'<dc:language>{xml_escape(language)}</dc:language>'
        f'{modified_tag}'
        f'{cover_meta}'
        f'</metadata>'
        f'<manifest>{"".join(manifest_items)}</manifest>'
        f'<spine>{"".join(spine_items)}</spine>'
        f'</package>'
    )

def generate_nav_reflowable(title: str, chapters: List[dict]) -> str:
    lis = "".join([f'<li><a href="chapter_{i+1:03d}.xhtml">{xml_escape(ch["title"])}</a></li>' for i, ch in enumerate(chapters)])
    return f'<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE html><html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><head><title>Navigation</title></head><body><nav epub:type="toc" id="toc"><h1>{xml_escape(title)}</h1><ol>{lis}</ol></nav></body></html>'

def generate_chapter_xhtml(title: str, content_html: List[str]) -> str:
    body = "".join(content_html)
    # Si el cuerpo ya contiene su propia estructura de encabezado (ej. portadilla, legal o dedicatoria), no duplicar h1
    if body.strip().startswith(('<div class="portadilla"', '<div class="pagina-legal"', '<div class="dedicatoria-box"', '<h1')):
        header_h1 = ""
    else:
        header_h1 = f"<h1>{xml_escape(title)}</h1>"
    return f'<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE html><html xmlns="http://www.w3.org/1999/xhtml"><head><title>{xml_escape(title)}</title><link rel="stylesheet" type="text/css" href="estilos.css"/></head><body>{header_h1}{body}</body></html>'

def pack_epub(source_dir: Path, epub_path: Path):
    with zipfile.ZipFile(epub_path, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        mimetype_path = source_dir / 'mimetype'
        if mimetype_path.exists():
            zf.write(mimetype_path, 'mimetype', compress_type=zipfile.ZIP_STORED)

        for root, dirs, files in os.walk(source_dir):
            for fname in sorted(files):
                if fname == 'mimetype' and Path(root) == source_dir:
                    continue
                full = Path(root) / fname
                arcname = full.relative_to(source_dir).as_posix()
                zf.write(full, arcname)
