import os
import re
import shutil
import unicodedata
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from difflib import SequenceMatcher
from typing import Optional, Tuple, Dict, Any, List, Union

from .utils import (
    logger, ask_yes_no, COMMON_TEXTS,
    get_epub_metadata_cached, update_epub_author_metadata,
    metadata_cache, find_epub_files, print_progress, load_config
)

# =========================================================
# CONFIGURACIÓN
# =========================================================

CARPETA_ORIGINAL = "ORIGINAL"
CARPETA_DOUBT = "DOUBT"

# =========================================================
# CLASE RENAMER
# =========================================================

class RenamerModule:
    def __init__(self):
        pass

    def _get_metadata(self, epub_path: Union[str, Path]) -> Tuple[Optional[str], Optional[str]]:
        # 1. Extracción con caché persistente y fallback ZIP + OPF directo
        title, author = get_epub_metadata_cached(epub_path)
        if title or author:
            return (title or "").strip(), (author or "").strip()

        # 2. Fallback a ebooklib si el parser directo no extrajo nada
        try:
            from ebooklib import epub
            book = epub.read_epub(str(epub_path))
            title = ""
            author = ""
            if book.get_metadata('DC', 'title'):
                title = book.get_metadata('DC', 'title')[0][0]
            if book.get_metadata('DC', 'creator'):
                author = book.get_metadata('DC', 'creator')[0][0]
            if title or author:
                metadata_cache.set(epub_path, title, author)
            return title.strip(), author.strip()
        except Exception:
            return None, None

    def _clean_filename(self, nombre: str) -> str:
        """Elimina caracteres inválidos para nombres de archivo y normaliza espacios."""
        nombre = re.sub(r'[\\/:"*?<>|_\-]+', ' ', nombre)
        return ' '.join(nombre.split()).strip()

    def _is_various_authors(self, name: Optional[str]) -> bool:
        """Detecta si el autor representa una obra colectiva / varios autores."""
        if not name:
            return False
        norm = unicodedata.normalize('NFKD', name).encode('ASCII', 'ignore').decode('utf-8').lower()
        norm = re.sub(r'[^a-z0-9]', '', norm)
        patterns = {
            'vvaa', 'varios', 'variosautores', 'autoresvarios',
            'variosautoresas', 'autoresasvarios', 'various', 'variousauthors',
            'colectivo', 'autorcolectivo', 'grupo', 'antologia'
        }
        return norm in patterns

    def _invert_name(self, name: str) -> str:
        """Convierte 'Nombre Apellido' en 'Apellido, Nombre', respetando si ya tiene coma o si es VV.AA."""
        if not name:
            return name
        if self._is_various_authors(name):
            return "VV.AA."
        if ',' in name:
            return name
        parts = name.split()
        if len(parts) > 1:
            return f"{parts[-1]}, {' '.join(parts[:-1])}"
        return name

    def _deduplicate_extras(self, extras_string: str, existing_text: str = "") -> str:
        """Deduplica etiquetas y evita las que ya estén en el texto base."""
        if not extras_string:
            return extras_string

        norm_existing = unicodedata.normalize('NFKD', existing_text.lower()).encode('ASCII', 'ignore').decode('utf-8')
        tags = re.findall(r"[\[\(].*?[\]\)]", extras_string)
        unique_tags = []
        seen_normalized = []

        for tag in tags:
            norm = unicodedata.normalize('NFKD', tag.lower()).encode('ASCII', 'ignore').decode('utf-8')
            if norm in norm_existing:
                continue

            is_dupe = False
            for seen in seen_normalized:
                if norm == seen or SequenceMatcher(None, norm, seen).ratio() > 0.85:
                    is_dupe = True
                    break
            if not is_dupe:
                unique_tags.append(tag)
                seen_normalized.append(norm)

        return " ".join(unique_tags)

    def _extract_extras(self, original_stem: str) -> Tuple[str, str, str]:
        """
        Extrae las etiquetas extra ([v2], [Calibre], etc.) del nombre original,
        separando las que están a la izquierda y a la derecha del texto base.
        Retorna: (base_text, extras_izq, extras_der)
        """
        base = re.sub(r"[\[\(].*?[\]\)]", "", original_stem).strip()
        base_escaped = re.escape(base)

        extras_izq = ""
        left_match = re.search(r"^(.*?)" + base_escaped, original_stem)
        if left_match:
            extras_izq = " ".join(re.findall(r"[\[\(].*?[\]\)]", left_match.group(1))).strip()

        extras_der = ""
        right_match = re.search(base_escaped + r"(.*?)$", original_stem)
        if right_match:
            extras_der = " ".join(re.findall(r"[\[\(].*?[\]\)]", right_match.group(1))).strip()

        return base, extras_izq, extras_der

    def _construct_new_name(self, author: Optional[str], title: Optional[str], original_stem: str) -> Optional[str]:
        """Construye el nombre: [extras_izq] Apellido, Nombre - Titulo [extras_der].epub"""
        if not author or not title:
            return None

        base_metadata = f"{author} {title}"
        _, extras_izq, extras_der = self._extract_extras(original_stem)

        extras_izq = self._deduplicate_extras(extras_izq, base_metadata)
        extras_der = self._deduplicate_extras(extras_der, base_metadata)

        author_clean = self._clean_filename(self._invert_name(author))
        title_clean = self._clean_filename(title)
        # Eliminar signos '¿'/'¡' huérfanos en Windows si desapareció '?'/'!'
        if "¿" in title_clean and "?" not in title_clean:
            title_clean = title_clean.replace("¿", "").strip()
        if "¡" in title_clean and "!" not in title_clean:
            title_clean = title_clean.replace("¡", "").strip()

        new_name = f"{author_clean} - {title_clean}"
        if extras_izq:
            new_name = f"{extras_izq} {new_name}"
        if extras_der:
            new_name = f"{new_name} {extras_der}"

        # Control de longitud segura para rutas Windows (<=255 chars)
        if len(new_name) > 205:
            new_name = new_name[:205].rstrip(" .,-")

        return new_name + ".epub"

    def analyze(self, folder_path: Union[str, Path], limit: Optional[int] = None, recursive: Optional[bool] = None, epubs: Optional[List[Path]] = None) -> Dict[str, Any]:
        """
        Analiza la carpeta y cuenta cuántos archivos necesitan renombrado.
        Retorna: dict con estadísticas
        """
        if epubs is None:
            cfg = load_config()
            is_rec = recursive if recursive is not None else cfg.get('recursive_scan', False)
            epubs = find_epub_files(folder_path, recursive=is_rec)
        total = len(epubs)
        needs_rename = 0

        pattern = re.compile(r"(?:.+, .+|VV\.AA\.) - .+\.epub", re.IGNORECASE)

        items_to_check = epubs if limit is None else epubs[:limit]
        for f in items_to_check:
            if not pattern.match(f.name):
                needs_rename += 1

        if limit and limit < total:
            ratio = needs_rename / limit if limit > 0 else 0
            estimated_needs_rename = int(total * ratio)
            desc = f"archivos con nombre incorrecto (muestra de {limit})"
        else:
            estimated_needs_rename = needs_rename
            desc = "archivos con nombre incorrecto"

        return {
            "total_files": total,
            "needs_action": estimated_needs_rename,
            "description": desc
        }

    def run(self, folder_path: Union[str, Path], dry_run: bool = False, recursive: Optional[bool] = None) -> None:
        cfg = load_config()
        is_rec = recursive if recursive is not None else cfg.get('recursive_scan', False)
        folder = Path(folder_path)
        original_path = folder / CARPETA_ORIGINAL
        doubt_path = folder / CARPETA_DOUBT

        if dry_run:
            print("\n[SIMULACIÓN] Modo Dry-Run activo. No se moverá ningún archivo.\n")

        epubs = find_epub_files(folder, recursive=is_rec)
        if not epubs:
            logger.log("No EPUBs found.")
            print("No se encontraron archivos EPUB en la carpeta.")
            return

        rec_str = " (recursivo)" if is_rec else ""
        logger.log(f"Iniciando renombrado de {len(epubs)} archivos{rec_str}...")
        print(f"Extrayendo metadatos de {len(epubs)} archivos con caché...")

        def _process_one(f: Path):
            try:
                title, author = self._get_metadata(f)

                name_author = ""
                name_title = ""
                base, _, _ = self._extract_extras(f.stem)
                if " - " in base:
                    parts = base.split(" - ", 1)
                    part_a = parts[0].strip()
                    part_b = parts[1].strip()
                    # Heurística para detectar Título - Autor en nombres de archivo
                    if (',' in part_b and ',' not in part_a) or self._is_various_authors(part_b):
                        name_author = part_b
                        name_title = part_a
                    else:
                        name_author = part_a
                        name_title = part_b

                if not title or not author:
                    author = author or name_author
                    title = title or name_title

                is_various = (
                    self._is_various_authors(author) or
                    self._is_various_authors(name_author) or
                    self._is_various_authors(f.stem)
                )

                if is_various:
                    author = "VV.AA."
                    if not title:
                        title = name_title or base

                if _build_epl_name is not None and (title or author):
                    meta_dict = {
                        "title": title or "",
                        "authors": ["VV.AA."] if is_various else ([author] if author else []),
                    }
                    new_name = _build_epl_name(f, meta_dict, _audit_cfg) or self._construct_new_name(author, title, f.stem)
                else:
                    new_name = self._construct_new_name(author, title, f.stem)
                return (f, new_name, is_various, None)
            except Exception as e:
                return (f, None, False, e)

        # Cargar motor unificado ePubLibre completo + diario acumulativo
        _build_epl_name = None
        _update_journal = None
        _audit_cfg: Dict[str, Any] = {}
        try:
            from .audit_bridge import AUDIT_AVAILABLE
            if AUDIT_AVAILABLE:
                from audit_modules.utils import load_config as _load_audit_cfg
                from norm_modules.fix_library import build_normalized_filename as _build_epl_name
                from norm_modules.safe_io import update_original_journal as _update_journal
                _audit_cfg = _load_audit_cfg()
        except Exception:
            pass

        workers = min(16, (os.cpu_count() or 4) * 2)
        with ThreadPoolExecutor(max_workers=workers) as executor:
            items = list(executor.map(_process_one, epubs))

        metadata_cache.save()

        count_ok = 0
        count_doubt = 0
        count_err = 0
        vvaa_to_update: List[Path] = []
        journal_entries: List[Dict[str, str]] = []

        total_items = len(items)
        print(f"Aplicando renombrado y copias de seguridad...")

        for idx, (f, new_name, is_various, err) in enumerate(items, 1):
            if idx % 50 == 0 or idx == total_items:
                print_progress(idx, total_items, prefix="Progreso:", suffix=f"{count_ok} ren")

            if err:
                logger.log(f"Error processing {f.name}: {err}")
                print(f"\n  [Error] {f.name}: {err}")
                count_err += 1
                continue

            try:
                if new_name:
                    parent_dir = f.parent
                    dest = parent_dir / new_name
                    target_file = f

                    if new_name == f.name:
                        if is_various:
                            if dry_run:
                                logger.log(f"Simulacion: ya correcto, actualizar OPF a VV.AA.: {f.name}")
                            else:
                                try:
                                    rel_v = f.resolve().relative_to(folder.resolve())
                                except ValueError:
                                    rel_v = Path(f.name)
                                b_dest = original_path / rel_v
                                if not b_dest.exists():
                                    b_dest.parent.mkdir(parents=True, exist_ok=True)
                                    shutil.copy2(str(f), str(b_dest))
                                vvaa_to_update.append(f)
                        else:
                            logger.file_only(f"Already correct: {f.name}")
                    else:
                        if dest.exists() and dest.resolve() != f.resolve():
                            logger.log(f"Skip collision (dest exists): {f.name} -> {new_name}")
                            continue
                        if dry_run:
                            vvaa_note = " y actualizar metadatos OPF a 'VV.AA.'" if is_various else ""
                            print(f"\n  [SIMULACIÓN] Renombrar: '{f.name}' → '{new_name}' (backup en {CARPETA_ORIGINAL}/){vvaa_note}")
                        else:
                            # 1. Copiar el original a ORIGINAL/ preservando el árbol de subcarpetas
                            try:
                                rel_p = f.resolve().relative_to(folder.resolve())
                            except ValueError:
                                rel_p = Path(f.name)
                            backup_dest = original_path / rel_p
                            if not backup_dest.exists():
                                backup_dest.parent.mkdir(parents=True, exist_ok=True)
                                shutil.copy2(str(f), str(backup_dest))
                            # 2. Renombrar el archivo en su propia subcarpeta
                            f.rename(dest)
                            target_file = dest
                            journal_entries.append({"original_path": str(f), "final_path": str(dest)})
                            logger.file_only(f"Renamed: {rel_p} -> {new_name} (Backup in {CARPETA_ORIGINAL}/{rel_p})")

                            if is_various:
                                vvaa_to_update.append(target_file)
                        count_ok += 1
                else:
                    try:
                        rel_d = f.resolve().relative_to(folder.resolve())
                    except ValueError:
                        rel_d = Path(f.name)
                    dest = doubt_path / rel_d
                    if dry_run:
                        print(f"\n  [SIMULACIÓN] Sin metadatos -> DOUBT: '{rel_d}'")
                    else:
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(f), str(dest))
                        logger.file_only(f"Doubt (No metadata): {rel_d}")
                    count_doubt += 1
            except Exception as e:
                logger.log(f"Error processing {f.name}: {e}")
                print(f"\n  [Error] {f.name}: {e}")
                count_err += 1

        # Paralelización de actualización de metadatos OPF a VV.AA.
        count_vvaa_meta = 0
        if vvaa_to_update and not dry_run:
            print(f"\nActualizando metadatos OPF a 'VV.AA.' en {len(vvaa_to_update)} libros (en paralelo)...")
            workers_opf = min(16, (os.cpu_count() or 4) * 2)
            with ThreadPoolExecutor(max_workers=workers_opf) as executor:
                futures = {executor.submit(update_epub_author_metadata, book, "VV.AA."): book for book in vvaa_to_update}
                done_count = 0
                for fut in as_completed(futures):
                    done_count += 1
                    print_progress(done_count, len(vvaa_to_update), prefix="OPF VV.AA.:")
                    if fut.result():
                        count_vvaa_meta += 1

            metadata_cache.save()

        if journal_entries and not dry_run and _update_journal is not None:
            _update_journal(
                folder,
                {
                    "meta": {"folder": str(folder.resolve()), "mode": "in_place", "dry_run": False},
                    "entries": journal_entries,
                    "duplicates_moved": [],
                },
                backup_dir_name=CARPETA_ORIGINAL,
            )

        vvaa_msg = f", {count_vvaa_meta} libros actualizados internamente a 'VV.AA.'" if count_vvaa_meta > 0 else ""
        if dry_run:
            print(f"\n[SIMULACIÓN] Resultado: {count_ok} se renombrarían, {count_doubt} irían a DOUBT, {count_err} errores.")
        else:
            print(f"\nFinalizado. {count_ok} renombrados (originales en '{CARPETA_ORIGINAL}/'){vvaa_msg}, {count_doubt} a DOUBT, {count_err} errores.")

        # Fase integrada: unificación de variantes de autor, prefijos [Serie] y etiquetas basura
        try:
            from .author_unifier import AuthorUnifierModule
            unifier = AuthorUnifierModule()
            print("\nComprobando unificación de autores, prefijos [Serie] y etiquetas basura...")
            unifier.run(
                folder,
                dry_run=dry_run,
                recursive=is_rec,
                backup_originals=True,
                auto_confirm=True,
            )
        except Exception as e:
            logger.log(f"Aviso en unificación integrada de autores: {e}")
            print(f"[Aviso] No se pudo ejecutar la unificación de autores integrada: {e}")

    def restore_originals(self, folder_path: Union[str, Path], dry_run: bool = False) -> None:
        """
        Restaura los archivos originales respaldados en ORIGINAL/ preservando exactamente
        su árbol de subcarpetas (compatible con Renombrar, Optimizar y Normalizar).
        """
        folder = Path(folder_path).resolve()
        original_path = folder / CARPETA_ORIGINAL

        if not original_path.exists():
            print(f"No existe la carpeta de respaldo '{CARPETA_ORIGINAL}/' en {folder}.")
            return

        # Si existe norm_journal.json de EPUBNorm, usar su restaurador acumulativo completo
        norm_journal = original_path / "norm_journal.json"
        if norm_journal.is_file():
            try:
                from .audit_bridge import AUDIT_AVAILABLE
                if AUDIT_AVAILABLE:
                    from norm_modules.safe_io import restore_from_original_folder
                    res = restore_from_original_folder(folder, backup_dir_name=CARPETA_ORIGINAL, dry_run=dry_run)
                    print(
                        f"\nDeshacer ({'SIMULACIÓN' if dry_run else 'OK'}): "
                        f"{res['restored']} originales restaurados, {res['removed_renamed']} renombrados limpiados, "
                        f"{res['restored_dupes']} duplicados devueltos, {len(res['errors'])} errores."
                    )
                    return
            except Exception:
                pass

        backups = [f for f in original_path.rglob("*.epub") if f.is_file()]
        if not backups:
            print(f"La carpeta '{CARPETA_ORIGINAL}/' está vacía. No hay archivos para restaurar.")
            return

        print(f"\nSe encontraron {len(backups)} libros en '{CARPETA_ORIGINAL}/' (incluyendo subcarpetas).")
        if dry_run:
            print(f"[SIMULACIÓN] Se restaurarían {len(backups)} archivos a su ubicación exacta en {folder}.\n")
            for b in backups[:10]:
                print(f"  - Restauraría: {b.relative_to(original_path)}")
            if len(backups) > 10:
                print(f"  ... y {len(backups)-10} más.")
            return

        if not ask_yes_no(f"¿Deseas restaurar los {len(backups)} archivos originales a sus carpetas exactas?"):
            print("Operación de restauración cancelada.")
            return

        restored_count = 0
        err_count = 0

        for idx, b in enumerate(backups, 1):
            rel = b.relative_to(original_path)
            dest = folder / rel
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(b), str(dest))
                restored_count += 1
                logger.log(f"Restored original: {rel} -> {dest}")
            except Exception as e:
                err_count += 1
                logger.log(f"Error restoring {rel}: {e}")
                print(f"  [Error restaurando] {rel}: {e}")
            if idx % 20 == 0 or idx == len(backups):
                print_progress(idx, len(backups), prefix="Restaurando:")

        print(f"\nRestauración completada: {restored_count} libros restaurados, {err_count} errores.")
        # Limpiar subcarpetas vacías de abajo hacia arriba
        for dirpath, dirnames, filenames in os.walk(original_path, topdown=False):
            if not dirnames and not filenames:
                try:
                    Path(dirpath).rmdir()
                except Exception:
                    pass
        if not original_path.exists():
            print(f"Carpeta '{CARPETA_ORIGINAL}/' vaciada y eliminada.")

    def run_various_authors(self, folder_path: Union[str, Path], dry_run: bool = False) -> None:
        """
        [LEGACY / DEPRECATED] Esta función ya no se llama desde el menú principal.
        La lógica de VV.AA. está integrada en run(). Se conserva por compatibilidad.
        """
        self.run(folder_path, dry_run=dry_run)
