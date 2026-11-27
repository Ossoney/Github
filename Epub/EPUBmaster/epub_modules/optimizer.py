import os
import shutil
import zipfile
import re
import posixpath
import warnings
import xml.etree.ElementTree as ET
from io import BytesIO
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor, as_completed
from typing import Optional, Tuple, Dict, Any, List, Set, Union
from PIL import Image, UnidentifiedImageError

# Silenciar advertencias internas de Pillow (ej. UserWarning de paletas con transparencia)
warnings.filterwarnings("ignore", category=UserWarning, module="PIL")

from .utils import (
    logger, ask_yes_no, find_epub_files, find_epub_files_with_sizes, print_progress,
    load_config, safe_replace, EXCLUDED_DIRS
)
from .audit_bridge import is_protected_drm_or_fixed_layout, verify_candidate_epub

# =========================================================
# CONFIGURACIÓN (con valores por defecto leídos de config.json)
# =========================================================

_CFG = load_config()
QUALITY_COMPRESSION = int(_CFG.get("quality_compression", 75))
MAX_IMAGE_WIDTH = int(_CFG.get("max_image_width", 1000))
IMAGE_EXTENSIONS = ('.jpg', '.jpeg', '.png', '.gif', '.bmp', '.tiff')
TEXT_EXTENSIONS = ('.xhtml', '.html', '.htm', '.css')

# =========================================================
# FUNCIONES DE PROCESAMIENTO (A NIVEL DE MÓDULO PARA MULTIPROCESSING)
# =========================================================

def _optimize_image_data(image_data: bytes) -> Tuple[bytes, int]:
    original_size = len(image_data)
    try:
        img_input = BytesIO(image_data)
        img = Image.open(img_input)
        
        # Si es imagen en modo Paleta ('P') con transparencia en bytes,
        # convertirla a 'RGBA' evita el UserWarning de Pillow y conserva el canal alfa.
        if img.mode == 'P' and 'transparency' in img.info:
            img = img.convert('RGBA')

        width, height = img.size
        if width > MAX_IMAGE_WIDTH:
            scale = MAX_IMAGE_WIDTH / width
            new_height = int(height * scale)
            img = img.resize((MAX_IMAGE_WIDTH, new_height), Image.LANCZOS)
        
        output = BytesIO()
        fmt = (img.format or "").upper()
        if img.mode == 'CMYK':
            img = img.convert('RGB')

        if fmt in ('PNG', 'GIF', 'BMP', 'TIFF'):
            if img.mode not in ('RGBA', 'LA', 'P'):
                img = img.convert('RGB')
                img.save(output, format='JPEG', quality=QUALITY_COMPRESSION, optimize=True)
            else:
                img.save(output, format='PNG', optimize=True)
        else:
            if img.mode in ('RGBA', 'LA', 'P'):
                img.save(output, format='PNG', optimize=True)
            else:
                if img.mode != 'RGB':
                    img = img.convert('RGB')
                img.save(output, format='JPEG', quality=QUALITY_COMPRESSION, optimize=True)
        
        new_data = output.getvalue()
        if len(new_data) < original_size:
            return new_data, len(new_data)
        return image_data, original_size
    except (UnidentifiedImageError, Exception):
        return image_data, original_size

def _minify_text_data(text_data: bytes) -> Tuple[bytes, int]:
    try:
        text = text_data.decode('utf-8')
        text = re.sub(r'<!--.*?-->', '', text, flags=re.DOTALL)
        text = re.sub(r'/\*.*?\*/', '', text, flags=re.DOTALL)
        text = re.sub(r'\s{2,}', ' ', text)
        new_data = text.strip().encode('utf-8')
        if len(new_data) < len(text_data):
            return new_data, len(new_data)
    except Exception:
        pass
    return text_data, len(text_data)

def _is_solid_color_image(image_data: bytes) -> bool:
    """
    Detecta si una imagen es lisa completamente blanca, negra o transparente.
    Retorna True si es sólida/vacía, False en caso contrario.
    """
    try:
        im = Image.open(BytesIO(image_data))
        if im.mode == 'P' and 'transparency' in im.info:
            im = im.convert('RGBA')
        if im.mode == 'RGBA':
            extrema = im.getextrema()
            if extrema[3] == (0, 0):  # 100% transparente
                return True
        im_rgb = im.convert('RGB')
        r, g, b = im_rgb.getextrema()
        if r[1] <= 8 and g[1] <= 8 and b[1] <= 8:
            return True
        if r[0] >= 248 and g[0] >= 248 and b[0] >= 248:
            return True
        return False
    except Exception:
        return False

def _detect_empty_or_solid_pages(zin: zipfile.ZipFile, opf_rel: str) -> Set[str]:
    """
    Identifica archivos de página XHTML/HTML vacíos o con solo una imagen sólida (blanca/negra).
    Protege siempre las páginas de portada.
    """
    try:
        opf_data = zin.read(opf_rel)
        root = ET.fromstring(opf_data)
    except Exception:
        return set()

    manifest_items = {}
    cover_ids = set()

    for elem in root.iter():
        if elem.tag.endswith('item') and not elem.tag.endswith('itemref'):
            item_id = elem.attrib.get('id', '')
            href = elem.attrib.get('href', '')
            media_type = elem.attrib.get('media-type', '')
            props = elem.attrib.get('properties', '')
            manifest_items[item_id] = {'href': href, 'media_type': media_type, 'id': item_id}
            if 'cover' in props.lower() or 'cover' in item_id.lower() or 'portada' in href.lower() or 'cover' in href.lower():
                cover_ids.add(item_id)
        elif elem.tag.endswith('meta'):
            if elem.attrib.get('name') == 'cover':
                cover_ids.add(elem.attrib.get('content', ''))

    opf_dir = posixpath.dirname(opf_rel)
    zip_names = set(zin.namelist())
    pages_to_remove: Set[str] = set()

    for item_id, item_info in manifest_items.items():
        if item_info['media_type'] not in ('application/xhtml+xml', 'text/html'):
            continue
        if item_id in cover_ids:
            continue

        raw_href = item_info['href']
        zip_path = posixpath.normpath(posixpath.join(opf_dir, raw_href)) if opf_dir else raw_href
        if zip_path not in zip_names:
            continue

        base_name = posixpath.basename(zip_path).lower()
        if 'cover' in base_name or 'portada' in base_name:
            continue

        try:
            content = zin.read(zip_path).decode('utf-8', errors='replace')
            body_match = re.search(r'<body[^>]*>(.*?)</body>', content, re.DOTALL | re.IGNORECASE)
            body_content = body_match.group(1) if body_match else content

            text_only = re.sub(r'<[^>]+>', ' ', body_content)
            text_only = re.sub(r'&(?:nbsp|#160|#xa0);', ' ', text_only, flags=re.IGNORECASE)
            text_only = re.sub(r'&\w+;', ' ', text_only).strip()

            img_srcs = []
            for m in re.finditer(r'<img\b[^>]*\bsrc=[\'"]([^\'"]+)[\'"]', body_content, re.IGNORECASE):
                img_srcs.append(m.group(1))
            for m in re.finditer(r'<image\b[^>]*\b(?:xlink:href|href)=[\'"]([^\'"]+)[\'"]', body_content, re.IGNORECASE):
                img_srcs.append(m.group(1))

            if not text_only and not img_srcs:
                pages_to_remove.add(raw_href)
                continue

            if not text_only and len(img_srcs) == 1:
                img_rel = img_srcs[0]
                page_dir = posixpath.dirname(zip_path)
                img_zip_path = posixpath.normpath(posixpath.join(page_dir, img_rel)) if page_dir else img_rel
                if img_zip_path in zip_names:
                    img_data = zin.read(img_zip_path)
                    if _is_solid_color_image(img_data):
                        pages_to_remove.add(raw_href)

        except Exception:
            continue

    return pages_to_remove

def _clean_empty_pages_references(zin: zipfile.ZipFile, opf_rel: str, pages_to_remove: Set[str]) -> Dict[str, bytes]:
    updated_files: Dict[str, bytes] = {}
    opf_dir = posixpath.dirname(opf_rel)

    # 1. Actualizar OPF
    try:
        opf_text = zin.read(opf_rel).decode('utf-8', errors='replace')
        root = ET.fromstring(opf_text.encode('utf-8'))

        href_to_id = {}
        for elem in root.iter():
            if elem.tag.endswith('item') and not elem.tag.endswith('itemref'):
                h = elem.attrib.get('href', '')
                i = elem.attrib.get('id', '')
                if h and i:
                    href_to_id[h] = i

        removed_ids = set()
        for href in pages_to_remove:
            if href in href_to_id:
                removed_ids.add(href_to_id[href])

        for item_id in removed_ids:
            pattern_item = re.compile(
                rf'\s*<[^:>]*:?item\b[^>]*\bid=[\x22\x27]{re.escape(item_id)}[\x22\x27][^>]*>(?:</[^:>]*:?item>)?',
                re.IGNORECASE
            )
            opf_text = pattern_item.sub('', opf_text)

            pattern_itemref = re.compile(
                rf'\s*<[^:>]*:?itemref\b[^>]*\bidref=[\x22\x27]{re.escape(item_id)}[\x22\x27][^>]*>(?:</[^:>]*:?itemref>)?',
                re.IGNORECASE
            )
            opf_text = pattern_itemref.sub('', opf_text)

        updated_files[opf_rel] = opf_text.encode('utf-8')
    except Exception:
        pass

    # 2. Actualizar NCX (Tabla de contenidos)
    ncx_name = None
    for n in zin.namelist():
        if n.lower().endswith('.ncx'):
            ncx_name = n
            break

    if ncx_name:
        try:
            ncx_data = zin.read(ncx_name)
            ncx_root = ET.fromstring(ncx_data)
            ncx_dir = posixpath.dirname(ncx_name)

            target_srcs = set()
            for href in pages_to_remove:
                abs_page = posixpath.normpath(posixpath.join(opf_dir, href)) if opf_dir else href
                rel_to_ncx = posixpath.relpath(abs_page, ncx_dir) if ncx_dir else abs_page
                target_srcs.add(href)
                target_srcs.add(posixpath.basename(href))
                target_srcs.add(rel_to_ncx)

            for parent in list(ncx_root.iter()):
                to_remove = []
                for child in list(parent):
                    if child.tag.endswith('navPoint'):
                        for sub in child:
                            if sub.tag.endswith('content'):
                                src = sub.attrib.get('src', '').split('#')[0]
                                if src in target_srcs:
                                    to_remove.append(child)
                                    break
                for ch in to_remove:
                    sub_nps = [x for x in list(ch) if x.tag.endswith('navPoint')]
                    idx = list(parent).index(ch)
                    parent.remove(ch)
                    for s in reversed(sub_nps):
                        parent.insert(idx, s)

            # Renumerar playOrder secuencialmente para no dejar huecos (TOC-005)
            for idx_po, np_el in enumerate((e for e in ncx_root.iter() if e.tag.endswith('navPoint')), 1):
                np_el.set('playOrder', str(idx_po))

            updated_files[ncx_name] = ET.tostring(ncx_root, encoding='utf-8')
        except Exception:
            pass

    return updated_files

def _optimize_single_epub(
    epub_path_str: str,
    root_dir_str: Optional[str] = None,
    backup_originals: bool = True,
) -> Tuple[str, str, int, int, float, int, Optional[str]]:
    """
    Optimiza un archivo EPUB de forma aislada.
    Retorna: (status, filename, original_size, saved_bytes, pct, pages_removed_count, err_msg)
    """
    epub_path = Path(epub_path_str)
    new_epub_path = epub_path.with_suffix(".opt")

    try:
        original_size = epub_path.stat().st_size

        with zipfile.ZipFile(epub_path, 'r') as zin:
            zip_names = set(zin.namelist())
            names_low = {n.lower(): n for n in zip_names}

            # Guardia anti-DRM directa sobre el ZIP ya abierto (evita doble apertura)
            if "meta-inf/rights.xml" in names_low:
                return ('skip', epub_path.name, original_size, 0, 0.0, 0, None)
            if "meta-inf/encryption.xml" in names_low:
                enc_txt = zin.read(names_low["meta-inf/encryption.xml"]).decode("utf-8", errors="ignore").lower()
                if ("aes128" in enc_txt or "aes256" in enc_txt) or (
                    "encrypteddata" in enc_txt and "embedding" not in enc_txt and "adobe.com/adept/xml/enc" not in enc_txt
                ):
                    return ('skip', epub_path.name, original_size, 0, 0.0, 0, None)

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
                for name in zip_names:
                    if name.lower().endswith('.opf'):
                        opf_rel = name
                        break

            # Guardia maquetación fija (pre-paginated)
            if opf_rel and opf_rel in zip_names:
                opf_low = zin.read(opf_rel).decode("utf-8", errors="ignore").lower()
                if "pre-paginated" in opf_low or 'name="fixed-layout"' in opf_low:
                    return ('skip', epub_path.name, original_size, 0, 0.0, 0, None)

            pages_to_remove = set()
            blank_zip_paths = set()
            updated_meta_files = {}

            if opf_rel and opf_rel in zip_names:
                pages_to_remove = _detect_empty_or_solid_pages(zin, opf_rel)
                if pages_to_remove:
                    opf_dir = posixpath.dirname(opf_rel)
                    for href in pages_to_remove:
                        z_path = posixpath.normpath(posixpath.join(opf_dir, href)) if opf_dir else href
                        blank_zip_paths.add(z_path)
                    updated_meta_files = _clean_empty_pages_references(zin, opf_rel, pages_to_remove)

            with zipfile.ZipFile(new_epub_path, 'w', zipfile.ZIP_DEFLATED) as zout:
                if 'mimetype' in zip_names:
                    zout.writestr('mimetype', zin.read('mimetype'), compress_type=zipfile.ZIP_STORED)
                
                for item in zin.infolist():
                    if item.filename == 'mimetype':
                        continue
                    if item.filename in blank_zip_paths:
                        continue
                    if item.filename in updated_meta_files:
                        zout.writestr(item.filename, updated_meta_files[item.filename])
                        continue

                    data = zin.read(item)
                    ext = os.path.splitext(item.filename)[1].lower()
                    
                    if ext in IMAGE_EXTENSIONS:
                        data, _ = _optimize_image_data(data)
                    elif ext in TEXT_EXTENSIONS:
                        data, _ = _minify_text_data(data)
                    
                    zout.writestr(item.filename, data)
        
        new_size = new_epub_path.stat().st_size
        removed_count = len(blank_zip_paths)
        if new_size < original_size or removed_count > 0:
            # Puerta anti-regresión (verifier.py): si empeora el EPUB, abortar y dejar el original intacto
            passed, _ = verify_candidate_epub(epub_path, new_epub_path)
            if not passed:
                if new_epub_path.exists():
                    try:
                        os.chmod(new_epub_path, 0o666)
                        new_epub_path.unlink()
                    except Exception:
                        pass
                return ('skip', epub_path.name, original_size, 0, 0.0, 0, None)
            if backup_originals and root_dir_str:
                try:
                    root_p = Path(root_dir_str).resolve()
                    rel_b = epub_path.resolve().relative_to(root_p)
                    backup_dest = root_p / "ORIGINAL" / rel_b
                    if not backup_dest.exists():
                        backup_dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(str(epub_path), str(backup_dest))
                except Exception:
                    pass
            safe_replace(new_epub_path, epub_path)
            saved = max(0, original_size - new_size)
            pct = (saved / original_size) * 100 if original_size > 0 else 0
            return ('ok', epub_path.name, original_size, saved, pct, removed_count, None)
        else:
            if new_epub_path.exists():
                try:
                    os.chmod(new_epub_path, 0o666)
                    new_epub_path.unlink()
                except Exception:
                    pass
            return ('skip', epub_path.name, original_size, 0, 0.0, 0, None)
            
    except zipfile.BadZipFile:
        if new_epub_path.exists():
            try:
                os.chmod(new_epub_path, 0o666)
                new_epub_path.unlink()
            except Exception:
                pass
        return ('err', epub_path.name, 0, 0, 0.0, 0, "archivo ZIP corrupto")
    except Exception as e:
        if new_epub_path.exists():
            try:
                os.chmod(new_epub_path, 0o666)
                new_epub_path.unlink()
            except Exception:
                pass
        return ('err', epub_path.name, 0, 0, 0.0, 0, str(e))

# =========================================================
# CLASE OPTIMIZER
# =========================================================

class OptimizerModule:
    def __init__(self):
        pass

    def analyze(
        self,
        folder_path: Union[str, Path],
        threshold_mb: float = 2.0,
        recursive: Optional[bool] = None,
        epubs: Optional[List[Path]] = None,
        epub_sizes: Optional[List[Tuple[Path, int]]] = None,
    ) -> Dict[str, Any]:
        """
        Analiza la biblioteca de forma instantánea comprobando el tamaño en disco de cada EPUB.
        Usa os.scandir() (sin syscalls stat() extra en Windows) cuando no se pasan tamaños previos.
        """
        threshold_bytes = int(threshold_mb * 1024 * 1024)
        if epub_sizes is not None:
            total = len(epub_sizes)
            heavy_count = sum(1 for _, sz in epub_sizes if sz > threshold_bytes)
        elif epubs is None:
            cfg = load_config()
            is_rec = recursive if recursive is not None else cfg.get('recursive_scan', False)
            pairs = find_epub_files_with_sizes(folder_path, recursive=is_rec)
            total = len(pairs)
            heavy_count = sum(1 for _, sz in pairs if sz > threshold_bytes)
        else:
            total = len(epubs)
            heavy_count = 0
            for f in epubs:
                try:
                    if f.stat().st_size > threshold_bytes:
                        heavy_count += 1
                except OSError:
                    pass

        return {
            "total_files": total,
            "needs_action": heavy_count,
            "description": f"archivos pesados (>{threshold_mb:.0f} MB) optimizables"
        }

    def run(self, folder_path: Union[str, Path], dry_run: bool = False, recursive: Optional[bool] = None, backup_originals: bool = True) -> None:
        cfg = load_config()
        is_rec = recursive if recursive is not None else cfg.get('recursive_scan', False)
        epubs = find_epub_files(folder_path, recursive=is_rec)

        if not epubs:
            print("No se encontraron archivos EPUB en la carpeta.")
            return

        if dry_run:
            print(f"\n[SIMULACIÓN] Modo Simulación activo. No se modificará ningún archivo.\n")
            print(f"Se analizarían {len(epubs)} archivos EPUB:")
            total_potential = 0
            for i, epub_path in enumerate(epubs):
                try:
                    with zipfile.ZipFile(epub_path, 'r') as z:
                        large_imgs = [
                            info for info in z.infolist()
                            if os.path.splitext(info.filename)[1].lower() in IMAGE_EXTENSIONS
                            and info.file_size > 100 * 1024
                        ]
                        if large_imgs:
                            potential_kb = sum(info.file_size for info in large_imgs) / 1024
                            total_potential += potential_kb
                            if len(epubs) <= 100:
                                print(f"  [{i+1}/{len(epubs)}] {epub_path.name}: {len(large_imgs)} imagen(s) grande(s) (~{potential_kb:.0f} KB)")
                        elif len(epubs) <= 100:
                            print(f"  [{i+1}/{len(epubs)}] {epub_path.name}: ya optimizado")
                except Exception as e:
                    print(f"  [{i+1}/{len(epubs)}] {epub_path.name}: error al leer ({e})")
                if len(epubs) > 100 and ((i + 1) % 50 == 0 or i + 1 == len(epubs)):
                    print_progress(i + 1, len(epubs), prefix="Simulando:")
            print(f"\n[SIMULACIÓN] Ahorro potencial estimado: ~{total_potential/1024:.2f} MB")
            return

        folder = Path(folder_path).resolve()
        # Limpieza preventiva de archivos temporales .opt huérfanos (incluyendo subcarpetas en modo recursivo)
        if is_rec:
            for r_dir, d_names, f_names in os.walk(folder):
                d_names[:] = [d for d in d_names if d not in EXCLUDED_DIRS]
                for fn in f_names:
                    if fn.lower().endswith(".opt"):
                        orphan_opt = Path(r_dir) / fn
                        try:
                            os.chmod(orphan_opt, 0o666)
                            orphan_opt.unlink()
                        except Exception:
                            pass
        else:
            for orphan_opt in folder.glob("*.opt"):
                try:
                    os.chmod(orphan_opt, 0o666)
                    orphan_opt.unlink()
                except Exception:
                    pass

        workers = max(1, min(8, os.cpu_count() or 4))
        rec_str = " (recursivo)" if is_rec else ""
        logger.log(f"Iniciando optimización de {len(epubs)} archivos{rec_str} con {workers} procesos en paralelo...")
        print(f"Optimizando {len(epubs)} archivos en paralelo ({workers} procesos de CPU)...")
        
        total_saved = 0
        count_ok = 0
        count_skip = 0
        count_err = 0
        errors_list = []

        total_files = len(epubs)
        completed = 0
        verbose_lines = total_files <= 100
        root_str = str(folder)

        def _handle_result(res_tuple):
            nonlocal completed, count_ok, count_skip, count_err, total_saved
            completed += 1
            status, filename, original_size, saved, pct_saved, removed_count, err_msg = res_tuple
            pages_info = f", {removed_count} pág. vacía(s) eliminada(s)" if removed_count > 0 else ""

            if status == 'ok':
                count_ok += 1
                total_saved += saved
                if verbose_lines:
                    saved_total_mb = total_saved / 1024 / 1024
                    print(f"[{completed}/{total_files}] ✓ {filename} (-{saved/1024:.1f} KB, -{pct_saved:.1f}%{pages_info}) | Total: -{saved_total_mb:.1f} MB")
            elif status == 'skip':
                count_skip += 1
                if verbose_lines:
                    print(f"[{completed}/{total_files}] · {filename} (ya óptimo)")
            else:
                count_err += 1
                errors_list.append(f"{filename}: {err_msg}")
                if verbose_lines:
                    print(f"[{completed}/{total_files}] ✗ {filename} (Error: {err_msg})")

            if not verbose_lines and (completed % 20 == 0 or completed == total_files):
                print_progress(
                    completed,
                    total_files,
                    prefix="Optimizando:",
                    suffix=f"ok={count_ok} -{total_saved / 1024 / 1024:.1f} MB",
                )

        try:
            # Envío por ventanas acotadas para mantener RAM baja incluso con 76.000+ libros
            chunk_win = max(workers * 24, 192)
            with ProcessPoolExecutor(max_workers=workers) as executor:
                for offset in range(0, total_files, chunk_win):
                    batch = epubs[offset : offset + chunk_win]
                    futs = [executor.submit(_optimize_single_epub, str(p), root_str, backup_originals) for p in batch]
                    for future in as_completed(futs):
                        _handle_result(future.result())
        except Exception as e:
            logger.log(f"Aviso multiprocessing: {e}. Procesando secuencialmente...")
            for p in epubs[completed:]:
                _handle_result(_optimize_single_epub(str(p), root_str, backup_originals))
        
        print(f"\n{'='*50}")
        print(f"Optimizados: {count_ok}  |  Sin cambios: {count_skip}  |  Errores: {count_err}")
        print(f"Ahorro total: {total_saved / 1024 / 1024:.2f} MB")
        
        if errors_list:
            print(f"\n[!] Detalle de archivos con errores:")
            for err in errors_list:
                print(f"  - {err}")
            print(f"Consulta el archivo epubmaster.log para más información técnica.")
        print(f"{'='*50}")
