"""
PDFtoEPUB.py - Conversión inteligente de PDF a EPUB (Reflowable o Fixed-Layout).
Incluye:
 - Menú amigable completo TUI
 - Perfiles de dispositivo configurables
 - División de doble página (Double-page split) con lectura LTR / RTL
 - Registro explícito de Portada (cover-image)
 - Selector de carpetas gráfico (Tkinter) y de consola
 - Modo simulación (Dry-Run) y modo desatendido (CLI)
 - Detección de texto + OCR con Tesseract
 - Traslado seguro a ORIGINAL/
"""

import argparse
import collections
import concurrent.futures
import difflib
import io
import locale
import logging
import os
import re
import shutil
import statistics
import sys
import tempfile
import time
import unicodedata
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from xml.sax.saxutils import escape as xml_escape

if sys.stdout.encoding.lower() != 'utf-8':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

try:
    import numpy as np
    HAS_NUMPY = True
except ImportError:
    HAS_NUMPY = False

# Limitar subprocesos internos de OpenMP/Tesseract para que el multiprocessing por páginas sea óptimo
os.environ['OMP_THREAD_LIMIT'] = '1'

try:
    import pytesseract
    # Auto-detección de ruta de tesseract y tessdata en Windows
    if os.name == 'nt':
        default_tess_paths = [
            r'C:\Program Files\Tesseract-OCR\tesseract.exe',
            r'C:\Program Files (x86)\Tesseract-OCR\tesseract.exe',
            os.path.expandvars(r'%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe'),
        ]
        for p in default_tess_paths:
            if os.path.exists(p):
                pytesseract.pytesseract.tesseract_cmd = p
                break

        user_tessdata = os.path.expandvars(r'%LOCALAPPDATA%\Tesseract-OCR\tessdata')
        if os.path.exists(user_tessdata) and not os.environ.get('TESSDATA_PREFIX'):
            os.environ['TESSDATA_PREFIX'] = user_tessdata

    HAS_TESSERACT = True
except ImportError:
    HAS_TESSERACT = False

LANG_MAP_TESSERACT = {
    'es': 'spa', 'spa': 'spa', 'ca': 'cat', 'gl': 'glg',
    'en': 'eng', 'eng': 'eng',
    'fr': 'fra', 'fra': 'fra',
    'de': 'deu', 'deu': 'deu',
    'it': 'ita', 'por': 'por', 'pt': 'por',
}

try:
    import fitz  # PyMuPDF
    # Silenciar advertencias internas de bajo nivel de MuPDF sobre objetos xref rotos/faltantes en PDFs malformados
    if hasattr(fitz, 'TOOLS'):
        if hasattr(fitz.TOOLS, 'mupdf_display_errors'):
            fitz.TOOLS.mupdf_display_errors(False)
        if hasattr(fitz.TOOLS, 'mupdf_display_warnings'):
            fitz.TOOLS.mupdf_display_warnings(False)
except ImportError:
    print("Error: Install PyMuPDF → pip install PyMuPDF")
    sys.exit(1)

try:
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = 200_000_000
except ImportError:
    print("Error: Install Pillow → pip install Pillow")
    sys.exit(1)

from common import (
    DEVICE_PROFILES,
    clear_screen,
    print_banner,
    select_folder_dialog,
    input_path_with_fallback,
    split_double_page_if_needed,
    is_blank_or_black_page,
    deskew_image_if_needed,
    autocrop_margins,
    preprocess_image_for_ocr,
    repair_damaged_text_artifacts,
    clean_ocr_text_stream,
    generate_opf_fxl,
    generate_nav_fxl,
    generate_fxl_page_xhtml,
    generate_opf_reflowable,
    generate_nav_reflowable,
    generate_chapter_xhtml,
    pack_epub,
    MIMETYPE,
    CONTAINER_XML,
    CSS_FXL,
    CSS_REFLOWABLE,
)

# =========================================================
# LOGGER UNIFICADO
# =========================================================
BASE_DIR = Path(__file__).resolve().parent
LOG_PATH = BASE_DIR / 'PDFCBZtoEPUB.log'

logging.basicConfig(
    filename=str(LOG_PATH),
    level=logging.INFO,
    format='%(asctime)s | %(message)s',
    encoding='utf-8'
)

import builtins
original_print = builtins.print

def log_print(*args, **kwargs):
    text = " ".join(str(arg) for arg in args)
    if text and not text.startswith('='):
        clean_text = text.replace('\r', '').replace('\n', ' ').strip()
        if clean_text:
            if '[ERROR]' in clean_text or 'Error' in clean_text or '❌' in clean_text:
                logging.error(clean_text)
            else:
                logging.info(clean_text)
    original_print(*args, **kwargs)

builtins.print = log_print

# =========================================================
# LOCALIZACIÓN
# =========================================================
def get_ui_language():
    try:
        default_locale = locale.getlocale()[0]
        if default_locale and default_locale.lower().startswith('es'):
            return 'es'
    except Exception:
        pass
    return 'en'

TEXTS = {
    'es': {
        'PROMO_START': "PDFtoEPUB convierte tus archivos PDF (texto, escaneados u OCR) a EPUB navegable.",
        'PROMO_END': "Si el programa te ha sido útil invítame a un café en paypal.me/ossoney.",
        'CONTINUE_PROMPT': "\n¿Deseas continuar (S/N)?: ",
        'GOODBYE': "\nOperación cancelada. ¡Gracias por usar PDFtoEPUB!",
        'BANNER_MENU': "PDF TO EPUB - MENÚ PRINCIPAL",
        'BANNER_CONFIG': "PDF TO EPUB - CONFIGURACIÓN",
        'ACTIVE_FOLDER': "Carpeta activa: {}",
        'SIM_LABEL': " [SIMULACIÓN]",
        'ACTIONS_HEADER': "\nACCIONES DISPONIBLES{}:",
        'MENU_1': "Iniciar Conversión a EPUB",
        'MENU_2_ON': "Desactivar Modo Simulación (Dry-Run)",
        'MENU_2_OFF': "Activar Modo Simulación (Dry-Run)",
        'MENU_3': "Cambiar Carpeta",
        'MENU_4': "Incluir Subcarpetas: {}",
        'MENU_5': "Perfil Dispositivo (Imágenes): {}",
        'MENU_6': "Dividir Páginas Dobles: {}",
        'MENU_7': "Dirección Lectura: {}",
        'MENU_8': "Eliminar Páginas Vacías (B/N): {}",
        'MENU_9': "Permitir Aumento de Tamaño: {}",
        'MENU_0': "Salir",
        'SELECT_OPTION': "\nSelecciona una opción: ",
        'INVALID_PATH': "\nError: La ruta seleccionada no es válida.",
        'NO_FILES': "\nNo se encontraron archivos PDF en esta carpeta.",
        'FOUND_FILES': "\n[INFO] Se encontraron {} archivos PDFs. Arrancando motores...",
        'PROCESSING': "\n → Procesando: {}",
        'SKIP_EXISTS': " → [SKIP] Ya existe: {}",
        'SKIP_PROTECTED': " → [SKIP] PDF protegido: {}",
        'DETECTED_TEXT': "   📖 Detectado como PDF de TEXTO ({} caracteres/página)",
        'DETECTED_IMAGE': "   🖼️ Detectado como PDF de IMAGEN ({} caracteres/página)",
        'CHAPTER_FOUND': "   📑 {} capítulos detectados",
        'PAGES_FOUND': "   📄 {} páginas procesadas",
        'BLANK_PAGES_REMOVED': "   🗑️ {} páginas vacías eliminadas (en blanco/negro)",
        'TOC_NATIVE': "   📚 TOC nativo del PDF encontrado ({} entradas)",
        'TOC_HEURISTIC': "   🔍 Sin TOC nativo. Usando detección heurística",
        'PARALLEL_START': "🚀 Iniciando turbo-procesamiento paralelo ({} núcleos)...",
        'OCR_START': "   🔍 OCR: procesando {} páginas con Tesseract...",
        'OCR_VIABLE': "   🔍 OCR viable → convirtiendo a EPUB de texto",
        'OCR_LOW_QUALITY': "   🖼️ OCR: calidad insuficiente → usando modo imagen",
        'OCR_NOT_AVAIL': "   ℹ️ Instala pytesseract+Tesseract para activar OCR",
        'OCR_DONE': "   ✅ OCR completado: {} capítulos detectados",
        'SAVED_OK': " → [OK] Guardado: {} ({:.1f} MB)",
        'FILE_SIZE_CMP_SAVED': "   📊 Original: {:.2f} MB → EPUB: {:.2f} MB (Ahorro: -{:.1f}%)",
        'FILE_SIZE_CMP_INCREASE': "   📊 Original: {:.2f} MB → EPUB: {:.2f} MB (Aumento: +{:.1f}%)",
        'WARN_SIZE_INCREASE_BLOCKED': "   ⚠️ [ALERTA DE PESO] El EPUB ({:.2f} MB) es mayor que el original ({:.2f} MB).",
        'WARN_SIZE_ACTION_BLOCKED': "   🛑 Traslado a ORIGINAL/ cancelado ('Permitir Aumento: NO'). Original retenido.",
        'WARN_SIZE_ACTION_ALLOWED': "   ⚠️ [ALERTA DE PESO] El archivo aumentó ({:+.1f}%), pero se traslada por configuración.",
        'MOVED_OK': " → [OK] Original trasladado a: ORIGINAL/{}",
        'PROC_ERROR': " → [ERROR] Falló: {} → {}",
        'SUCCESS_ALL': "\n → [COMPLETADO] Conversión terminada.",
        'SUMMARY_TITLE': "RESUMEN DE CONVERSIÓN",
        'SUMMARY_COL_TYPE': "TIPO",
        'SUMMARY_COL_COUNT': "ARCH.",
        'SUMMARY_COL_ORIG': "ORIGINAL",
        'SUMMARY_COL_EPUB': "EPUB",
        'SUMMARY_COL_SAVED': "AHORRO",
        'SUMMARY_ROW_PDF': "PDFs",
        'SUMMARY_ROW_SKIP': "Saltados/Errores",
        'SUMMARY_ROW_BLOCKED': "Aumento bloqueado",
        'SUMMARY_ROW_MOVED': "Orig. trasladados",
        'FOLDER_INTRO': "Selecciona la carpeta donde guardas tus PDFs ('g' para diálogo gráfico):",
        'FOLDER_PROMPT': "Ruta ('g' para diálogo, Enter para usar la actual): ",
        'PRESS_ENTER': "\nPresiona ENTER para volver al menú...",
        'UNKNOWN_CMD': "Comando no reconocido. Presiona ENTER para continuar...",
        'EXIT_MSG': "\n¡Desconectando sistemas! Hasta luego.",
        'ON': 'SÍ',
        'OFF': 'NO',
        'LTR': 'Occidental (Izq. a Der.)',
        'RTL': 'Manga (Der. a Izq.)',
    },
    'en': {
        'PROMO_START': "PDFtoEPUB converts your PDF files (text, scanned or OCR) into navigable EPUBs.",
        'PROMO_END': "If the program was useful, buy me a coffee at paypal.me/ossoney.",
        'CONTINUE_PROMPT': "\nDo you want to continue (Y/N)?: ",
        'GOODBYE': "\nOperation cancelled. Thank you for using PDFtoEPUB!",
        'BANNER_MENU': "PDF TO EPUB - MAIN MENU",
        'BANNER_CONFIG': "PDF TO EPUB - CONFIGURATION",
        'ACTIVE_FOLDER': "Active folder: {}",
        'SIM_LABEL': " [SIMULATION]",
        'ACTIONS_HEADER': "\nAVAILABLE ACTIONS{}:",
        'MENU_1': "Start Conversion to EPUB",
        'MENU_2_ON': "Disable Simulation Mode (Dry-Run)",
        'MENU_2_OFF': "Enable Simulation Mode (Dry-Run)",
        'MENU_3': "Change Folder",
        'MENU_4': "Include Subfolders: {}",
        'MENU_5': "Device Profile (Images): {}",
        'MENU_6': "Split Double Pages: {}",
        'MENU_7': "Reading Direction: {}",
        'MENU_8': "Remove Blank Pages (B/W): {}",
        'MENU_9': "Allow Size Increase: {}",
        'MENU_0': "Exit",
        'SELECT_OPTION': "\nSelect an option: ",
        'INVALID_PATH': "\nError: The selected path is not valid.",
        'NO_FILES': "\nNo PDF files found in this folder.",
        'FOUND_FILES': "\n[INFO] Found {} PDF files. Starting engines...",
        'PROCESSING': "\n → Processing: {}",
        'SKIP_EXISTS': " → [SKIP] Already exists: {}",
        'SKIP_PROTECTED': " → [SKIP] Protected PDF: {}",
        'DETECTED_TEXT': "   📖 Detected as TEXT PDF ({} chars/page)",
        'DETECTED_IMAGE': "   🖼️ Detected as IMAGE PDF ({} chars/page)",
        'CHAPTER_FOUND': "   📑 {} chapters detected",
        'PAGES_FOUND': "   📄 {} pages processed",
        'BLANK_PAGES_REMOVED': "   🗑️ {} blank/black empty pages removed",
        'TOC_NATIVE': "   📚 Native PDF TOC found ({} entries)",
        'TOC_HEURISTIC': "   🔍 No native TOC. Using heuristic detection",
        'PARALLEL_START': "🚀 Starting parallel processing ({} cores)...",
        'OCR_START': "   🔍 OCR: processing {} pages with Tesseract...",
        'OCR_VIABLE': "   🔍 OCR viable → converting to text EPUB",
        'OCR_LOW_QUALITY': "   🖼️ OCR: insufficient quality → using image mode",
        'OCR_NOT_AVAIL': "   ℹ️ Install pytesseract+Tesseract for OCR",
        'OCR_DONE': "   ✅ OCR done: {} chapters detected",
        'SAVED_OK': " → [OK] Saved: {} ({:.1f} MB)",
        'FILE_SIZE_CMP_SAVED': "   📊 Original: {:.2f} MB → EPUB: {:.2f} MB (Saved: -{:.1f}%)",
        'FILE_SIZE_CMP_INCREASE': "   📊 Original: {:.2f} MB → EPUB: {:.2f} MB (Increase: +{:.1f}%)",
        'WARN_SIZE_INCREASE_BLOCKED': "   ⚠️ [SIZE ALERT] EPUB ({:.2f} MB) is larger than original ({:.2f} MB).",
        'WARN_SIZE_ACTION_BLOCKED': "   🛑 Move to ORIGINAL/ canceled ('Allow Increase: NO'). Original kept.",
        'WARN_SIZE_ACTION_ALLOWED': "   ⚠️ [SIZE ALERT] File increased ({:+.1f}%), moved due to configuration.",
        'MOVED_OK': " → [OK] Original moved to: ORIGINAL/{}",
        'PROC_ERROR': " → [ERROR] Failed: {} → {}",
        'SUCCESS_ALL': "\n → [COMPLETE] Conversion finished.",
        'SUMMARY_TITLE': "CONVERSION SUMMARY",
        'SUMMARY_COL_TYPE': "TYPE",
        'SUMMARY_COL_COUNT': "FILES",
        'SUMMARY_COL_ORIG': "ORIGINAL",
        'SUMMARY_COL_EPUB': "EPUB",
        'SUMMARY_COL_SAVED': "SAVED",
        'SUMMARY_ROW_PDF': "PDFs",
        'SUMMARY_ROW_SKIP': "Skipped/Errors",
        'SUMMARY_ROW_BLOCKED': "Increase blocked",
        'SUMMARY_ROW_MOVED': "Orig. moved",
        'FOLDER_INTRO': "Select the folder where your PDFs are stored ('g' for GUI dialog):",
        'FOLDER_PROMPT': "Folder path ('g' for GUI dialog, Enter for current): ",
        'PRESS_ENTER': "\nPress ENTER to return to menu...",
        'UNKNOWN_CMD': "Unrecognized command. Press ENTER to continue...",
        'EXIT_MSG': "\nShutting down systems! Goodbye.",
        'ON': 'YES',
        'OFF': 'NO',
        'LTR': 'Western (Left-to-Right)',
        'RTL': 'Manga (Right-to-Left)',
    }
}

# =========================================================
# DETECCIÓN DE CONTENIDO Y ESTRUCTURA
# =========================================================
def detect_pdf_type(doc: fitz.Document):
    total_chars, has_full_page_images = 0, 0
    pages_to_check = min(len(doc), 10)
    for i in range(pages_to_check):
        page = doc.load_page(i)
        total_chars += len(page.get_text("text").strip())
        img_info = page.get_image_info()
        if img_info and any(img['width'] > 500 and img['height'] > 700 for img in img_info):
            has_full_page_images += 1
    avg_chars = total_chars / max(1, pages_to_check)
    if avg_chars > 300 and has_full_page_images < (pages_to_check * 0.7):
        return 'text', int(avg_chars)
    return 'image', int(avg_chars)

def _pdf_lang_to_tesseract(pdf_lang: str) -> str:
    if not pdf_lang: return 'spa'
    code = pdf_lang.strip().lower()[:3]
    return LANG_MAP_TESSERACT.get(code, LANG_MAP_TESSERACT.get(code[:2], 'spa'))

def _get_body_font_size(doc: fitz.Document) -> float:
    font_sizes = []
    # Muestrear páginas del cuerpo central (páginas 5 a 20) para evitar páginas legales o índices
    start = min(5, len(doc) // 4)
    end = min(start + 15, len(doc))
    for page_num in range(start, end):
        page = doc.load_page(page_num)
        blocks = page.get_text("dict", flags=fitz.TEXT_DEHYPHENATE).get("blocks", [])
        for b in blocks:
            if b.get("type") == 0:
                for line in b.get("lines", []):
                    for span in line.get("spans", []):
                        if len(span.get("text", "").strip()) > 3:
                            font_sizes.append(round(span.get("size", 12), 1))
    return statistics.mode(font_sizes) if font_sizes else 11.0

def _clean_page_raw_blocks(page: fitz.Page) -> List[Tuple]:
    """
    Obtiene los bloques de texto de una página descartando duplicados producidos
    por fuentes con efecto sombra o simulación de negrita mediante doble trazado offset.
    """
    try:
        d = page.get_text("dict")
        spans = [s for b in d.get("blocks", []) if "lines" in b for l in b["lines"] for s in l.get("spans", [])]
        if not spans:
            return [b for b in page.get_text("blocks") if b[6] == 0]

        dup_count = 0
        for i in range(len(spans)):
            s1 = spans[i]
            t1 = s1.get("text", "")
            bb1 = s1.get("bbox", (0,0,0,0))
            for j in range(max(0, i - 6), i):
                s2 = spans[j]
                if s2.get("text", "") == t1 and abs(s2.get("bbox", (0,0,0,0))[0] - bb1[0]) < 3.5 and abs(s2.get("bbox", (0,0,0,0))[1] - bb1[1]) < 3.5:
                    dup_count += 1
                    break

        if dup_count < 3:
            return [b for b in page.get_text("blocks") if b[6] == 0]

        rebuilt_blocks = []
        for b_idx, b in enumerate(d.get("blocks", [])):
            if b.get("type", 0) != 0:
                continue
            b_spans = [s for l in b.get("lines", []) for s in l.get("spans", [])]
            kept = []
            for i, s1 in enumerate(b_spans):
                is_dup = False
                t1 = s1.get("text", "")
                bb1 = s1.get("bbox", (0,0,0,0))
                for j in range(max(0, i - 6), i):
                    s2 = b_spans[j]
                    if s2.get("text", "") == t1 and abs(s2.get("bbox", (0,0,0,0))[0] - bb1[0]) < 3.5 and abs(s2.get("bbox", (0,0,0,0))[1] - bb1[1]) < 3.5:
                        is_dup = True
                        break
                if not is_dup:
                    kept.append(s1)

            lines = []
            cur_y = None
            cur_line = []
            for s in sorted(kept, key=lambda s: (round(s["bbox"][1] / 4) * 4, s["bbox"][0])):
                y = round(s["bbox"][1] / 4) * 4
                if cur_y is None or y != cur_y:
                    if cur_line:
                        lines.append("".join(cur_line).strip())
                    cur_line = [s["text"]]
                    cur_y = y
                else:
                    cur_line.append(s["text"])
            if cur_line:
                lines.append("".join(cur_line).strip())

            block_text = "\n".join(lines)
            if block_text.strip():
                bbox = b.get("bbox", (0,0,0,0))
                rebuilt_blocks.append((bbox[0], bbox[1], bbox[2], bbox[3], block_text, b_idx, 0))
        return rebuilt_blocks if rebuilt_blocks else [b for b in page.get_text("blocks") if b[6] == 0]
    except Exception:
        return [b for b in page.get_text("blocks") if b[6] == 0]

def _detect_recurring_headers_and_footers(doc: fitz.Document) -> Set[str]:
    """
    Escanea una muestra representativa del documento para descubrir automáticamente
    encabezados y pies de página recurrentes (URLs publicitarias, títulos de libro, marcas de agua).
    """
    npages = len(doc)
    if npages == 0:
        return set()
    sample_pages = range(min(40, npages))
    if npages > 40:
        sample_pages = list(range(min(15, npages))) + list(range(max(0, npages // 2 - 10), min(npages, npages // 2 + 10))) + list(range(max(0, npages - 15), npages))

    patterns = collections.Counter()
    for pno in sample_pages:
        page = doc[pno]
        h = page.rect.height
        for b in page.get_text('blocks'):
            if b[6] != 0:
                continue
            y0, y1, txt = b[1], b[3], b[4].strip()
            if not txt:
                continue
            # Solo en zona superior (header) o inferior (footer)
            if y1 < h * 0.15 or y0 > h * 0.82:
                norm = re.sub(r'\s+', ' ', txt)
                masked = re.sub(r'\b\d+\b', '#', norm).strip()
                patterns[masked] += 1

    recurring = set()
    thresh = max(3, len(sample_pages) * 0.15)
    for pat, count in patterns.items():
        if count >= thresh and len(pat) > 3:
            recurring.add(pat)
    return recurring

def _extract_clean_page_paragraphs(page: fitz.Page, book_title: str = "", recurring_patterns: Optional[Set[str]] = None) -> List[str]:
    """
    Extrae párrafos de texto limpios de una página de PDF:
    - Soporta páginas apaisadas de doble página (reordenando columnas izquierda -> derecha)
    - Ordena cajas de texto para procesar letras capitulares (drop caps) en su posición natural
    - Reensambla líneas/bloques rotos en párrafos continuos
    - Descarta encabezados repetidos y números de página
    - Aplica de-hyphenation eliminando guiones de final de línea
    - Repara caracteres corruptos (\ufffd) con repair_damaged_text_artifacts
    """
    h = page.rect.height
    w = page.rect.width
    core_title = re.split(r'\s*[-–—(]\s*', book_title)[0].strip() if book_title else ""
    norm_title = re.sub(r'\W+', '', core_title.lower()) if core_title else ""
    is_wide = (w / max(1, h)) >= 1.15

    raw_blocks = _clean_page_raw_blocks(page)

    # Pre-procesar bloques para resolver letras capitulares embebidas o adyacentes
    norm_blocks = []
    for b in raw_blocks:
        x0, y0, x1, y1, text, b_no, b_type = b
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        if not lines:
            continue
        # Detección de capitular al final del bloque (ej: texto que empieza en minúscula y su letra inicial está al final)
        if len(lines) > 1 and len(lines[-1]) == 1 and lines[-1].isalpha() and lines[0] and lines[0][0].islower():
            drop = lines.pop()
            fixed_text = f"{drop} {lines[0]}\n" if drop.upper() == 'A' and lines[0].lower().startswith(('dos', 'los', 'ti')) else f"{drop}{lines[0]}\n"
            fixed_text += '\n'.join(lines[1:])
            norm_blocks.append((x0, y0, x1, y1, fixed_text, b_no, b_type))
        elif len(lines) == 1 and len(lines[0]) <= 2 and lines[0].isalpha():
            # Capitular suelta en bloque independiente: adelantar ligeramente su prioridad vertical
            norm_blocks.append((x0, y0 - 5.0, x1, y1, text, b_no, b_type))
        else:
            norm_blocks.append(b)

    if is_wide:
        mid_x = w * 0.5
        col1 = [b for b in norm_blocks if b[2] <= mid_x + 30]
        col2 = [b for b in norm_blocks if b[0] >= mid_x - 30]
        col1.sort(key=lambda b: (round(b[1] / 15) * 15, b[0]))
        col2.sort(key=lambda b: (round(b[1] / 15) * 15, b[0]))
        columns = [col1, col2]
    else:
        norm_blocks.sort(key=lambda b: (round(b[1] / 15) * 15, b[0]))
        columns = [norm_blocks]

    clean_paras = []

    for col in columns:
        col_paras = []
        heading_flags = []
        for b in col:
            x0, y0, x1, y1, text, block_no, block_type = b
            raw_text = text.strip()
            if not raw_text:
                continue

            # Descartar marcas de agua o enlaces publicitarios aislados en cualquier parte de la página
            t_url_clean = re.sub(r'\s+', '', raw_text)
            if re.match(r'^(?:https?://|www\.)[a-zA-Z0-9\.\-]+(?:\.[a-zA-Z]{2,})+(?:/\S*)?$', t_url_clean, re.I):
                continue
            if len(raw_text) < 70 and any(k in raw_text.lower() for k in ['rinconmedico', 'diosestinta', 'amorporinternet', 'decidatriunfar', 'comunicacioneficaz']):
                continue

            # Filtrar bloques que coincidan con encabezados o pies recurrentes detectados
            norm_b = re.sub(r'\s+', ' ', raw_text)
            norm_masked = re.sub(r'\b\d+\b', '#', norm_b).strip()
            if recurring_patterns and norm_masked in recurring_patterns:
                continue

            # Descartar encabezados superiores (título repetido, número de página, mención de capítulo o muy corto arriba)
            if y1 < h * 0.12:
                norm_b_strip = re.sub(r'\W+', '', raw_text.lower())
                is_ch_header = bool(re.search(r'cap[ií]tulo\s*\d+', raw_text, re.IGNORECASE))
                if raw_text.isdigit() or (norm_title and norm_b_strip in norm_title) or is_ch_header or (len(raw_text) < 55 and not raw_text.endswith(('.', ':', ';'))):
                    continue

            # Descartar número de página o pie inferior (incluyendo pies publicitarios con URL/web o número de pág)
            if y0 > h * 0.88 or y1 > h * 0.93:
                # Comprobar si es número simple o 'Página X'
                if raw_text.isdigit() or re.match(r'^(p[aá]g(?:ina)?\.?\s*\d+|\d+\s*[-/|]\s*\d+|[ivxlcdm]+)$', raw_text, re.IGNORECASE) or len(raw_text) < 6:
                    continue
                # Comprobar si contiene enlaces web o publicidad al pie (incluso con caracteres espaciados: w w w . o . i n f o)
                t_compact = re.sub(r'\s*\.\s*', '.', raw_text)
                t_compact = re.sub(r'(\b\w)\s+(?=\w\b)', r'\1', t_compact)
                if re.search(r'(?:www\.|https?://|\w+\.(?:com|org|net|info|es|io|edu|gov))\b', t_compact, re.IGNORECASE):
                    continue
                if re.search(r'(?:p[aá]g(?:ina)?\.?\s*\d+|\b\d+\s*$)', raw_text, re.IGNORECASE) and len(raw_text) < 120:
                    continue

            # Procesar líneas dentro del bloque con de-hyphenation interno
            lines = [l.strip() for l in raw_text.splitlines() if l.strip()]
            if not lines:
                continue

            joined = []
            for l in lines:
                if joined and re.search(r'[\w\u00C0-\u017F][-\u2010\u2013\u2014]$', joined[-1]):
                    joined[-1] = re.sub(r'[-\u2010\u2013\u2014]$', '', joined[-1]) + l
                else:
                    joined.append(l)

            block_text = ' '.join(joined)
            block_text = repair_damaged_text_artifacts(block_text)
            if not block_text:
                continue

            # Letra capitular suelta (ej. "U", "Q", "L")
            if len(block_text) <= 2 and block_text.isalpha():
                col_paras.append(block_text)
                heading_flags.append(False)
                continue
            if col_paras and len(col_paras[-1]) <= 2 and col_paras[-1].isalpha():
                drop_cap = col_paras.pop()
                heading_flags.pop()
                if drop_cap.upper() == 'A' and block_text.lower().startswith(('dos', 'los', 'ti')):
                    block_text = f"{drop_cap} {block_text}"
                else:
                    block_text = f"{drop_cap}{block_text}"

            is_heading_kw = (block_text.lower().startswith(('capítulo', 'capitulo', 'parte', 'introducción', 'prólogo')) or 
                             (len(block_text) < 40 and not block_text.endswith(('.', ':', ';', '!', '?'))))
            prev_is_heading = heading_flags[-1] if heading_flags else False

            # Reensamblado inteligente con el párrafo anterior si este bloque es una línea cortada (y ninguno es título)
            if col_paras and not prev_is_heading and not is_heading_kw and not col_paras[-1].startswith('__IMG__'):
                prev = col_paras[-1]
                if re.search(r'[\w\u00C0-\u017F][-\u2010\u2013\u2014]$', prev):
                    col_paras[-1] = re.sub(r'[-\u2010\u2013\u2014]$', '', prev) + block_text
                    continue
                elif not prev.endswith(('.', '?', '!', ':', ';', '»', '”', '"')):
                    col_paras[-1] = prev + " " + block_text
                    continue

            col_paras.append(block_text)
            heading_flags.append(is_heading_kw)

        # Conectar flujo entre columnas de la misma página apaisada si la oración continúa
        if clean_paras and col_paras:
            last_p = clean_paras[-1]
            first_p = col_paras[0]
            if not last_p.startswith('__IMG__'):
                if re.search(r'[\w\u00C0-\u017F][-\u2010\u2013\u2014]$', last_p):
                    clean_paras[-1] = re.sub(r'[-\u2010\u2013\u2014]$', '', last_p) + first_p
                    col_paras = col_paras[1:]
                elif not last_p.endswith(('.', '?', '!', ':', ';', '»', '”', '"')):
                    if first_p and (first_p[0].islower() or first_p.startswith((',', ';')) or not first_p[0].isupper()):
                        clean_paras[-1] = f"{last_p} {first_p}"
                        col_paras = col_paras[1:]

        clean_paras.extend(col_paras)

    return clean_paras

def _extract_page_images(doc: fitz.Document, page_num: int, images_dir: Optional[Path]) -> List[str]:
    """Extrae imágenes efectivamente colocadas en la página (omite imágenes no visibles, de fondo o iconos)."""
    if not images_dir:
        return []
    saved_hrefs = []
    try:
        page = doc.load_page(page_num)
        page_rect = page.rect
        page_txt_len = len(page.get_text("text").strip())
        blocks = page.get_text("dict").get("blocks", [])
        
        idx = 0
        for b in blocks:
            if b.get("type") != 1:  # 1 = bloque de imagen efectivamente colocado en la página
                continue
            width = b.get("width", 0)
            height = b.get("height", 0)
            # Omitir imágenes decorativas diminutas (< 100px)
            if width < 100 or height < 100:
                continue
            
            bbox = fitz.Rect(b.get("bbox", (0, 0, 0, 0)))
            # Omitir imágenes que ocupan toda la página cuando ya hay texto (fondos de página escaneada)
            if abs(bbox.width - page_rect.width) < 15 and abs(bbox.height - page_rect.height) < 15:
                if page_txt_len > 80:
                    continue
            
            img_data = b.get("image")
            if not img_data:
                continue
                
            idx += 1
            fname = f"img_p{page_num+1}_{idx}.jpg"
            img_path = images_dir / fname
            try:
                from PIL import Image as PILImage
                im = PILImage.open(io.BytesIO(img_data)).convert('RGB')
                max_dim = 1200
                if im.width > max_dim or im.height > max_dim:
                    im.thumbnail((max_dim, max_dim), PILImage.Resampling.LANCZOS)
                im.save(img_path, 'JPEG', quality=80, optimize=True)
                saved_hrefs.append(f"images/{fname}")
            except Exception:
                pass
    except Exception:
        pass
    return saved_hrefs

def _extract_printed_toc_items(doc: fitz.Document) -> Tuple[List[List], Set[int]]:
    """
    Detecta y extrae la Tabla de Contenidos impresa en las primeras páginas del PDF.
    Retorna la lista de capítulos [ [nivel, titulo, pagina_doc_1based], ... ] y las páginas del índice impreso.
    """
    TOC_HEADER_RE = re.compile(
        r'^\s*(?:CONTENIDO|C\s*O\s*N\s*T\s*E\s*N\s*I\s*D\s*O|TABLA\s+DE\s+CONTENIDOS?|[IÍ\ufffd]\s*N\s*D\s*I\s*C\s*E(?:\s+GENERAL|\s+DE\s+CONTENIDOS?)?|TABLA\s+DE\s+MATERIAS?)\b',
        re.IGNORECASE
    )

    SPANISH_WORD_NUMS = {
        'uno': 1, 'dos': 2, 'tres': 3, 'cuatro': 4, 'cinco': 5,
        'seis': 6, 'siete': 7, 'ocho': 8, 'nueve': 9, 'diez': 10,
        'once': 11, 'doce': 12, 'trece': 13, 'catorce': 14, 'quince': 15,
        'dieciseis': 16, 'diecisiete': 17, 'dieciocho': 18, 'diecinueve': 19, 'veinte': 20,
        'i': 1, 'ii': 2, 'iii': 3, 'iv': 4, 'v': 5, 'vi': 6, 'vii': 7, 'viii': 8, 'ix': 9, 'x': 10
    }
    ROMAN_PAGE_NUMS = {
        'i': 1, 'ii': 2, 'iii': 3, 'iv': 4, 'v': 5, 'vi': 6, 'vii': 7, 'viii': 8, 'ix': 9, 'x': 10,
        'xi': 11, 'xii': 12, 'xiii': 13, 'xiv': 14, 'xv': 15, 'xvi': 16, 'xvii': 17, 'xviii': 18, 'xix': 19, 'xx': 20
    }

    toc_pages = []
    for pno in range(min(15, len(doc))):
        p_blocks = _clean_page_raw_blocks(doc[pno])
        txt = '\n'.join(b[4] for b in p_blocks)
        lines = [repair_damaged_text_artifacts(l.strip()) for l in txt.splitlines() if l.strip()]
        is_toc_header = any(TOC_HEADER_RE.search(l) for l in lines)
        dot_or_page_count = sum(1 for l in lines if re.search(r'[\.·•…\-_~o]{2,}\s*\d+|\b\d{1,3}$', l))
        if is_toc_header or (pno <= 8 and dot_or_page_count >= 3):
            toc_pages.append(pno)
            # Escanear páginas consecutivas que continúen el índice
            curr = pno + 1
            while curr < min(pno + 6, len(doc)):
                next_blocks = _clean_page_raw_blocks(doc[curr])
                txt_next = '\n'.join(b[4] for b in next_blocks)
                lines_next = [l.strip() for l in txt_next.splitlines() if l.strip()]
                digits_count = sum(1 for l in lines_next if l[-1:].isdigit() or re.search(r'\b\d{1,3}\b$', l))
                if digits_count >= 4 or any(re.search(r'[\.·•…\-_~o]{2,}\s*\d+', l) for l in lines_next):
                    toc_pages.append(curr)
                    curr += 1
                else:
                    break
            break

    if not toc_pages:
        return [], set()

    # Pre-comprobar si hay marcadores rotos (ERROR! BOOKMARK NOT DEFINED) en las páginas de índice
    has_broken_bookmarks = False
    for pno in toc_pages:
        if 'BOOKMARK NOT DEFINED' in doc[pno].get_text('text'):
            has_broken_bookmarks = True
            break

    raw_lines = []
    for pno in toc_pages:
        p_blocks = _clean_page_raw_blocks(doc[pno])
        txt = '\n'.join(b[4] for b in p_blocks)
        raw_lines.extend(txt.splitlines())

    entries = []
    cur_text = []

    def flush_cur(pg=None):
        nonlocal cur_text
        if cur_text:
            t = ' '.join(cur_text).strip()
            t = re.sub(r'[\.\s\u2026]+$', '', t).strip()
            if t and len(t) > 2 and not any(k in t.lower() for k in ['recuperar-a--tu-pareja', 'derechos de réplica', 'pr6487021']):
                entries.append((t, pg))
            cur_text = []

    for raw in raw_lines:
        l = repair_damaged_text_artifacts(raw.strip())
        if not l or any(TOC_HEADER_RE.match(part) for part in [l]):
            continue
        # Descartar cabeceras, pies de página o publicidad común en índices
        if any(h in l.lower() for h in ['recuperar-a--tu-pareja', 'derechos de réplica', 'pr6487021', 'cllese', 'cállese']):
            continue
        if re.match(r'^\d+\s*/\s*\d+$', l):
            continue
        if l.isdigit() and int(l) <= 15 and len(cur_text) == 0:
            continue
        # Limpieza de artefactos OCR comunes en numeración (ej: 'lo ' -> '1. ', '1o ' -> '1. ', 'l. ' -> '1. ')
        l = re.sub(r'^[lI1][o°º\.]\s*', '1. ', l)
        l = re.sub(r'ERROR!\s*BOOKMARK\s*NOT\s*DEFINED\.?', '', l, flags=re.I).strip()
        # Unir números separados por espacios (ej: '1 9' -> '19', '1 5 7' -> '157')
        l = re.sub(r'(?<=\d)\s+(?=\d)', '', l)
        if not l:
            continue

        # Líneas de sólo relleno de puntos o guiones
        if re.match(r'^[\.\s\-\u2026_~:]+$', l):
            continue

        # Puntos seguidos de número al final (ej: '................... 1' o ':... ix' o '...... 29')
        m_dots_num = re.match(r'^[\.\s\-\u2026_~:]+(\d+|[ivxlcdm]+)$', l, re.I)
        if m_dots_num:
            val_str = m_dots_num.group(1).lower()
            val_num = int(val_str) if val_str.isdigit() else ROMAN_PAGE_NUMS.get(val_str)
            if val_num is not None:
                flush_cur(val_num)
                continue

        # Si la línea es sólo un número romano de página (ej: 'v', 'ix', 'xiii')
        if l.lower() in ROMAN_PAGE_NUMS and cur_text:
            flush_cur(ROMAN_PAGE_NUMS[l.lower()])
            continue

        # Si inicia nuevo capítulo o sección principal
        if re.match(r'^(?:CAP[IÍ]TULO\s+[IVXLCDM\d]+|PARTE\s+[IVXLCDM\d]+|(?:PRIMERA|SEGUNDA|TERCERA|CUARTA)\s+PARTE|\d+[\.\-\s]+[A-ZÁÉÍÓÚÑ]|PR[OÓ]LOGO|INTRODUCCI[OÓ]N|PREFACIO|EP[IÍ]LOGO|AP[EÉ]NDICE|ACERCA\s+DE|AGRADECIMIENTOS|SOBRE)', l, re.I):
            flush_cur()
            cur_text.append(l)
            continue

        # Detectar múltiples entradas concatenadas en una sola línea (ej: 'Prefacio .... 8  ¿Quién es...? .... 10')
        parts = re.findall(r'(?:^|[\.\s\u2026]+)(.*?)(?:[\.\s\u2026]{2,}|\s{2,})(\d+)', l)
        if parts and len(parts) >= 2:
            flush_cur()
            for p_title, p_pg in parts:
                p_title = p_title.strip()
                if p_title and len(p_title) > 2:
                    entries.append((p_title, int(p_pg)))
            continue

        m = re.match(r'^(.*?)[\s\.\-\u2026]+(\d+)$', l)
        if m and len(m.group(1).strip()) > 2:
            if cur_text and any(re.match(r'^CAP[IÍ]TULO\s+[IVXLCDM\d]+', x, re.I) for x in cur_text):
                flush_cur()
            cur_text.append(m.group(1).strip())
            flush_cur(int(m.group(2)))
        elif l.isdigit():
            flush_cur(int(l))
        else:
            cur_text.append(l)

    flush_cur()
    numbered_entries = [e for e in entries if e[1] is not None]

    # --- Caso A: Índice impreso sin números de página o con marcadores rotos ---
    if (has_broken_bookmarks or len(numbered_entries) < 3) and toc_pages:
        # Búsqueda secuencial hacia adelante en el PDF
        cand_titles = []
        for raw in raw_lines:
            l = repair_damaged_text_artifacts(raw.strip())
            if not l or any(TOC_HEADER_RE.match(part) for part in [l]):
                continue
            if len(l) > 100 or any(k in l.lower() for k in ['editorial', 'copyright', 'derechos', 'isbn', 'sin título', 'sin titulo']):
                continue
            if l.isdigit() and int(l) <= 15:
                continue
            l = re.sub(r'ERROR!\s*BOOKMARK\s*NOT\s*DEFINED\.?', '', l, flags=re.I).strip()
            l = re.sub(r'[\.\s\-_]+\d+$', '', l)
            l = re.sub(r'[\.\s\u2026]+$', '', l).strip()
            if not l or len(l) < 3:
                continue
            # Conectar subtítulos que fueron partidos en varias líneas en el índice
            if cand_titles and not l.startswith(('Capítulo', 'Capitulo', 'Parte', 'Dedicatoria', 'Introducción', 'Introduccion', 'Epílogo', 'DrGlover', 'Datos', 'ROMANCE', 'CUÍDESE', '¿', 'APROVECHANDO', '500', 'GUÍA', 'POSICIONES')):
                cand_titles[-1] += ' ' + l
            else:
                cand_titles.append(l)

        if len(cand_titles) >= 4:
            matched_items = []
            search_from = max(toc_pages) + 1
            for raw_title in cand_titles:
                m_cap = re.match(r'^(?:cap[ií]tulo|parte)\s+(\w+)(?:[\s:\.\-]+(.*))?$', raw_title, re.I)
                cand_heading_regexes = []
                cand_keywords = []

                if m_cap:
                    word_num = m_cap.group(1).lower()
                    rest = (m_cap.group(2) or '').strip()
                    num_val = SPANISH_WORD_NUMS.get(word_num)
                    num_pattern = f'(?:{word_num}|{num_val})' if num_val else word_num
                    cand_heading_regexes.append(rf'^\s*(?:cap[ií]tulo|capitulo|parte)\s+{num_pattern}\b')
                    if rest:
                        cand_keywords.extend([w for w in re.sub(r'[^\w\s]', ' ', rest.lower()).split() if len(w) >= 3])
                else:
                    t_esc = re.escape(raw_title.strip())
                    cand_heading_regexes.append(rf'^\s*{t_esc}\b')
                    cand_keywords.extend([w for w in re.sub(r'[^\w\s]', ' ', raw_title.lower()).split() if len(w) >= 3])

                found_page = None
                for pno in range(search_from, len(doc)):
                    p_txt = doc[pno].get_text("text")
                    p_lines = [l.strip() for l in p_txt.splitlines() if l.strip()]
                    # 1. Comprobación de encabezado en las primeras líneas de la página
                    matched_h = False
                    for pl in p_lines[:8]:
                        for reg in cand_heading_regexes:
                            if re.search(reg, pl, re.I):
                                matched_h = True
                                break
                        if matched_h:
                            break
                    # 2. Si no es un capítulo numerado, comprobar presencia de palabras clave del título
                    if not matched_h and not m_cap and cand_keywords:
                        p_norm = re.sub(r'[^\w\s]', ' ', p_txt.lower())
                        if all(w in p_norm for w in cand_keywords[:4]):
                            matched_h = True

                    if matched_h:
                        found_page = pno + 1
                        search_from = pno + 1
                        break

                if found_page:
                    clean_entry_title = re.sub(r'ERROR!\s*BOOKMARK\s*NOT\s*DEFINED\.?', '', raw_title, flags=re.I)
                    clean_entry_title = re.sub(r'[\.\s\-_]+\d+$', '', clean_entry_title)
                    clean_entry_title = re.sub(r'[\.\s\u2026]+$', '', clean_entry_title).strip()
                    matched_items.append([1, clean_entry_title, found_page])

            if len(matched_items) >= 4:
                return matched_items, set(toc_pages)

    if len(numbered_entries) < 3:
        return [], set(toc_pages)

    # --- Caso B: Índice impreso con números de página ---
    # Calcular desfase entre números impresos en el libro y páginas reales del documento
    offsets = []
    for idx in range(min(toc_pages) + 1, min(min(toc_pages) + 30, len(doc))):
        p = doc[idx]
        h = p.rect.height
        for b in p.get_text("dict").get("blocks", []):
            bbox = b.get("bbox", (0,0,0,0))
            if bbox[3] < h * 0.12 or bbox[1] > h * 0.88:
                txt = ''.join(s.get("text", "") for l in b.get("lines", []) for s in l.get("spans", [])).strip()
                for num_str in re.findall(r'\b\d{1,3}\b', txt):
                    offsets.append(int(num_str) - (idx + 1))

    mode_offset = collections.Counter(offsets).most_common(1)[0][0] if offsets else 0

    toc_list = []
    for title, printed_page in entries:
        if printed_page is not None:
            doc_page_1based = printed_page - mode_offset
            if 1 <= doc_page_1based <= len(doc):
                # Descartar si coincide con páginas de índice
                if (doc_page_1based - 1) in toc_pages:
                    continue
                toc_list.append([1, title, doc_page_1based])
        else:
            # Entrada sin número directo (ej: 'CAPITULO I: ...') buscar página de la portadilla o usar la siguiente
            cand_pno = None
            m_cap = re.match(r'^(?:cap[ií]tulo|parte)\s+(\w+)', title, re.I)
            if m_cap:
                ch_tag = m_cap.group(0).lower()
                for pno in range(max(toc_pages) + 1, len(doc)):
                    p_lines = [l.strip().lower() for l in doc[pno].get_text("text").splitlines() if l.strip()]
                    if any(l.startswith(ch_tag) for l in p_lines[:8]):
                        cand_pno = pno + 1
                        break
            if cand_pno and 1 <= cand_pno <= len(doc):
                toc_list.append([1, title, cand_pno])

    toc_list.sort(key=lambda x: x[2])
    return toc_list, set(toc_pages)

def detect_chapters_from_pdf(doc: fitz.Document, T: dict, pdf_path_str: str, images_dir: Optional[Path] = None) -> List[Dict]:
    raw_toc = doc.get_toc()
    # Limpiar posibles caracteres surrogate o corrompidos en el TOC nativo
    toc = []
    for item in raw_toc:
        try:
            lvl, t_str, pg = item[0], item[1], item[2]
            clean_t_str = t_str.encode('utf-8', errors='ignore').decode('utf-8', errors='ignore')
            toc.append([lvl, clean_t_str, pg])
        except Exception:
            toc.append(item)

    meta = doc.metadata or {}
    raw_title = meta.get('title') or Path(pdf_path_str).stem
    book_title = raw_title.encode('utf-8', errors='ignore').decode('utf-8', errors='ignore')
    recurring_patterns = _detect_recurring_headers_and_footers(doc)

    printed_toc_pages = set()
    if not toc:
        # Intentar extraer índice impreso (Contenido / Índice)
        printed_toc, printed_toc_pages = _extract_printed_toc_items(doc)
        if printed_toc:
            print(f"   📑 Índice impreso detectado en páginas preliminares ({len(printed_toc)} capítulos)")
            toc = printed_toc
        elif len(doc) >= 20:
            # Detección de macro-secciones/artículos con tipografía dominante (>= 20pt)
            major_headings = []
            for pno in range(len(doc)):
                for b in doc[pno].get_text("dict").get("blocks", []):
                    if b.get("type") != 0:
                        continue
                    lines = b.get("lines", [])
                    txt = " ".join("".join(s.get("text", "") for s in l.get("spans", [])).strip() for l in lines).strip()
                    txt = repair_damaged_text_artifacts(txt)
                    if any(k in txt for k in ['comunicacioneficaz', 'DecidaTriunfar', 'Por Psic. Heriberto Cruz', 'Por: ']):
                        continue
                    max_sz = max((max((s.get("size", 0) for s in l.get("spans", [])), default=0) for l in lines), default=0)
                    if max_sz >= 20.0 and len(txt) > 3 and not txt.endswith(('.', ':', ';', ',')):
                        major_headings.append([1, txt, pno + 1])
                    elif pno < 8 and (txt.startswith('Presentación') or txt.startswith('Introducción')):
                        major_headings.append([1, txt.splitlines()[0][:60], pno + 1])

            merged_major = []
            for item in major_headings:
                if merged_major and merged_major[-1][2] == item[2]:
                    merged_major[-1][1] += ': ' + item[1]
                else:
                    merged_major.append(item)

            if len(merged_major) >= 4:
                print(f"   📑 Macro-secciones detectadas por tipografía ({len(merged_major)} artículos/capítulos)")
                toc = merged_major

    if toc:
        if not printed_toc if 'printed_toc' in locals() and printed_toc else True:
            print(T['TOC_NATIVE'].format(len(toc)))
        # Filtrar entradas preliminares de portada/título/índice en las primeras páginas
        candidates = []
        norm_book_stem = re.sub(r'\W+', '', book_title.lower()) if book_title else ""
        prelim_skip_kw = ['portada', 'cover', 'página de título', 'pagina de titulo', 'legales', 'contenido', 'índice', 'indice', 'tabla de materias']
        for item in toc:
            lvl, title, start_page = item
            clean_t = title.strip().lower()
            norm_t = re.sub(r'\W+', '', clean_t)
            if start_page <= 10 and any(k in clean_t for k in prelim_skip_kw):
                continue
            if start_page <= 5 and norm_book_stem and (norm_t in norm_book_stem or norm_book_stem in norm_t):
                continue
            candidates.append(item)

        if not candidates:
            candidates = toc

        # Determinar nivel principal de división
        lvl1_items = [it for it in candidates if it[0] == 1]
        use_toc = []

        if len(lvl1_items) >= 12:
            # Nivel 1 es suficiente y robusto (muchos capítulos directos)
            use_toc = lvl1_items
        else:
            # Pocos nivel 1 (ej. Partes o Factores generales); incluir nivel 2 significativos
            for it in candidates:
                if it[0] == 1:
                    use_toc.append(it)
                elif it[0] == 2:
                    # Incluir nivel 2 si añade granularidad
                    if not use_toc or it[2] >= use_toc[-1][2]:
                        if use_toc and it[2] == use_toc[-1][2] and use_toc[-1][0] == 1:
                            # Combinar título de Parte con el primer Capítulo de esa parte
                            use_toc[-1][1] = f"{use_toc[-1][1]}: {it[1]}"
                        else:
                            use_toc.append(it)

        # Si el TOC nativo es extremadamente incompleto (ej. sólo 1 o 2 capítulos para un libro de más de 30 páginas)
        # verificar si existen títulos mayores en el documento para enriquecerlo o sustituirlo
        if len(use_toc) < 4 and len(doc) >= 30 and not printed_toc_pages:
            vlarge_cands = []
            for pno in range(len(doc)):
                page = doc[pno]
                blocks = page.get_text("dict").get("blocks", [])
                for b in blocks:
                    if b.get("type") != 0:
                        continue
                    lines = b.get("lines", [])
                    txt = " ".join("".join(s.get("text", "") for s in l.get("spans", [])).strip() for l in lines).strip()
                    txt = repair_damaged_text_artifacts(txt)
                    if not txt or len(txt) < 3 or len(txt) > 85:
                        continue
                    if txt.endswith(('.', ':', ';', ',')):
                        continue
                    max_sz = max((max((s.get("size", 0) for s in l.get("spans", [])), default=0) for l in lines), default=0)
                    if max_sz >= 20:
                        vlarge_cands.append([1, txt, pno + 1])
            
            merged_vl = []
            for item in vlarge_cands:
                if merged_vl and merged_vl[-1][2] == item[2]:
                    merged_vl[-1][1] += ': ' + item[1]
                else:
                    merged_vl.append(item)
            
            if len(merged_vl) >= 5:
                print(f"   📑 TOC nativo insuficiente ({len(use_toc)} capítulos). Enriquecido con estructura de encabezados mayores ({len(merged_vl)} capítulos)")
                use_toc = merged_vl

        if not use_toc:
            use_toc = candidates

        # Filtrar subsecciones repetitivas de final de capítulo que fueron erróneamente indexadas a nivel 1
        repetitive_subsections = {'resumen', 'términos clave', 'terminos clave', 'preguntas de repaso', 'aplicaciones prácticas', 'aplicaciones practicas'}
        cleaned_use_toc = []
        for it in use_toc:
            clean_t = it[1].strip().lower()
            if clean_t in repetitive_subsections:
                continue
            cleaned_use_toc.append(it)
        use_toc = cleaned_use_toc

        # Detección de secciones de back-matter no indexadas en el TOC nativo (ej. Bibliografía, Índice analítico)
        if use_toc:
            last_ch_page = use_toc[-1][2]
            back_titles_seen = set()
            for p_idx in range(last_ch_page, len(doc)):
                p = doc[p_idx]
                H = p.rect.height
                for b in p.get_text("blocks"):
                    if b[6] == 0:
                        t = b[4].strip()
                        t_clean = ' '.join(t.split()).lower()
                        if (b[1] > H * 0.08 and b[3] < H * 0.40) and (b[1] >= 75 and b[3] <= 200) and len(t_clean) < 50:
                            for bm_cand, norm_name in [('bibliografía', 'Bibliografía'), ('bibliografia', 'Bibliografía'),
                                                       ('índice analítico', 'Índice analítico'), ('indice analitico', 'Índice analítico'),
                                                       ('glosario', 'Glosario'), ('epílogo', 'Epílogo'), ('epilogo', 'Epílogo')]:
                                if t_clean.startswith(bm_cand) and norm_name not in back_titles_seen:
                                    back_titles_seen.add(norm_name)
                                    use_toc.append([1, norm_name, p_idx + 1])
                                    break

        # Si el índice empieza páginas después de las páginas preliminares, verificar si hay contenido intermedio no indexado (ej. Cómo usar este libro, Prólogo)
        if use_toc and printed_toc_pages:
            first_ch_p = use_toc[0][2]
            max_toc_p = max(printed_toc_pages) + 1  # 1-based page
            if first_ch_p > max_toc_p + 1:
                for p_idx in range(max_toc_p, first_ch_p - 1):
                    p_blocks = _clean_page_raw_blocks(doc[p_idx])
                    found_prelim = None
                    for b in p_blocks:
                        for line in b[4].splitlines():
                            low = line.strip().lower()
                            if any(k in low for k in ['cómo usar', 'como usar', 'introducción', 'introduccion', 'prólogo', 'prologo', 'prefacio']):
                                found_prelim = line.strip()
                                break
                        if found_prelim:
                            break
                    if found_prelim:
                        use_toc.insert(0, [1, found_prelim, p_idx + 1])
                        break

        chapters = []
        for i, item in enumerate(use_toc):
            lvl, title, start_page = item
            clean_title = repair_damaged_text_artifacts(title.strip())

            # Calcular rango de páginas
            end_page = use_toc[i+1][2] - 1 if i + 1 < len(use_toc) else len(doc)
            if end_page < start_page:
                end_page = start_page

            content_html = []
            chapter_paras = []

            # Detectar si la página inicial del capítulo es una portada decorativa con número gigante
            first_p_idx = start_page - 1
            first_p_doc = doc.load_page(first_p_idx)
            first_p_h = first_p_doc.rect.height
            first_p_blocks = [b for b in first_p_doc.get_text("blocks") if b[6] == 0]
            is_giant_ch = any((b[3] - b[1] > 40 or b[3] > 200) and re.match(r'^\s*(?:cap[ií]tulo\s*)?\d+\s*$', b[4], re.I) for b in first_p_blocks)

            start_scan = start_page - 1
            if is_giant_ch:
                # Extraer epígrafes o citas en la parte inferior de la portadilla (y0 >= H * 0.65)
                ep_blocks = [b for b in first_p_blocks if b[1] >= first_p_h * 0.65]
                ep_blocks.sort(key=lambda b: (round(b[1] / 15) * 15, b[0]))
                ep_paras = []
                for b in ep_blocks:
                    lines = [l.strip() for l in b[4].splitlines() if l.strip()]
                    joined = ' '.join(lines)
                    joined = repair_damaged_text_artifacts(joined)
                    if not joined:
                        continue
                    if ep_paras and not ep_paras[-1].endswith(('.', '!', '?', ':', ';')):
                        ep_paras[-1] = f"{ep_paras[-1]} {joined}"
                    else:
                        ep_paras.append(joined)
                chapter_paras.extend(ep_paras)
                start_scan = start_page

            for p_num in range(start_scan, min(end_page, len(doc))):
                page = doc.load_page(p_num)
                page_paras = _extract_clean_page_paragraphs(page, book_title, recurring_patterns)

                # Insertar imágenes interiores si existen
                if images_dir and p_num > 0:
                    page_imgs = _extract_page_images(doc, p_num, images_dir)
                    for img_rel in page_imgs:
                        chapter_paras.append(f'__IMG__{img_rel}')

                # Conectar oraciones partidas entre páginas continuas
                if chapter_paras and page_paras:
                    last_p = chapter_paras[-1]
                    first_p = page_paras[0]
                    if not last_p.startswith('__IMG__') and not last_p.endswith(('.', '!', '?', ':', ';', '»', '”', '"')):
                        if first_p and (first_p[0].islower() or first_p.startswith((',', ';'))):
                            chapter_paras[-1] = f"{last_p} {first_p}"
                            page_paras = page_paras[1:]

                chapter_paras.extend(page_paras)

            # Evitar duplicar el título del capítulo como primer párrafo o al inicio del primer párrafo
            clean_t_lower = clean_title.lower()
            title_clean = re.sub(r'^[0-9]+[\.\-\s]*', '', clean_t_lower).strip()
            while chapter_paras:
                first = chapter_paras[0].strip()
                first_lower = first.lower()
                first_clean = re.sub(r'^[0-9]+[\.\-\s]*', '', first_lower).strip()
                is_ch_kw = (first_lower.startswith(('capítulo', 'capitulo', 'parte')) and len(first_lower) < 25)
                if (first_lower == clean_t_lower or 
                    first_lower == title_clean or 
                    first_clean == title_clean or
                    is_ch_kw or
                    (first.isdigit() and len(first) <= 3)):
                    chapter_paras.pop(0)
                elif title_clean and first_clean.startswith(title_clean) and len(first_clean) > len(title_clean):
                    # El párrafo comienza con el título concatenado: recortar solo el título del inicio
                    orig_without_num = re.sub(r'^[0-9]+[\.\-\s]*', '', first).strip()
                    trimmed = orig_without_num[len(title_clean):].strip()
                    if trimmed:
                        chapter_paras[0] = trimmed
                    else:
                        chapter_paras.pop(0)
                    break
                else:
                    break

            # Convertir a HTML
            for p in chapter_paras:
                if p.startswith('__IMG__'):
                    img_src = p.replace('__IMG__', '')
                    content_html.append(f'<div class="img-container"><img src="{img_src}" alt="Ilustración"/></div>')
                else:
                    content_html.append(f'<p>{xml_escape(p)}</p>')

            if content_html:
                chapters.append({'title': clean_title, 'content_html': content_html})

        if chapters:
            return chapters

    # --- Heurística avanzada (sin TOC) ---
    print(T['TOC_HEURISTIC'])
    body_size = _get_body_font_size(doc)
    threshold = body_size * 1.25
    core_title = re.split(r'\s*[-–—(]\s*', book_title)[0].strip() if book_title else ""
    norm_title = re.sub(r'\W+', '', core_title.lower()) if core_title else ""

    CHAPTER_KEYWORDS = re.compile(
        r'^(?:PARTE\s+(?:[0-9]+|[IVXLCDM]+|\w+)|CAP[IÍ]TULO\s+(?:[0-9]+|[IVXLCDM]+|\w+)|'
        r'(?:PRIMERA|SEGUNDA|TERCERA|CUARTA|QUINTA)\s+PARTE|'
        r'INTRODUCCI[OÓ]N|PR[OÓ]LOGO|PREFACIO|EP[IÍ]LOGO|CONCLUSI[OÓ]N|'
        r'(?:A\s+MANERA\s+DE\s+EP[IÍ]LOGO)|'
        r'(?:HACIA\s+UN[A]?\s+BUEN[A]?\s+[A-ZÁÉÍÓÚÑ]+)|'
        r'CONTENIDO|[IÍ]NDICE)\b',
        re.IGNORECASE
    )

    # Detectar páginas preliminares que corresponden a la Tabla de Contenidos impresa para no fragmentar capítulos ahí
    toc_pages = set()
    in_printed_toc = False
    for p_num in range(min(12, len(doc))):
        page_txt = doc.load_page(p_num).get_text("text").upper()
        if any(h in page_txt for h in ['CONTENIDO', 'INDICE', 'ÍNDICE', 'TABLA DE MATERIAS']):
            toc_pages.add(p_num)
            in_printed_toc = True
            continue
        if in_printed_toc:
            p_lines = [l.strip() for l in page_txt.splitlines() if l.strip()]
            short_ratio = sum(1 for l in p_lines if len(l) < 55) / max(1, len(p_lines))
            bullet_count = sum(1 for l in p_lines if l.startswith(('-', '1-', '2-', '3-', '4-', '1.', '2.', '3.')))
            if short_ratio > 0.6 or bullet_count >= 3:
                toc_pages.add(p_num)
            else:
                in_printed_toc = False

    chapters, current_title = [], None
    current_paras = []

    for p_num in range(len(doc)):
        page = doc.load_page(p_num)
        h = page.rect.height
        w = page.rect.width
        is_wide = (w / max(1, h)) >= 1.25

        # Dict blocks para analizar estilos de fuente (negrita, tamaño)
        d_page = page.get_text("dict")
        raw_blocks = [b for b in d_page.get("blocks", []) if b.get("type") == 0]

        if is_wide:
            mid_x = w * 0.5
            col1 = [b for b in raw_blocks if b.get("bbox", (0,0,0,0))[2] <= mid_x + 30]
            col2 = [b for b in raw_blocks if b.get("bbox", (0,0,0,0))[0] >= mid_x - 30]
            col1.sort(key=lambda b: (round(b.get("bbox", (0,0,0,0))[1] / 15) * 15, b.get("bbox", (0,0,0,0))[0]))
            col2.sort(key=lambda b: (round(b.get("bbox", (0,0,0,0))[1] / 15) * 15, b.get("bbox", (0,0,0,0))[0]))
            columns = [col1, col2]
        else:
            raw_blocks.sort(key=lambda b: (round(b.get("bbox", (0,0,0,0))[1] / 15) * 15, b.get("bbox", (0,0,0,0))[0]))
            columns = [raw_blocks]

        # Extraer imágenes si las hay
        if images_dir and p_num > 0:
            p_imgs = _extract_page_images(doc, p_num, images_dir)
            for img_r in p_imgs:
                current_paras.append(f'__IMG__{img_r}')

        for col in columns:
            col_paras = []
            for b in col:
                lines = b.get("lines", [])
                full_block_text = " ".join("".join(s.get("text", "") for s in l.get("spans", [])).strip() for l in lines).strip()
                if not full_block_text:
                    continue

                bbox = b.get("bbox", (0,0,0,0))
                # Filtrar si coincide con encabezados o pies de página recurrentes
                norm_b = re.sub(r'\s+', ' ', full_block_text)
                norm_masked = re.sub(r'\b\d+\b', '#', norm_b).strip()
                if recurring_patterns and norm_masked in recurring_patterns:
                    continue

                # Descartar encabezado superior recurrente
                if bbox[3] < h * 0.12 and (len(full_block_text) < 55 or norm_title and re.sub(r'\W+', '', full_block_text.lower()) in norm_title):
                    continue
                # Descartar pie de página (incluyendo publicidad web)
                if bbox[1] > h * 0.88 or bbox[3] > h * 0.93:
                    if full_block_text.isdigit() or re.match(r'^(p[aá]g(?:ina)?\.?\s*\d+|\d+\s*[-/|]\s*\d+|[ivxlcdm]+)$', full_block_text, re.IGNORECASE) or len(full_block_text) < 6:
                        continue
                    t_compact = re.sub(r'\s*\.\s*', '.', full_block_text)
                    t_compact = re.sub(r'(\b\w)\s+(?=\w\b)', r'\1', t_compact)
                    if re.search(r'(?:www\.|https?://|\w+\.(?:com|org|net|info|es|io|edu|gov))\b', t_compact, re.IGNORECASE):
                        continue
                    if re.search(r'(?:p[aá]g(?:ina)?\.?\s*\d+|\b\d+\s*$)', full_block_text, re.IGNORECASE) and len(full_block_text) < 120:
                        continue

                max_span_size = max((max((s.get("size", 0) for s in l.get("spans", [])), default=0) for l in lines), default=0)
                is_bold = any(any("bold" in s.get("font", "").lower() or (s.get("flags", 0) & 16 != 0) or (s.get("flags", 0) & 2 != 0) for s in l.get("spans", [])) for l in lines)
                is_kw = bool(CHAPTER_KEYWORDS.match(full_block_text)) and not re.search(r'\.{3,}', full_block_text)

                # Criterio robusto de título de capítulo
                is_title = False
                if p_num not in toc_pages and p_num > 0:
                    if is_kw and not full_block_text.endswith(('.', ':', ';', ',')):
                        is_title = True
                    elif max_span_size >= threshold and 3 <= len(full_block_text) <= 80 and not full_block_text.endswith(('.', ':', ';', ',')):
                        is_title = True
                    elif is_bold and (max_span_size >= body_size * 1.15 or full_block_text.isupper()) and 3 <= len(full_block_text) <= 70 and not full_block_text.endswith(('.', ':', ';', ',')):
                        is_title = True

                # Excluir letra capitular suelta
                if len(full_block_text) <= 2 and full_block_text.isalpha():
                    is_title = False

                if is_title:
                    clean_title_cand = repair_damaged_text_artifacts(full_block_text)
                    # Si coincide con otro título contiguo en la misma página (ej. "PARTE 1" y "¿CUÁL SEXO FUERTE?"), unirlos
                    if not current_paras and current_title and not current_title.startswith(clean_title_cand):
                        current_title = f"{current_title}: {clean_title_cand}"
                    else:
                        if current_paras:
                            html_list = []
                            for cp in current_paras:
                                if cp.startswith('__IMG__'):
                                    html_list.append(f'<div class="img-container"><img src="{cp.replace("__IMG__","")}" alt="Ilustración"/></div>')
                                else:
                                    html_list.append(f'<p>{xml_escape(cp)}</p>')
                            chapters.append({'title': current_title or f"Capítulo {len(chapters)+1}", 'content_html': html_list})
                            current_paras = []
                        current_title = clean_title_cand
                else:
                    # Texto normal del párrafo con de-hyphenation y reensamblado
                    clean_text = repair_damaged_text_artifacts(full_block_text)
                    if not clean_text:
                        continue

                    # Letra capitular suelta
                    if len(clean_text) <= 2 and clean_text.isalpha():
                        col_paras.append(clean_text)
                        continue
                    if col_paras and len(col_paras[-1]) <= 2 and col_paras[-1].isalpha():
                        drop_cap = col_paras.pop()
                        clean_text = f"{drop_cap}{clean_text}"

                    # Reensamblado con el párrafo anterior dentro de la misma columna
                    if col_paras and not col_paras[-1].startswith('__IMG__'):
                        prev = col_paras[-1]
                        if re.search(r'[\w\u00C0-\u017F][-\u2010\u2013\u2014]$', prev):
                            col_paras[-1] = re.sub(r'[-\u2010\u2013\u2014]$', '', prev) + clean_text
                            continue
                        elif not prev.endswith(('.', '?', '!', ':', ';', '»', '”', '"')):
                            col_paras[-1] = prev + " " + clean_text
                            continue

                    col_paras.append(clean_text)

            # Conectar oraciones partidas entre columnas o entre páginas continuas
            if current_paras and col_paras:
                last_p = current_paras[-1]
                first_p = col_paras[0]
                if not last_p.startswith('__IMG__'):
                    if re.search(r'[\w\u00C0-\u017F][-\u2010\u2013\u2014]$', last_p):
                        current_paras[-1] = re.sub(r'[-\u2010\u2013\u2014]$', '', last_p) + first_p
                        col_paras = col_paras[1:]
                    elif not last_p.endswith(('.', '?', '!', ':', ';', '»', '”', '"')):
                        if first_p and (first_p[0].islower() or first_p.startswith((',', ';')) or not first_p[0].isupper()):
                            current_paras[-1] = f"{last_p} {first_p}"
                            col_paras = col_paras[1:]

            current_paras.extend(col_paras)

    if current_paras:
        html_list = []
        for cp in current_paras:
            if cp.startswith('__IMG__'):
                html_list.append(f'<div class="img-container"><img src="{cp.replace("__IMG__","")}" alt="Ilustración"/></div>')
            else:
                html_list.append(f'<p>{xml_escape(cp)}</p>')
        chapters.append({'title': current_title or f"Capítulo {len(chapters)+1}", 'content_html': html_list})

    if not chapters:
        chapters.append({'title': "Inicio", 'content_html': ["<p>Documento sin estructura clara.</p>"]})
    return chapters

def _get_page_image_for_ocr(page: fitz.Page) -> Image.Image:
    """
    Obtiene la imagen de la página para OCR sin sobreescalar DPIs innecesariamente.
    Si la página ya contiene una imagen escaneada embebida de tamaño completo,
    la extrae en su resolución nativa original en vez de rasterizarla artificialmente.
    """
    doc = page.parent
    imgs = page.get_images(full=True)
    if imgs:
        largest = max(imgs, key=lambda x: x[2] * x[3])
        xref, w_img, h_img = largest[0], largest[2], largest[3]
        # Si la imagen tiene al menos 400x400 y cubre la mayor parte de la página, es un escaneo real
        if w_img >= 400 and h_img >= 400:
            base = doc.extract_image(xref)
            if base and base.get('image'):
                try:
                    return Image.open(io.BytesIO(base['image'])).convert('RGB')
                except Exception:
                    pass

    # Si es un PDF compuesto o no se pudo extraer la imagen nativa, renderizamos
    # sin sobreescalar: 1.5x (~150 DPI) es ideal y no infla artificialmente la resolución
    pix = page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5))
    return Image.frombytes("RGB", [pix.width, pix.height], pix.samples)

def _test_ocr_quality(pdf_path: str, lang: str) -> bool:
    try:
        doc = fitz.open(pdf_path)
        npages = len(doc)
        # Muestrear páginas típicas de lectura (evitando portada pura en pág 0)
        sample_indices = [idx for idx in [3, 5, min(8, npages - 1), 0] if idx < npages]
        for p_idx in sample_indices:
            img = _get_page_image_for_ocr(doc.load_page(p_idx))
            processed_img = preprocess_image_for_ocr(img)
            text = pytesseract.image_to_string(processed_img, lang=lang, config='--oem 1').strip()
            if len(text) >= 100:
                doc.close()
                return True
        doc.close()
        return False
    except Exception:
        return False

def _ocr_page_worker(args):
    if len(args) == 5:
        pdf_path, page_num, lang, book_title, book_author = args
    else:
        pdf_path, page_num, lang, book_title = args
        book_author = ""
    try:
        doc = fitz.open(pdf_path)
        img = _get_page_image_for_ocr(doc.load_page(page_num))
        doc.close()

        # Si no es la portada (page_num == 0) y es apaisada (ancho / alto >= 1.25): es escaneo de doble página
        w, h = img.size
        is_spread = (page_num > 0) and (w / max(1, h) >= 1.25)

        if is_spread:
            mid = w // 2
            margin = int(w * 0.02)  # Recortar 2% del lomo central para eliminar sombras y arrugas
            left_img = img.crop((0, 0, mid - margin, h))
            right_img = img.crop((mid + margin, 0, w, h))
            images_to_process = [left_img, right_img]
        else:
            images_to_process = [img]

        extracted_texts = []
        for im in images_to_process:
            processed_img = preprocess_image_for_ocr(im)
            raw_text = pytesseract.image_to_string(processed_img, lang=lang, config='--oem 1').strip()

            # Filtrar páginas con cartel de límite de vista previa (Google Books, etc.)
            low_text = raw_text.lower()
            if 'unavailable for viewing' in low_text or 'viewing limit' in low_text or 'google books' in low_text:
                continue

            cleaned_text = clean_ocr_text_stream(raw_text, book_title=book_title, book_author=book_author)
            cleaned_text = repair_damaged_text_artifacts(cleaned_text)
            if cleaned_text:
                extracted_texts.append(cleaned_text)

        full_page_text = "\n\n".join(extracted_texts)
        return page_num, full_page_text
    except Exception:
        return page_num, ""

def _extract_ocr_printed_toc_candidates(ocr_res: List[Tuple[int, str]]) -> Tuple[List[str], Set[int], List[str]]:
    """
    Detecta si alguna de las primeras páginas del escaneo corresponde al índice/contenido impreso,
    y extrae la lista de títulos de capítulos candidatos para una partición precisa.
    Retorna (candidatos, páginas_índice, autores_secundarios).
    """
    TOC_HEADER_RE = re.compile(
        r'^\s*(?:CONTENIDO|C\s*O\s*N\s*T\s*E\s*N\s*I\s*D\s*O|TABLA\s+DE\s+CONTENIDOS?|[IÍ\ufffd]\s*N\s*D\s*I\s*C\s*E(?:\s+GENERAL|\s+DE\s+CONTENIDOS?)?|TABLA\s+DE\s+MATERIAS?)\b',
        re.IGNORECASE | re.MULTILINE
    )
    ocr_map = dict(ocr_res)
    toc_pages = []
    # Buscar en las primeras 15 páginas
    for p_idx, text in ocr_res[:15]:
        if not text:
            continue
        lines_p = [l.strip() for l in text.splitlines() if l.strip()]
        is_toc_header = bool(TOC_HEADER_RE.search(text))
        dot_or_page_count = sum(1 for l in lines_p if re.search(r'[\.·•…\-_~o]{2,}\s*\d+|\b\d{1,3}$', l))
        is_toc_by_lines = (p_idx <= 10 and dot_or_page_count >= 3)
        if is_toc_header or is_toc_by_lines:
            toc_pages.append(p_idx)
            # Escanear páginas consecutivas que continúen el índice
            curr = p_idx + 1
            while curr in ocr_map and curr < p_idx + 6:
                nxt_txt = ocr_map[curr]
                first_l = nxt_txt.strip().splitlines()[0].strip() if nxt_txt.strip() else ''
                # Si la página empieza con un capítulo real (ej: Prólogo), es el inicio de la lectura
                if re.match(r'^(?:pr[oó]logo|prefacio|introducci[oó]n|nota\s+al\s+lector|cap[ií]tulo\s+1\b)\b', first_l, re.IGNORECASE):
                    break
                lines_nxt = [l.strip() for l in nxt_txt.splitlines() if l.strip()]
                if not lines_nxt:
                    break
                avg_l = sum(len(l) for l in lines_nxt) / len(lines_nxt)
                if avg_l > 60:
                    break
                dot_or_page = sum(1 for l in lines_nxt if re.search(r'[\.·•…\-_~o]{2,}|\s+\d{1,4}$', l))
                is_backmatter_end = any(k in nxt_txt.lower() for k in ['agradecimientos', 'los autores', 'sobre los autores', 'epílogo', 'conclusión', 'bibliografía'])
                if dot_or_page >= 1 or is_backmatter_end:
                    toc_pages.append(curr)
                    curr += 1
                    if is_backmatter_end:
                        break
                else:
                    break
            break

    if not toc_pages:
        return [], set(), []

    candidates = []
    secondary_authors = []
    for p_idx in toc_pages:
        for line in ocr_map[p_idx].splitlines():
            l = line.strip()
            if not l or len(l) < 3:
                continue
            if TOC_HEADER_RE.match(l):
                continue
            clean = re.sub(r'[\.·•…\-_~]{2,}.*$', '', l).strip()
            clean = re.sub(r'\s+\d{1,4}$', '', clean).strip()
            clean = re.sub(r'^[\|\:\.\-\s«»]+', '', clean).strip()
            clean = re.sub(r'\s{2,}\d{1,4}.*$', '', clean).strip()
            clean = re.sub(r'[\!\+=\~\|¡¿].*$', '', clean).strip()
            clean = re.sub(r'[\.·•…\-_~,\!]+$', '', clean).strip()
            clean = re.sub(r'\s+', ' ', clean).strip()
            if re.match(r'^(?:[ií]?ndice|dice|p[aá]gs?\.?|p[aá]ginas?)\b', clean, re.IGNORECASE):
                continue
            letters = [c for c in clean if c.isalpha()]
            if len(letters) >= 4 and not clean.isdigit():
                low = clean.lower()
                if not any(k in low for k in ['copyright', 'isbn', 'derechos', 'editorial', 'impreso en']):
                    # Separar autores secundarios de prólogos (ej: "PROLOGO por Dolores Castrillo Mirat")
                    m_auth = re.split(r'\s+(?:por|by)\s+', clean, flags=re.IGNORECASE)
                    core_cand = m_auth[0].strip()
                    if len(m_auth) > 1 and len(m_auth[1].strip()) >= 3:
                        secondary_authors.append(m_auth[1].strip())
                    candidates.append(core_cand)

    return candidates, set(toc_pages), secondary_authors

def _is_ocr_chapter_title(line: str, norm_book_title: str = "", norm_book_author: str = "",
                          author_parts: Optional[List[str]] = None,
                          seen_titles: Optional[Set[str]] = None,
                          toc_candidates: Optional[List[str]] = None,
                          secondary_authors: Optional[List[str]] = None) -> Tuple[bool, str]:
    """
    Determina de forma flexible si una línea de texto OCR es un título de capítulo válido,
    filtrando cabeceras recurrentes, notas editoriales y ruido de escaneo.
    """
    clean = line.strip()
    clean = re.sub(r'[\d\s]+$', '', clean).strip()
    if not (3 <= len(clean) <= 75):
        return False, clean

    # Descartar caracteres de ruido comunes en escaneos OCR rotos
    if any(c in clean for c in ['|', '~', '^', '\\', '_', '=', '*', '€', '$', '@']):
        return False, clean

    # No puede terminar con puntuación de oración o pregunta
    if clean.endswith(('.', ':', ';', ',', '...', '…', '?', '!', '¿', '¡')):
        return False, clean
    if clean.count('.') > 3:
        return False, clean
    # No puede ser línea de diálogo o cita
    if clean.startswith(('—', '–', '-', '"', '“', '«')):
        return False, clean

    low = clean.lower()
    norm = re.sub(r'\W+', '', low)
    if not norm:
        return False, clean

    # Descartar si coincide con el autor o partes del autor (cabecera de páginas pares)
    if norm_book_author:
        if norm in norm_book_author or norm_book_author in norm:
            return False, clean
        if len(norm) >= 6 and len(norm_book_author) >= 6:
            if difflib.SequenceMatcher(None, norm, norm_book_author).ratio() >= 0.60:
                return False, clean
    if author_parts:
        if any(p in norm for p in author_parts):
            return False, clean
        # Tolerancia a erratas tipográficas en el autor (ej: Schopenahuer vs Schopenhauer)
        if any(len(p) >= 5 and difflib.SequenceMatcher(None, norm, p).ratio() >= 0.70 for p in author_parts):
            return False, clean

    # Descartar si coincide con autores secundarios / prologuistas (ej. Dolores Castrillo Mirat)
    if secondary_authors:
        for sa in secondary_authors:
            sa_norm = re.sub(r'\W+', '', sa.lower())
            if sa_norm and (norm == sa_norm or (len(sa_norm) >= 6 and (sa_norm in norm or norm in sa_norm))):
                return False, clean
            if len(norm) >= 6 and len(sa_norm) >= 6:
                if difflib.SequenceMatcher(None, norm, sa_norm).ratio() >= 0.70:
                    return False, clean

    # Descartar metadatos editoriales / legales / comerciales / catalogación
    if any(k in low for k in ['isbn', 'depósito legal', 'deposito legal', 'copyright', 'editorial', 'edición', 'edicion', 'derechos reservados', 'impreso en', 'printed in', 'biblioteca', 'cep-banco', 'ficha catalográfica']):
        return False, clean

    # Descartar si coincide con el título del libro (cabecera recurrente)
    if norm_book_title:
        if norm in norm_book_title or norm_book_title in norm:
            return False, clean
        if len(norm) >= 8 and len(norm_book_title) >= 8:
            if difflib.SequenceMatcher(None, norm, norm_book_title).ratio() >= 0.65:
                return False, clean

    # Descartar si ya vimos un título idéntico o casi idéntico (cabecera repetida en páginas impares con erratas OCR)
    if seen_titles and any(
        norm == st or
        (len(norm) >= 6 and (norm in st or st in norm)) or
        (len(norm) >= 6 and len(st) >= 6 and difflib.SequenceMatcher(None, norm, st).ratio() >= 0.70)
        for st in seen_titles
    ):
        return False, clean

    # 1. Patrones canónicos de capítulos y secciones en libros
    pat = re.compile(
        r'^(?:'
        r'cap[ií]tulo\s+(?:\d+|[ivxlcdm]+|primero|segundo|tercero|cuarto|quinto|sexto|s[eé]ptimo|octavo|noveno|d[eé]cimo|uno|dos|tres|cuatro|cinco)\b|'
        r'parte\s+(?:\d+|[ivxlcdm]+|primera|segunda|tercera|cuarta|quinta|sexta|s[eé]ptima|octava|novena|d[eé]cima|uno|dos|tres|cuatro|cinco)\b|'
        r'(?:primera|segunda|tercera|cuarta|quinta)\s+parte|'
        r'pr[oó]logo|introducci[oó]n|prefacio|dedicatoria|ep[ií]grafe|ep[ií]logo|conclusi[oó]n(?:es)?$|en resumen|'
        r'nota\s+al\s+lector|agradecimientos|servicios\s+disponibles|los\s+autores|sobre\s+los\s+autores)\b',
        re.IGNORECASE
    )
    if pat.match(clean):
        return True, clean

    # 2. Cotejo con lista de capítulos del índice impreso detectado
    if toc_candidates:
        for cand in toc_candidates:
            norm_cand = re.sub(r'\W+', '', cand.lower())
            if not norm_cand:
                continue
            matched = False
            if norm == norm_cand or (len(norm) >= 6 and (norm in norm_cand or norm_cand in norm)):
                matched = True
            elif len(norm) >= 7 and len(norm_cand) >= 7:
                if difflib.SequenceMatcher(None, norm, norm_cand).ratio() >= 0.65:
                    matched = True
            if matched:
                cand_noise = any(c in cand for c in ['!', '+', '=', '~', '|']) or not cand[0].isupper() or 'cad' in cand.lower()
                clean_noise = any(c in clean for c in ['!', '+', '=', '~', '|']) or not clean[0].isupper()
                if cand_noise and not clean_noise:
                    best_title = clean
                elif not clean_noise and clean[0].isupper() and len(clean.split()) == len(cand.split()):
                    best_title = clean
                else:
                    best_title = cand
                best_title = re.sub(r'^[Ee]ll\b', 'El', best_title).strip()
                best_title = re.sub(r'\s+[a-z]{1,2}$', '', best_title).strip()
                return True, best_title
        # CRÍTICO: Si el libro tiene índice impreso conocido, cualquier otra línea arbitraria en mayúsculas
        # NO es un capítulo, sino una cabecera, tabla o ruido OCR. Bloqueamos Rule 4.
        return False, clean

    # 3. Líneas cortas numeradas (ej. "1. El arte de vender", "2. Prospección")
    m = re.match(r'^(?:cap[ií]tulo\s+)?(\d{1,2})[\.\-\s]+[A-ZÁÉÍÓÚÑ]', clean)
    if m and int(m.group(1)) <= 50 and len(clean) <= 45:
        if not any(low.startswith(q) for q in ['¿', 'si ', 'no ', 'la ', 'el ', 'los ', 'las ', 'un ', 'una ', 'de ', 'en ', 'para ', 'por ']):
            return True, clean

    # 4. Fallback: Líneas en mayúsculas sólo cuando NO hay índice impreso, con estricto filtrado anti-ruido
    letters = [c for c in clean if c.isalpha()]
    if len(letters) >= 6:
        upper_ratio = sum(1 for c in letters if c.isupper()) / len(letters)
        vowel_ratio = sum(1 for c in letters if c.lower() in 'aeiouáéíóúü') / len(letters)
        has_repeat = bool(re.search(r'(.)\1{2,}', clean))
        has_mixed_digits = bool(re.search(r'\d+[A-Za-z]|[A-Za-z]+\d+', clean))
        if upper_ratio >= 0.85 and 0.25 <= vowel_ratio <= 0.65 and not has_repeat and not has_mixed_digits:
            if not any(k in low for k in ['millonario', 'dólar', 'euro', 'pesos', 'tabla', 'gráfico', 'cuadro', 'figura']):
                return True, clean

    return False, clean

def _split_ocr_text_into_chapters(pages_text, book_title: str = "", book_author: str = "",
                                  toc_candidates: Optional[List[str]] = None,
                                  toc_pages: Optional[Set[int]] = None,
                                  secondary_authors: Optional[List[str]] = None):
    clean_b_title = re.split(r'\s*[-–—(]\s*', book_title)[0].strip() if book_title else ""
    norm_b_title = re.sub(r'\W+', '', clean_b_title.lower()) if clean_b_title else ""

    clean_b_author = re.split(r'\s*[-–—(]\s*', book_author)[0].strip() if book_author else ""
    norm_b_author = re.sub(r'\W+', '', clean_b_author.lower()) if clean_b_author else ""
    author_parts = [re.sub(r'\W+', '', p.lower()) for p in clean_b_author.split() if len(p) >= 3]

    CALLOUT_RE = re.compile(
        r'^(?:pensamientos?\s+en\s+un\s+minut\w*|resumen\s+en\s+un\s+minut\w*|m[aá]ximas?\s+en\s+un\s+minut\w*|idea\s+clave|recuerde|para\s+recordar|en\s+resumen)[\.\:\,\-\s]*$',
        re.IGNORECASE
    )

    MAIN_START_PAT = re.compile(
        r'^(?:pr[oó]logo|prefacio|introducci[oó]n|nota\s+al\s+lector|al\s+lector|advertencia|'
        r'cap[ií]tulo\s+(?:1\b|primero|uno)|parte\s+(?:1\b|primera)|primera\s+parte)\b',
        re.IGNORECASE
    )

    # Identificar página donde empieza el cuerpo principal del libro
    first_body_p_num = None
    for p_num, text in pages_text:
        if not text or (toc_pages and p_num in toc_pages):
            continue
        first_line = text.splitlines()[0].strip() if text else ""
        if MAIN_START_PAT.search(first_line):
            first_body_p_num = p_num
            break
        if toc_candidates:
            first_cand_norm = re.sub(r'\W+', '', toc_candidates[0].lower())
            line_norm = re.sub(r'\W+', '', first_line.lower())
            if first_cand_norm and (line_norm == first_cand_norm or (len(line_norm) >= 6 and line_norm in first_cand_norm)):
                first_body_p_num = p_num
                break

    if first_body_p_num is None:
        first_body_p_num = max(toc_pages) + 1 if toc_pages else 0

    chapters = []

    # =========================================================
    # FASE 1: PROCESAR PÁGINAS PRELIMINARES (FRONT MATTER)
    # =========================================================
    front_pages = [p for p in pages_text if p[0] < first_body_p_num and (not toc_pages or p[0] not in toc_pages) and p[1].strip()]

    legal_pages = []
    dedication_pages = []
    title_pages = []

    for p_num, text in front_pages:
        low = text.lower()
        if any(k in low for k in ['isbn', 'copyright', '©', 'derechos reservados', 'depósito legal', 'deposito legal', 'impreso en', 'printed in', 'cep-banco', 'ficha catalográfica']):
            legal_pages.append((p_num, text))
        elif any(k in low for k in ['dedicatoria', 'dedico este', 'en particular, dedicamos', 'a mis padres', 'a mi esposa', 'en memoria de']):
            dedication_pages.append((p_num, text))
        elif dedication_pages:
            # Toda página posterior a la dedicatoria (antes del índice/cuerpo) es continuación de la dedicatoria
            dedication_pages.append((p_num, text))
        else:
            title_pages.append((p_num, text))

    # 1. Portada Interior / Portadilla
    if title_pages:
        p_lines = []
        for _, t in title_pages:
            for l in t.splitlines():
                cl = l.strip()
                if cl and not any(k in cl.lower() for k in ['scanned', 'escaneado', 'google']):
                    p_lines.append(cl)

        portadilla_html = ['<div class="portadilla">']
        if clean_b_author:
            portadilla_html.append(f'<p class="portadilla-autor">{xml_escape(clean_b_author)}</p>')
        portadilla_html.append(f'<h1 class="portadilla-titulo">{xml_escape(clean_b_title or "Portada Interior")}</h1>')
        
        for l in p_lines:
            low_l = l.lower()
            norm_l = re.sub(r'\W+', '', low_l)
            if norm_l in norm_b_title or norm_l in norm_b_author or (author_parts and any(p in norm_l for p in author_parts)):
                continue
            if any(k in low_l for k in ['editorial', 'grupo', 'norma', 'planeta', 'grijalbo', 'ediciones']):
                portadilla_html.append(f'<p class="portadilla-editorial">{xml_escape(l)}</p>')
            elif len(l) > 15:
                portadilla_html.append(f'<p class="portadilla-subtitulo">{xml_escape(l)}</p>')
        portadilla_html.append('</div>')
        chapters.append({'title': "Portada Interior", 'content_html': portadilla_html})

    # 2. Página Legal / Créditos
    if legal_pages:
        legal_html = ['<div class="pagina-legal">', '<h1>Página Legal</h1>']
        for _, t in legal_pages:
            for para in t.split('\n\n'):
                cp = para.strip()
                if not cp:
                    continue
                # Descartar ruido de códigos o artefactos aislados al inicio de página legal (ej: "O IET AECA" o "den")
                if len(cp) < 15 and (re.match(r'^[A-Z\s\|]+$', cp) or cp.lower() in ('den', 'oh', 'de')):
                    continue
                legal_html.append(f'<p>{xml_escape(cp)}</p>')
        legal_html.append('</div>')
        chapters.append({'title': "Página Legal", 'content_html': legal_html})

    # 3. Dedicatoria
    if dedication_pages:
        ded_html = ['<div class="dedicatoria-box">', '<h1>Dedicatoria</h1>']
        for idx, (_, t) in enumerate(dedication_pages):
            for para in t.split('\n\n'):
                cp = para.strip()
                if not cp:
                    continue
                if cp.lower() == 'dedicatoria':
                    continue
                if cp.lower().startswith('dedicatoria\n'):
                    cp = cp[len('dedicatoria\n'):].strip()
                if idx == len(dedication_pages) - 1 and any(p in cp.lower() for p in author_parts):
                    ded_html.append(f'<p class="dedicatoria-firma">{xml_escape(cp)}</p>')
                else:
                    ded_html.append(f'<p>{xml_escape(cp)}</p>')
        ded_html.append('</div>')
        chapters.append({'title': "Dedicatoria", 'content_html': ded_html})

    # =========================================================
    # FASE 2: PROCESAR CUERPO PRINCIPAL (MAIN BODY)
    # =========================================================
    body_pages = [p for p in pages_text if p[0] >= first_body_p_num and (not toc_pages or p[0] not in toc_pages)]
    current_html, current_title = [], None
    seen_titles = set()

    for p_idx, (p_num, text) in enumerate(body_pages):
        if not text:
            continue

        # Filtrar contraportada / códigos de barras en las últimas 2 páginas
        if p_idx >= len(body_pages) - 2 and len(text.strip()) < 180:
            if any(k in text.lower() for k in ['isbn', 'editorial', 'cc:', 'barras', 'barcode', 'www.', '.com']):
                continue

        for para in text.split('\n\n'):
            clean = para.strip()
            if not clean:
                continue

            first_line = clean.splitlines()[0].strip() if '\n' in clean else clean
            is_title, clean_title = _is_ocr_chapter_title(
                first_line,
                norm_book_title=norm_b_title,
                norm_book_author=norm_b_author,
                author_parts=author_parts,
                seen_titles=seen_titles,
                toc_candidates=toc_candidates,
                secondary_authors=secondary_authors
            )

            if is_title:
                title_cand = repair_damaged_text_artifacts(clean_title)
                # Si el capítulo recién abierto es solo número (ej: 'Capítulo II' o 'Parte I') y aún no tiene texto,
                # y el nuevo título es el subtítulo descriptivo (ej: 'De lo que uno es'): fusionar en un solo título
                if current_title and not current_html and re.match(r'^(?:cap[ií]tulo|parte)\s+(?:\d+|[ivxlcdm]+|\w+)\b', current_title, re.IGNORECASE):
                    current_title = f"{current_title}: {title_cand}"
                    seen_titles.add(re.sub(r'\W+', '', title_cand.lower()))
                    rest = clean[len(first_line):].strip()
                    if rest:
                        current_html.append(f'<p>{xml_escape(rest)}</p>')
                    continue
                seen_titles.add(re.sub(r'\W+', '', title_cand.lower()))
                rest = clean[len(first_line):].strip()
                if current_html:
                    chapters.append({'title': current_title or f"Capítulo {len(chapters)+1}", 'content_html': current_html})
                current_html, current_title = [], title_cand
                if rest:
                    current_html.append(f'<p>{xml_escape(rest)}</p>')
            else:
                if CALLOUT_RE.match(first_line):
                    rest = clean[len(first_line):].strip()
                    callout_html = (
                        f'<blockquote class="pensamiento-minuto">'
                        f'<p class="pensamiento-titulo">{xml_escape(first_line)}</p>'
                    )
                    if rest:
                        callout_html += f'<p>{xml_escape(rest)}</p>'
                    callout_html += '</blockquote>'
                    current_html.append(callout_html)
                else:
                    current_html.append(f'<p>{xml_escape(clean)}</p>')

    if current_html:
        chapters.append({'title': current_title or f"Capítulo {len(chapters)+1}", 'content_html': current_html})
    if not chapters:
        chapters.append({'title': "Inicio", 'content_html': ["<p>Documento sin estructura clara.</p>"]})
    return chapters

def _extract_cover_image(doc: fitz.Document, images_dir: Path) -> Optional[str]:
    """
    Intenta extraer la portada del PDF como imagen JPEG.
    Estrategia 1: imagen embebida en la página 0 (portadas de ebook).
    Estrategia 2: renderizar la página 0 completa si tiene poco texto (portada escaneada o compuesta).
    Devuelve el nombre del fichero 'cover.jpg' si tiene éxito, o None.
    """
    try:
        page0 = doc.load_page(0)
        text0 = page0.get_text("text").strip()
        imgs0 = page0.get_images(full=True)

        cover_bytes = None

        # Estrategia 1: imagen embebida dominante en página 0
        if imgs0:
            # Buscar la imagen más grande (la portada)
            best = max(imgs0, key=lambda im: im[2] * im[3])  # im[2]=w, im[3]=h
            xref = best[0]
            base_img = doc.extract_image(xref)
            if base_img and base_img.get('image'):
                cover_bytes = base_img['image']
                ext = base_img.get('ext', 'jpeg').lower()
                if ext not in ('jpeg', 'jpg', 'png'):
                    ext = 'jpeg'
                # Convertir a JPEG si es PNG u otro formato, para compatibilidad máxima
                try:
                    from PIL import Image as PILImage
                    import io as _io
                    img_pil = PILImage.open(_io.BytesIO(cover_bytes)).convert('RGB')
                    buf = _io.BytesIO()
                    img_pil.save(buf, 'JPEG', quality=90, optimize=True)
                    cover_bytes = buf.getvalue()
                except Exception:
                    pass  # usar bytes originales

        # Estrategia 2: renderizar la página 0 si tiene poco texto (imagen/compuesta)
        if not cover_bytes or len(text0) < 50:
            pix = page0.get_pixmap(matrix=fitz.Matrix(2, 2))
            img_pil = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            import io as _io
            buf = _io.BytesIO()
            img_pil.save(buf, 'JPEG', quality=90, optimize=True)
            cover_bytes = buf.getvalue()

        if cover_bytes:
            cover_path = images_dir / 'cover.jpg'
            cover_path.write_bytes(cover_bytes)
            return 'cover.jpg'
    except Exception:
        pass
    return None


def _generate_cover_xhtml() -> str:
    """Genera un XHTML mínimo que muestra la imagen de portada a pantalla completa."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<!DOCTYPE html>'
        '<html xmlns="http://www.w3.org/1999/xhtml">'
        '<head><title>Portada</title>'
        '<style>html,body{margin:0;padding:0;width:100%;height:100%;background:#000;}'
        'img{display:block;max-width:100%;max-height:100%;margin:auto;}</style>'
        '</head><body>'
        '<img src="images/cover.jpg" alt="Portada"/>'
        '</body></html>'
    )


def convert_pdf_text_to_epub(pdf_path: Path, epub_path: Path, T: dict) -> bool:
    try:
        doc = fitz.open(pdf_path)
        meta = doc.metadata or {}
        title = meta.get('title') or pdf_path.stem
        author = meta.get('author') or 'Unknown'
        lang = meta.get('language') or 'es'

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / 'META-INF').mkdir()
            images_dir = base / 'OEBPS' / 'images'
            images_dir.mkdir(parents=True)
            (base / 'mimetype').write_text(MIMETYPE, encoding='utf-8')
            (base / 'META-INF' / 'container.xml').write_text(CONTAINER_XML, encoding='utf-8')
            (base / 'OEBPS' / 'estilos.css').write_text(CSS_REFLOWABLE, encoding='utf-8')

            # --- Portada: extraer imagen de la página 0 ---
            cover_img_name = _extract_cover_image(doc, images_dir)

            # Detectar capítulos y extraer texto limpio + imágenes interiores
            chapters = detect_chapters_from_pdf(doc, T, str(pdf_path), images_dir=images_dir)
            print(T['CHAPTER_FOUND'].format(len(chapters)))

            manifest, spine = [], []

            if cover_img_name:
                (base / 'OEBPS' / 'cover.xhtml').write_text(_generate_cover_xhtml(), encoding='utf-8')
                manifest.append('<item id="cover-image" href="images/cover.jpg" media-type="image/jpeg" properties="cover-image"/>')
                manifest.append('<item id="cover-page" href="cover.xhtml" media-type="application/xhtml+xml"/>')
                spine.insert(0, '<itemref idref="cover-page" linear="yes"/>')

            # Registrar imágenes interiores en el manifest
            for img_file in images_dir.glob("*.jpg"):
                if img_file.name != "cover.jpg":
                    img_id = img_file.stem
                    manifest.append(f'<item id="{img_id}" href="images/{img_file.name}" media-type="image/jpeg"/>')

            for i, ch in enumerate(chapters):
                href = f"chapter_{i+1:03d}.xhtml"
                (base / 'OEBPS' / href).write_text(generate_chapter_xhtml(ch['title'], ch['content_html']), encoding='utf-8')
                manifest.append(f'<item id="ch_{i}" href="{href}" media-type="application/xhtml+xml"/>')
                spine.append(f'<itemref idref="ch_{i}"/>')

            manifest.append('<item id="css" href="estilos.css" media-type="text/css"/>')
            manifest.append('<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>')

            opf = generate_opf_reflowable(
                title, author, f"id-{time.time()}", manifest, spine, lang,
                cover_id='cover-image' if cover_img_name else None
            )
            (base / 'OEBPS' / 'content.opf').write_text(opf, encoding='utf-8')
            (base / 'OEBPS' / 'nav.xhtml').write_text(generate_nav_reflowable(title, chapters), encoding='utf-8')
            pack_epub(base, epub_path)
        doc.close()
        return True
    except Exception as e:
        print(T['PROC_ERROR'].format(pdf_path.name, e))
        return False

def _process_page_worker(args):
    pdf_path, page_num, profile_key, split_double, reading_dir, remove_blank, is_protected = args
    try:
        doc = fitz.open(pdf_path)
        pix = doc.load_page(page_num).get_pixmap(matrix=fitz.Matrix(2, 2))
        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        doc.close()

        # Si se solicita eliminar páginas vacías y no es la portada
        if remove_blank and not is_protected and is_blank_or_black_page(img):
            return page_num, [], True  # page_num, byte_list, is_blank

        # Enderezado (deskew) y autocrop de márgenes para escaneos (no portada)
        if not is_protected:
            img = deskew_image_if_needed(img)
            img = autocrop_margins(img)

        sub_images = [img]
        if split_double:
            sub_images = split_double_page_if_needed(img, reading_direction=reading_dir)

        conf = DEVICE_PROFILES.get(profile_key, DEVICE_PROFILES['default'])
        max_w = conf['max_width']
        max_h = conf['max_height']

        byte_list = []
        for s_img in sub_images:
            # Comprobar sub-imagen individual si se dividió página doble
            if remove_blank and not is_protected and len(sub_images) > 1 and is_blank_or_black_page(s_img):
                continue

            if not is_protected and len(sub_images) > 1:
                s_img = autocrop_margins(s_img)

            if s_img.width > max_w or s_img.height > max_h:
                r = min(max_w / s_img.width, max_h / s_img.height)
                s_img = s_img.resize((int(s_img.width * r), int(s_img.height * r)), Image.Resampling.LANCZOS)

            if HAS_NUMPY:
                diff = np.mean(np.abs(np.array(s_img)[:,:,0].astype(int) - np.array(s_img)[:,:,1].astype(int)))
                if diff < 5: s_img = s_img.convert('L')

            buf = io.BytesIO()
            s_img.save(buf, "JPEG", quality=conf.get('quality', 75), optimize=True)
            byte_list.append(buf.getvalue())

        return page_num, byte_list, False
    except Exception:
        return page_num, [], False

def convert_pdf_image_to_epub(pdf_path: Path, epub_path: Path, T: dict,
                              profile_key: str = 'default',
                              split_double: bool = False,
                              reading_direction: str = 'ltr',
                              remove_blank: bool = True) -> bool:
    try:
        doc = fitz.open(pdf_path)
        npages = len(doc)
        doc.close()

        conf = DEVICE_PROFILES.get(profile_key, DEVICE_PROFILES['default'])
        vp_width, vp_height = conf['max_width'], conf['max_height']

        print(T['PARALLEL_START'].format(os.cpu_count()))
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / 'META-INF').mkdir()
            (base / 'OEBPS' / 'images').mkdir(parents=True)
            (base / 'mimetype').write_text(MIMETYPE, encoding='utf-8')
            (base / 'META-INF' / 'container.xml').write_text(CONTAINER_XML, encoding='utf-8')
            (base / 'OEBPS' / 'estilos.css').write_text(CSS_FXL, encoding='utf-8')

            args = [
                (str(pdf_path), i, profile_key, split_double, reading_direction, remove_blank, (i == 0))
                for i in range(npages)
            ]
            workers = max(2, min(os.cpu_count() or 4, 8))
            with concurrent.futures.ProcessPoolExecutor(max_workers=workers) as executor:
                results = sorted(executor.map(_process_page_worker, args), key=lambda x: x[0])

            pages_meta = []
            curr_idx = 1
            blank_count = 0
            for page_num, byte_list, was_blank in results:
                if was_blank:
                    blank_count += 1
                for b in byte_list:
                    img_name = f"page_{curr_idx:04d}.jpg"
                    (base / 'OEBPS' / 'images' / img_name).write_bytes(b)
                    page_href = f"page_{curr_idx:04d}.xhtml"
                    (base / 'OEBPS' / page_href).write_text(generate_fxl_page_xhtml(img_name, vp_width, vp_height), encoding='utf-8')
                    pages_meta.append({
                        'page_id': f"p_{curr_idx}",
                        'page_href': page_href,
                        'img_id': f"img_{curr_idx:04d}",
                        'img_href': f"images/{img_name}",
                        'label': f"Page {curr_idx}"
                    })
                    curr_idx += 1

            if blank_count > 0:
                print(T['BLANK_PAGES_REMOVED'].format(blank_count))

            opf = generate_opf_fxl(
                pdf_path.stem, f"id-{time.time()}", pages_meta, vp_width, vp_height,
                reading_direction=reading_direction
            )
            (base / 'OEBPS' / 'content.opf').write_text(opf, encoding='utf-8')
            (base / 'OEBPS' / 'nav.xhtml').write_text(generate_nav_fxl(pages_meta), encoding='utf-8')
            pack_epub(base, epub_path)
            print(T['PAGES_FOUND'].format(len(pages_meta)))
        return True
    except Exception as e:
        print(T['PROC_ERROR'].format(pdf_path.name, e))
        return False

# =========================================================
# APLICACIÓN INTERACTIVA
# =========================================================
class PDFtoEPUBApp:
    def __init__(self, T: dict, folder: Optional[str] = None,
                 profile: str = 'default', dry_run: bool = False,
                 subfolders: bool = False, split_double: bool = False,
                 reading_dir: str = 'ltr', remove_blank: bool = True,
                 allow_increase: bool = False, overwrite: bool = False,
                 min_size_mb: float = 0.0, exclude_dirs: Optional[List[str]] = None):
        self.T = T
        self.folder_path = folder or os.getcwd()
        self.profile = profile
        self.dry_run = dry_run
        self.include_subfolders = subfolders
        self.split_double = split_double
        self.reading_direction = reading_dir
        self.remove_blank = remove_blank
        self.allow_increase = allow_increase
        self.overwrite = overwrite
        self.min_size_mb = min_size_mb
        self.exclude_dirs = [d.lower() for d in (exclude_dirs or [])]
        self.reset_metrics()

    def reset_metrics(self):
        self.metrics = {
            'total': 0,
            'pdf': 0,
            'errors': 0,
            'skipped': 0,
            'moved': 0,
            'blocked_size': 0,
            'total_original_size': 0,
            'total_size': 0
        }

    def scan_files(self) -> List[Path]:
        path = Path(self.folder_path)
        if path.is_file() and path.suffix.lower() == '.pdf':
            candidates = [path]
        elif self.include_subfolders:
            candidates = sorted(path.rglob('*.pdf'))
        else:
            candidates = sorted(path.glob('*.pdf'))

        result = []
        for p in candidates:
            # Excluir carpetas indicadas
            if self.exclude_dirs:
                parts_lower = [part.lower() for part in p.parts]
                if any(ex in parts_lower for ex in self.exclude_dirs):
                    continue
            # Filtrar por tamaño mínimo
            if self.min_size_mb > 0:
                try:
                    if p.stat().st_size < self.min_size_mb * 1024 * 1024:
                        continue
                except Exception:
                    continue
            result.append(p)
        return result

    def select_folder(self):
        T = self.T
        clear_screen()
        print_banner(T['BANNER_CONFIG'])
        print(T['FOLDER_INTRO'])
        nueva = input_path_with_fallback(T['FOLDER_PROMPT'], allow_dialog=True)
        if nueva:
            self.folder_path = nueva

    def toggle_profile(self):
        keys = list(DEVICE_PROFILES.keys())
        idx = keys.index(self.profile) if self.profile in keys else 0
        self.profile = keys[(idx + 1) % len(keys)]

    def toggle_direction(self):
        self.reading_direction = 'rtl' if self.reading_direction == 'ltr' else 'ltr'

    def run_conversion(self):
        T = self.T
        path = Path(self.folder_path)
        if not path.exists():
            print(T['INVALID_PATH'])
            return

        pdfs = self.scan_files()
        if not pdfs:
            print(T['NO_FILES'])
            return

        print(T['FOUND_FILES'].format(len(pdfs)))
        self.reset_metrics()
        self.metrics['total'] = len(pdfs)

        for file_path in pdfs:
            if file_path.parent.name == 'ORIGINAL':
                epub_dir = file_path.parent.parent
            else:
                epub_dir = file_path.parent
            epub_path = epub_dir / f"{file_path.stem}.epub"

            if epub_path.exists() and not self.overwrite:
                print(T['SKIP_EXISTS'].format(epub_path.name))
                self.metrics['skipped'] += 1
                continue

            orig_size = file_path.stat().st_size
            if self.dry_run:
                print(f"[SIMULACIÓN] {file_path.name}")
                print(f"    ↳ Acción: PDF → EPUB")
                print(f"    ↳ Perfil: {DEVICE_PROFILES.get(self.profile, {}).get('name')}")
                print(f"    ↳ Dobles: {T['ON'] if self.split_double else T['OFF']} | Dirección: {self.reading_direction.upper()}")
                print(f"    ↳ Tamaño actual: {orig_size/(1024*1024):.1f}MB")
                base_dir = Path(self.folder_path).parent if Path(self.folder_path).is_file() else Path(self.folder_path)
                try: rel = file_path.relative_to(base_dir)
                except Exception: rel = Path(file_path.name)
                print(f"    ↳ Traslado: ORIGINAL/{rel}")
                self.metrics['pdf'] += 1
                continue

            print(T['PROCESSING'].format(file_path.name))
            inicio = time.time()

            try:
                doc = fitz.open(file_path)
                pdf_type, avg_chars = detect_pdf_type(doc)
                lang = _pdf_lang_to_tesseract((doc.metadata or {}).get('language', 'es')) if HAS_TESSERACT else 'spa'
                doc.close()
            except Exception as e:
                logging.error(f"Error abriendo PDF {file_path.name}: {e}")
                print(f"   ❌ [ERROR] No se pudo leer el archivo PDF (archivo corrupto o dañado): {e}")
                print(f"   ⏭️ Saltando este archivo y continuando con el siguiente...")
                continue

            success = False
            if pdf_type == 'text':
                print(T['DETECTED_TEXT'].format(avg_chars))
                success = convert_pdf_text_to_epub(file_path, epub_path, T)
            else:
                print(T['DETECTED_IMAGE'].format(avg_chars))
                if HAS_TESSERACT and _test_ocr_quality(str(file_path), lang):
                    print(T['OCR_VIABLE'])
                    print(T['OCR_START'].format(len(fitz.open(file_path))))

                    # Extraer título y autor limpios para mejorar encabezados y metadatos
                    ocr_doc = fitz.open(file_path)
                    doc_meta = ocr_doc.metadata or {}
                    npages = len(ocr_doc)
                    ocr_doc.close()

                    clean_stem = re.sub(r'\s*\((?:escaneado|scan|scanned|ocr|digital|hq|completo|libro)\)\s*', '', file_path.stem, flags=re.IGNORECASE).strip()
                    parts = re.split(r'\s*[-–—]\s*', clean_stem)
                    meta_title = (doc_meta.get('title') or "").strip()
                    meta_author = (doc_meta.get('author') or "").strip()

                    if meta_title and not meta_title.lower().endswith(('.pdf', '.doc')):
                        book_title = meta_title
                    else:
                        book_title = parts[0].strip() if parts else clean_stem

                    if meta_author:
                        book_author = meta_author
                    elif len(parts) > 1:
                        book_author = parts[1].strip()
                    else:
                        book_author = ""

                    args = [(str(file_path), i, lang, book_title, book_author) for i in range(npages)]
                    with concurrent.futures.ProcessPoolExecutor() as executor:
                        ocr_res = sorted(executor.map(_ocr_page_worker, args), key=lambda x: x[0])

                    omitted = sum(1 for _, txt in ocr_res if not txt)
                    if omitted > 0:
                        if omitted > len(ocr_res) * 0.4:
                            print(f"   ⚠️ [AVISO] {omitted} de {len(ocr_res)} páginas descartadas (páginas vacías o vista previa no disponible de Google Books).")
                        else:
                            print(f"   🗑️ {omitted} páginas vacías/no disponibles omitidas")

                    # Detección de índice: 1) Marcadores nativos válidos del PDF escaneado
                    valid_native = []
                    try:
                        chk_doc = fitz.open(file_path)
                        for it in chk_doc.get_toc():
                            clean_it = it[1].strip()
                            if len(clean_it) >= 4 and not re.match(r'^(?:doc\d+|\d{6,}|scan\d+)', clean_it, re.I):
                                valid_native.append(clean_it)
                        chk_doc.close()
                    except Exception:
                        pass

                    if len(valid_native) >= 4:
                        print(f"   📚 Marcadores nativos válidos detectados en escaneo ({len(valid_native)} capítulos)")
                        toc_candidates = valid_native
                        toc_pages = set()
                        secondary_authors = []
                    else:
                        # 2) Detección de índice impreso en escaneo
                        toc_candidates, toc_pages, secondary_authors = _extract_ocr_printed_toc_candidates(ocr_res)
                        if toc_candidates:
                            print(f"   📑 Índice impreso detectado en escaneo ({len(toc_candidates)} capítulos)")

                    chapters = _split_ocr_text_into_chapters(
                        ocr_res,
                        book_title=book_title,
                        book_author=book_author,
                        toc_candidates=toc_candidates,
                        toc_pages=toc_pages,
                        secondary_authors=secondary_authors
                    )
                    print(T['OCR_DONE'].format(len(chapters)))

                    with tempfile.TemporaryDirectory() as tmp:
                        base = Path(tmp)
                        (base / 'META-INF').mkdir()
                        images_dir = base / 'OEBPS' / 'images'
                        images_dir.mkdir(parents=True)
                        (base / 'mimetype').write_text(MIMETYPE, encoding='utf-8')
                        (base / 'META-INF' / 'container.xml').write_text(CONTAINER_XML, encoding='utf-8')
                        (base / 'OEBPS' / 'estilos.css').write_text(CSS_REFLOWABLE, encoding='utf-8')

                        manifest, spine = [], []

                        # --- Portada desde página 0 del PDF original ---
                        ocr_doc = fitz.open(file_path)
                        cover_img_name = _extract_cover_image(ocr_doc, images_dir)
                        ocr_doc.close()
                        if cover_img_name:
                            (base / 'OEBPS' / 'cover.xhtml').write_text(_generate_cover_xhtml(), encoding='utf-8')
                            manifest.append('<item id="cover-image" href="images/cover.jpg" media-type="image/jpeg" properties="cover-image"/>')
                            manifest.append('<item id="cover-page" href="cover.xhtml" media-type="application/xhtml+xml"/>')
                            spine.insert(0, '<itemref idref="cover-page" linear="yes"/>')

                        for i, ch in enumerate(chapters):
                            href = f"chapter_{i+1:03d}.xhtml"
                            (base / 'OEBPS' / href).write_text(generate_chapter_xhtml(ch['title'], ch['content_html']), encoding='utf-8')
                            manifest.append(f'<item id="ch_{i}" href="{href}" media-type="application/xhtml+xml"/>')
                            spine.append(f'<itemref idref="ch_{i}"/>')

                        manifest.append('<item id="css" href="estilos.css" media-type="text/css"/>')
                        manifest.append('<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>')

                        (base / 'OEBPS' / 'content.opf').write_text(
                            generate_opf_reflowable(
                                book_title or file_path.stem, book_author or "Desconocido", f"id-{time.time()}", manifest, spine, "es",
                                cover_id='cover-image' if cover_img_name else None
                            ), encoding='utf-8')
                        (base / 'OEBPS' / 'nav.xhtml').write_text(generate_nav_reflowable(book_title or file_path.stem, chapters), encoding='utf-8')
                        pack_epub(base, epub_path)
                    success = True
                else:
                    if HAS_TESSERACT: print(T['OCR_LOW_QUALITY'])
                    else: print(T['OCR_NOT_AVAIL'])
                    success = convert_pdf_image_to_epub(
                        file_path, epub_path, T,
                        profile_key=self.profile,
                        split_double=self.split_double,
                        reading_direction=self.reading_direction,
                        remove_blank=self.remove_blank
                    )

            if success and epub_path.exists():
                epub_size = epub_path.stat().st_size
                orig_size = file_path.stat().st_size
                epub_mb = epub_size / (1024 * 1024)
                orig_mb = orig_size / (1024 * 1024)
                diff_size = epub_size - orig_size
                diff_pct = (diff_size / orig_size * 100) if orig_size > 0 else 0

                self.metrics['pdf'] += 1
                self.metrics['total_size'] += epub_size
                self.metrics['total_original_size'] += orig_size

                print(T['SAVED_OK'].format(epub_path.name, epub_mb))
                if diff_size <= 0:
                    saving_pct = abs(diff_pct)
                    print(T['FILE_SIZE_CMP_SAVED'].format(orig_mb, epub_mb, saving_pct))
                else:
                    print(T['FILE_SIZE_CMP_INCREASE'].format(orig_mb, epub_mb, diff_pct))
                print(f"   ⏱️  {time.time()-inicio:.1f}s")

                # Control de política de aumento de tamaño
                if diff_size > 0 and not self.allow_increase:
                    print(T['WARN_SIZE_INCREASE_BLOCKED'].format(epub_mb, orig_mb))
                    print(T['WARN_SIZE_ACTION_BLOCKED'])
                    self.metrics['blocked_size'] += 1
                else:
                    if diff_size > 0:
                        print(T['WARN_SIZE_ACTION_ALLOWED'].format(diff_pct))
                    if file_path.parent.name == 'ORIGINAL':
                        # El archivo original ya está en la carpeta ORIGINAL
                        pass
                    else:
                        try:
                            base_path = Path(self.folder_path)
                            base_dir = base_path.parent if base_path.is_file() else base_path
                            try: rel = file_path.relative_to(base_dir)
                            except ValueError: rel = Path(file_path.name)
                            dest = base_dir / 'ORIGINAL' / rel
                            if file_path.resolve() != dest.resolve():
                                dest.parent.mkdir(parents=True, exist_ok=True)
                                shutil.move(str(file_path), str(dest))
                                print(T['MOVED_OK'].format(rel))
                                self.metrics['moved'] += 1
                        except Exception as e:
                            print(f"   ⚠️ Error al mover: {e}")
            elif not success:
                self.metrics['errors'] += 1

        self.print_summary()
        print(T['SUCCESS_ALL'])

    def print_summary(self):
        T = self.T
        m = self.metrics
        orig_mb = m['total_original_size'] / (1024 * 1024)
        epub_mb = m['total_size'] / (1024 * 1024)
        diff_mb = epub_mb - orig_mb
        diff_pct = (diff_mb / orig_mb * 100) if orig_mb > 0 else 0

        print("\n" + "=" * 68)
        title = T['SUMMARY_TITLE']
        if self.dry_run: title += " [PROYECTADO]"
        print(f"  {title}")
        print("=" * 68)
        print(f"  {T['SUMMARY_COL_TYPE']:<14} {T['SUMMARY_COL_COUNT']:>4}   "
              f"{T['SUMMARY_COL_ORIG']:>10}  {T['SUMMARY_COL_EPUB']:>10}  "
              f"{T['SUMMARY_COL_SAVED']:>18}")
        print("  " + "-" * 64)
        print(f"  {T['SUMMARY_ROW_PDF']:<14} {m['pdf']:>4}   "
              f"{orig_mb:>8.2f} MB  {epub_mb:>8.2f} MB  {diff_mb:>+8.2f} MB ({diff_pct:>+5.1f}%)")
        if m['skipped'] + m['errors'] > 0:
            print(f"  {T['SUMMARY_ROW_SKIP']:<14} {m['skipped'] + m['errors']:>4}")
        if m.get('blocked_size', 0) > 0:
            print(f"  {T['SUMMARY_ROW_BLOCKED']:<14} {m['blocked_size']:>4}   -> Originales retenidos")
        if m['moved'] > 0:
            print(f"  {T['SUMMARY_ROW_MOVED']:<14} {m['moved']:>4}   -> ORIGINAL/")
        print("=" * 68)

    def show_menu(self):
        T = self.T
        while True:
            clear_screen()
            print_banner(T['BANNER_MENU'])
            print(T['ACTIVE_FOLDER'].format(self.folder_path))

            sim_label = T['SIM_LABEL'] if self.dry_run else ""
            print(T['ACTIONS_HEADER'].format(sim_label))

            p_name = DEVICE_PROFILES.get(self.profile, {}).get('name', self.profile)
            subs_state = T['ON'] if self.include_subfolders else T['OFF']
            split_state = T['ON'] if self.split_double else T['OFF']
            dir_state = T['RTL'] if self.reading_direction == 'rtl' else T['LTR']
            blank_state = T['ON'] if self.remove_blank else T['OFF']
            inc_state = T['ON'] if self.allow_increase else T['OFF']

            print(" ╔══════════════════════════════════════════════════════════╗")
            print(f" ║  [ 1 ]  {T['MENU_1'].strip():<48} ║")
            print(f" ║  [ 2 ]  {(T['MENU_2_ON'] if self.dry_run else T['MENU_2_OFF']).strip():<48} ║")
            print(f" ║  [ 3 ]  {T['MENU_3'].strip():<48} ║")
            print(f" ║  [ 4 ]  {T['MENU_4'].format(subs_state).strip():<48} ║")
            print(f" ║  [ 5 ]  {T['MENU_5'].format(p_name)[:48]:<48} ║")
            print(f" ║  [ 6 ]  {T['MENU_6'].format(split_state).strip():<48} ║")
            print(f" ║  [ 7 ]  {T['MENU_7'].format(dir_state)[:48]:<48} ║")
            print(f" ║  [ 8 ]  {T['MENU_8'].format(blank_state).strip():<48} ║")
            print(f" ║  [ 9 ]  {T['MENU_9'].format(inc_state).strip():<48} ║")
            print(" ╟──────────────────────────────────────────────────────────╢")
            print(f" ║  [ 0 ]  {T['MENU_0'].strip():<48} ║")
            print(" ╚══════════════════════════════════════════════════════════╝")

            opt = input(T['SELECT_OPTION']).strip()
            if opt == '1':
                self.run_conversion()
                input(T['PRESS_ENTER'])
            elif opt == '2':
                self.dry_run = not self.dry_run
            elif opt == '3':
                self.select_folder()
            elif opt == '4':
                self.include_subfolders = not self.include_subfolders
            elif opt == '5':
                self.toggle_profile()
            elif opt == '6':
                self.split_double = not self.split_double
            elif opt == '7':
                self.toggle_direction()
            elif opt == '8':
                self.remove_blank = not self.remove_blank
            elif opt == '9':
                self.allow_increase = not self.allow_increase
            elif opt == '0':
                print(T['EXIT_MSG'])
                sys.exit(0)
            else:
                input(T['UNKNOWN_CMD'])

    def start(self):
        T = self.T
        try:
            clear_screen()
            print(T['PROMO_START'])
            print(f"\n{T['PROMO_END']}")
            if input(T['CONTINUE_PROMPT']).strip().upper() not in ('S', 'Y'):
                print(T['GOODBYE'])
                return
            self.select_folder()
            self.show_menu()
        except KeyboardInterrupt:
            print("\n\n(x) Salida forzada.")
            sys.exit(0)

def main():
    parser = argparse.ArgumentParser(description="PDF to EPUB Converter")
    parser.add_argument("-i", "--input", help="Ruta de la carpeta a procesar")
    parser.add_argument("-p", "--profile", choices=list(DEVICE_PROFILES.keys()), default="default", help="Perfil de dispositivo")
    parser.add_argument("--subfolders", action="store_true", help="Incluir subcarpetas")
    parser.add_argument("--split-double", action="store_true", help="Dividir páginas dobles en dos")
    parser.add_argument("--direction", choices=["ltr", "rtl"], default="ltr", help="Dirección de lectura: ltr o rtl")
    parser.add_argument("--remove-blank", action="store_true", default=True, help="Eliminar páginas en blanco o en negro (activado por defecto)")
    parser.add_argument("--no-remove-blank", dest="remove_blank", action="store_false", help="No eliminar páginas en blanco o en negro")
    parser.add_argument("--allow-increase", action="store_true", default=False, help="Permitir aumento de tamaño y traslado a ORIGINAL/")
    parser.add_argument("--no-allow-increase", dest="allow_increase", action="store_false", help="Bloquear traslado si el archivo aumenta de tamaño")
    parser.add_argument("--overwrite", "--force", action="store_true", default=False, help="Sobrescribir EPUBs existentes")
    parser.add_argument("--min-size", type=float, default=0.0, help="Tamaño mínimo en MB para procesar un archivo")
    parser.add_argument("--exclude", nargs="*", default=[], help="Nombres de subcarpetas a excluir del proceso")
    parser.add_argument("--dry-run", action="store_true", help="Modo simulación")

    args = parser.parse_args()
    T = TEXTS[get_ui_language()]

    if args.input:
        app = PDFtoEPUBApp(
            T, folder=args.input, profile=args.profile, dry_run=args.dry_run,
            subfolders=args.subfolders, split_double=args.split_double, reading_dir=args.direction,
            remove_blank=args.remove_blank, allow_increase=args.allow_increase, overwrite=args.overwrite,
            min_size_mb=args.min_size, exclude_dirs=args.exclude
        )
        app.run_conversion()
    else:
        app = PDFtoEPUBApp(T)
        app.start()

if __name__ == "__main__":
    main()
