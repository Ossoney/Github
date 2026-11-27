import re
import unicodedata
from pathlib import Path
from difflib import SequenceMatcher
from collections import defaultdict
from typing import Optional, Tuple, Dict, Any, List, Set, Union

from .utils import (
    logger, ask_yes_no, find_epub_files, load_config,
    get_epub_metadata_cached
)
from .audit_bridge import export_dupes_html_reviewer

# =========================================================
# CONFIGURACIÓN
# =========================================================

CARPETA_DUPLICADOS = "POSIBLES_DUPLICADOS"

def _get_similarity_threshold() -> float:
    cfg = load_config()
    return float(cfg.get("umbral_similitud", 0.85))

# =========================================================
# FUNCIONES AUXILIARES DE NORMALIZACIÓN RÁPIDA Y SIMÉTRICA
# =========================================================

def _canonical_key(text: Optional[str]) -> str:
    """
    Genera una clave canónica ultrarrápida:
    - Elimina texto entre paréntesis y corchetes (notas, ediciones, versiones).
    - Normaliza acentos/tildes y convierte a minúsculas.
    - Quita espacios y caracteres de puntuación.
    Ej: 'Hijos de Dune (Edición ilustrada)' -> 'hijosdedune'
    """
    if not text:
        return ""
    text = re.sub(r'[\(\[].*?[\)\]]', '', text)
    norm = unicodedata.normalize('NFKD', text).encode('ASCII', 'ignore').decode('utf-8').lower()
    return re.sub(r'[^a-z0-9]', '', norm)

def _normalize_words(text: Optional[str]) -> str:
    """
    Extrae palabras alfanuméricas, normaliza y ordena alfabéticamente.
    Permite comparar 'Isaac Asimov' y 'Asimov, Isaac' dando el mismo resultado: 'asimov isaac'.
    """
    if not text:
        return ""
    clean = re.sub(r'[\(\[].*?[\)\]]', '', text)
    norm = unicodedata.normalize('NFKD', clean).encode('ASCII', 'ignore').decode('utf-8').lower()
    words = sorted(re.findall(r'[a-z0-9]+', norm))
    return ' '.join(words)

def _symmetric_fingerprint(part_a: str, part_b: str) -> Tuple[str, str]:
    """
    Genera una clave simétrica no orientada entre dos partes.
    Tanto para 'Asimov - Fundación' como para 'Fundación - Asimov' genera la misma tupla.
    """
    w_a = _normalize_words(part_a)
    w_b = _normalize_words(part_b)
    return tuple(sorted([w_a, w_b]))

def _normalize_clean_title(text: str) -> str:
    """Limpia etiquetas y espacios para la comparación difusa posterior."""
    t_clean = re.sub(r'[\(\[].*?[\)\]]', '', text).strip()
    return ' '.join(t_clean.split()).lower()

def _parse_version_tag(filename: str) -> Optional[Tuple[int, ...]]:
    """
    Busca etiquetas específicas de versión o revisión (ej: (r1.0), [v2], (rev 2.1)).
    Retorna una tupla numérica (ej: (2, 1)) o None si no tiene versión.
    """
    m = re.findall(r'[\[\(]\s*(?:r|rev|v|ver|vers|version)\.?\s*([0-9]+(?:\.[0-9]+)*)\s*[\]\)]', filename, re.I)
    if m:
        ver_str = m[-1]
        try:
            return tuple(int(x) for x in ver_str.split('.'))
        except Exception:
            return None
    return None

def _strip_version_tag(filename: str) -> str:
    """
    Elimina la etiqueta de versión, IDs numéricos de catálogo tipo [30080],
    notas editoriales (traducción, ilustración, prólogo, edición), signos de
    puntuación y normaliza tildes/espacios para comparar si representan la misma obra.
    """
    name = re.sub(r'\.epub$', '', filename, flags=re.I)
    name = re.sub(r'[\[\(]\s*(?:r|rev|v|ver|vers|version)\.?\s*[0-9]+(?:\.[0-9]+)*\s*[\]\)]', '', name, flags=re.I)
    name = re.sub(r'[\[\(]\s*[0-9]{3,8}\s*[\]\)]', '', name)
    editorial_pattern = r'[\[\(]\s*(?:trad|traducc|ilustr|ilus|ed|edic|edicion|prol|prologo|notas?|intro|introducc)\.?\b.*?[\]\)]'
    name = re.sub(editorial_pattern, '', name, flags=re.I)
    norm = unicodedata.normalize('NFKD', name).encode('ASCII', 'ignore').decode('utf-8').lower()
    cleaned = re.sub(r'[^a-z0-9]+', ' ', norm)
    return ' '.join(cleaned.split()).strip()

def _check_version_only_difference(group_items: List[Dict[str, Any]]) -> Tuple[Optional[Dict[str, Any]], Optional[List[Dict[str, Any]]]]:
    """
    Si en un grupo de duplicados TODOS los libros tienen exactamente el mismo nombre base
    y la ÚNICA diferencia entre ellos es la versión (o la ausencia de ella),
    retorna: (winner_item, [loser_items])
    """
    if len(group_items) < 2:
        return None, None

    base_names = [_strip_version_tag(item['file'].name) for item in group_items]
    if len(set(base_names)) != 1:
        return None, None

    scored = []
    for item in group_items:
        v = _parse_version_tag(item['file'].name)
        score = v if v is not None else (-1,)
        scored.append((score, item))

    scored.sort(key=lambda x: x[0], reverse=True)
    winner = scored[0][1]
    losers = [it for _, it in scored[1:]]
    return winner, losers

# =========================================================
# DETECCIÓN DE ORIENTACIÓN (AUTOR - TÍTULO vs TÍTULO - AUTOR)
# =========================================================

def _detect_orientation_and_suggest_fix(f: Path, part_a: str, part_b: str) -> Tuple[bool, Optional[str]]:
    """
    Determina si un libro tiene el nombre invertido (Título - Autor en vez de Autor - Título).
    Retorna: (is_inverted, nuevo_nombre_sugerido)
    """
    title_meta, author_meta = get_epub_metadata_cached(f)

    # 1. Validación con certeza mediante metadatos OPF
    if title_meta and author_meta:
        norm_a = _normalize_words(part_a)
        norm_b = _normalize_words(part_b)
        norm_title = _normalize_words(title_meta)
        norm_author = _normalize_words(author_meta)

        # Si parte A coincide con título y parte B coincide con autor -> Invertido
        match_inverted = (norm_a and norm_a == norm_title) and (norm_b and norm_b == norm_author)
        match_direct = (norm_a and norm_a == norm_author) and (norm_b and norm_b == norm_title)

        if match_inverted and not match_direct:
            corrected_author = author_meta
            if ',' not in corrected_author and ' ' in corrected_author:
                parts = corrected_author.split()
                corrected_author = f"{parts[-1]}, {' '.join(parts[:-1])}"
            new_name = f"{corrected_author} - {title_meta}.epub"
            return True, new_name

    # 2. Heurística estructural (si parte B tiene coma de apellido, nombre y parte A no)
    if ',' in part_b and ',' not in part_a:
        # Ejemplo: "Fundación - Asimov, Isaac"
        new_name = f"{part_b.strip()} - {part_a.strip()}.epub"
        return True, new_name

    # Heurística para varios autores a la derecha
    norm_b = _canonical_key(part_b)
    if norm_b in ('vvaa', 'variosautores', 'antologia') and _canonical_key(part_a) not in ('vvaa', 'variosautores', 'antologia'):
        new_name = f"VV.AA. - {part_a.strip()}.epub"
        return True, new_name

    return False, None

# =========================================================
# CLASE DUPE FINDER
# =========================================================

class DupeFinderModule:
    def __init__(self):
        pass

    def _get_info(self, filename: str) -> Tuple[str, str]:
        stem = re.sub(r'\.epub$', '', filename, flags=re.I)
        if " - " in stem:
            parts = stem.split(" - ", 1)
            return parts[0].strip(), parts[1].strip()
        match = re.search(r"^(.*?)\s*-\s*(.*?)$", stem)
        if match:
            return match.group(1).strip(), match.group(2).strip()
        return "Unknown", stem

    def _compare_titles(self, t1_clean: str, t2_clean: str, threshold: float) -> bool:
        len1 = len(t1_clean)
        len2 = len(t2_clean)
        if len1 == 0 or len2 == 0:
            return False

        max_len = max(len1, len2)
        if abs(len1 - len2) / max_len > (1.0 - threshold):
            return False

        return SequenceMatcher(None, t1_clean, t2_clean).ratio() >= threshold

    def _find_duplicate_groups(self, epubs: List[Path], threshold: Optional[float] = None) -> List[List[Dict[str, Any]]]:
        if threshold is None:
            threshold = _get_similarity_threshold()

        # Extraer metadatos e indexar libros
        book_items = []
        for f in epubs:
            part_a, part_b = self._get_info(f.name)
            is_inverted, suggested_fix = _detect_orientation_and_suggest_fix(f, part_a, part_b)
            
            author_display = part_b if is_inverted else part_a
            title_display = part_a if is_inverted else part_b

            sym_key = _symmetric_fingerprint(part_a, part_b)
            auth_key = _canonical_key(author_display) or "unknown"

            book_items.append({
                'file': f,
                'part_a': part_a,
                'part_b': part_b,
                'title': title_display,
                'author_display': author_display,
                'clean_title': _normalize_clean_title(title_display),
                'canon_title': _canonical_key(title_display),
                'auth_key': auth_key,
                'sym_key': sym_key,
                'is_inverted': is_inverted,
                'suggested_fix': suggested_fix
            })

        dupe_groups: List[List[Dict[str, Any]]] = []
        grouped_files: Set[Path] = set()

        # =========================================================
        # FASE 1: Agrupación Simétrica O(1)
        # Encuentra duplicados directos e invertidos (Autor - Título vs Título - Autor)
        # =========================================================
        sym_dict = defaultdict(list)
        for b in book_items:
            # Solo si ambas partes tienen contenido significativo
            if b['sym_key'][0] and b['sym_key'][1]:
                sym_dict[b['sym_key']].append(b)

        for s_key, group in sym_dict.items():
            if len(group) > 1:
                dupe_groups.append(group)
                for item in group:
                    grouped_files.add(item['file'])

        # =========================================================
        # FASE 2: Búsqueda difusa dentro del mismo autor para libros no agrupados
        # =========================================================
        remaining_books = [b for b in book_items if b['file'] not in grouped_files]
        by_author = defaultdict(list)
        for b in remaining_books:
            by_author[b['auth_key']].append(b)

        for auth_key, books in by_author.items():
            if len(books) < 2:
                continue

            canon_dict = defaultdict(list)
            for b in books:
                canon_dict[b['canon_title']].append(b)

            unmatched = []
            for c_title, group_books in canon_dict.items():
                if c_title and len(group_books) > 1:
                    dupe_groups.append(group_books)
                    for gb in group_books:
                        grouped_files.add(gb['file'])
                else:
                    unmatched.extend(group_books)

            if len(unmatched) >= 2:
                while unmatched:
                    current = unmatched.pop(0)
                    fuzzy_group = [current]
                    i = 0
                    while i < len(unmatched):
                        candidate = unmatched[i]
                        if self._compare_titles(current['clean_title'], candidate['clean_title'], threshold):
                            fuzzy_group.append(candidate)
                            unmatched.pop(i)
                        else:
                            i += 1

                    if len(fuzzy_group) > 1:
                        dupe_groups.append(fuzzy_group)
                        for fb in fuzzy_group:
                            grouped_files.add(fb['file'])

        return dupe_groups

    def analyze(self, folder_path: Union[str, Path], limit: Optional[int] = None, recursive: Optional[bool] = None) -> Dict[str, Any]:
        cfg = load_config()
        is_rec = recursive if recursive is not None else cfg.get('recursive_scan', False)
        epubs = find_epub_files(folder_path, recursive=is_rec)
        total = len(epubs)

        sample = epubs[:limit] if limit and len(epubs) > limit else epubs
        dupe_groups = self._find_duplicate_groups(sample)
        found_groups = len(dupe_groups)

        if sample and len(sample) < total:
            ratio = found_groups / len(sample)
            estimated = int(total * ratio)
            desc = f"grupos de duplicados / invertidos (muestra de {len(sample)})"
        else:
            estimated = found_groups
            desc = "grupos de duplicados / invertidos"

        return {
            "total_files": total,
            "needs_action": estimated,
            "description": desc
        }

    def run(self, folder_path: Union[str, Path], recursive: Optional[bool] = None) -> None:
        cfg = load_config()
        is_rec = recursive if recursive is not None else cfg.get('recursive_scan', False)
        threshold = _get_similarity_threshold()
        folder = Path(folder_path)
        print("Escaneando biblioteca en busca de duplicados y nombres invertidos...")

        epubs = find_epub_files(folder, recursive=is_rec)
        if not epubs:
            print("No se encontraron archivos EPUB en la carpeta.")
            return

        print(f"Indexando {len(epubs)} libros con reconocimiento simétrico...")
        dupe_groups = self._find_duplicate_groups(epubs, threshold=threshold)

        if not dupe_groups:
            print(f"No se encontraron duplicados ni títulos invertidos con similitud >= {int(threshold * 100)}%.")
            return

        total_groups = len(dupe_groups)
        print(f"\nSe encontraron {total_groups} grupos de posibles duplicados o nombres invertidos.")
        dupes_dir = folder / CARPETA_DUPLICADOS
        dupes_dir.mkdir(exist_ok=True)

        manual_groups = []
        auto_count = 0

        # Auto-resolución de versiones idénticas
        for group in dupe_groups:
            winner, losers = _check_version_only_difference(group)
            if winner and losers:
                print(f"\n[AUTO-RESOLUCIÓN] Versión más reciente detectada:")
                print(f"   Conservar: {winner['file'].name}")
                for loser in losers:
                    try:
                        dest = dupes_dir / loser['file'].name
                        loser['file'].rename(dest)
                        logger.log(f"Auto-resolved version duplicate: {loser['file'].name} -> {CARPETA_DUPLICADOS}")
                        print(f"   -> Movido a '{CARPETA_DUPLICADOS}/': {loser['file'].name}")
                        auto_count += 1
                    except Exception as e:
                        print(f"   Error moviendo {loser['file'].name}: {e}")
            else:
                manual_groups.append(group)

        if auto_count > 0:
            print(f"\nSe auto-resolvieron {auto_count} archivo(s) de versiones anteriores.")

        if not manual_groups:
            print("Todos los duplicados fueron resueltos automáticamente.")
            return

        total_manual = len(manual_groups)
        print(f"\nQuedan {total_manual} grupos que requieren tu revisión manual.")
        if ask_yes_no("¿Generar Revisor HTML interactivo (revisor_duplicados.html) para revisarlos cómodamente en el navegador?"):
            html_out = export_dupes_html_reviewer(manual_groups, folder_path)
            print(f"✓ Revisor interactivo generado en: {html_out}")
            if ask_yes_no("¿Salir al menú para revisarlo en el navegador (Sí) o continuar también por consola (No)?"):
                return
        print("="*60)
        print("GUÍA DE DECISIÓN:")
        print(" • Letra (ej: B): Si una copia te sobra, escribe su letra para MOVERLA a duplicados.")
        print(" • [C] (Corregir): Si quieres CONSERVAR un libro con nombre invertido (Título - Autor),")
        print("                   escribe C para renombrarlo al formato correcto en tu biblioteca.")
        print(" • [ENTER]: Deja todos los libros tal como están y salta al siguiente grupo.")
        print(" • [S]: Pausa la revisión y regresa al menú principal.")
        print("="*60)

        for idx, group in enumerate(manual_groups):
            print(f"\n{'-'*60}")
            print(f"Grupo {idx+1} de {total_manual}. Autor detectado: {group[0]['author_display']}")

            has_inverted = any(item.get('is_inverted') for item in group)

            for i, item in enumerate(group):
                try:
                    size_kb = item['file'].stat().st_size / 1024
                    tag_inv = ""
                    if item.get('is_inverted'):
                        sugg = item.get('suggested_fix')
                        tag_inv = f"\n       ↳ [⚠ NOMBRE INVERTIDO: Título - Autor  ->  Corrección: {sugg}]"
                    print(f"   [{chr(65+i)}] {item['file'].name} (~{size_kb:.0f} KB){tag_inv}")
                except Exception:
                    print(f"   [{chr(65+i)}] {item['file'].name}")

            print("\n   ¿Qué deseas hacer?")
            print("   • Letra (ej: B): Mover copia sobrante a 'POSIBLES_DUPLICADOS/'")
            if has_inverted:
                print("   • [C]: CONSERVAR el libro invertido y corregirle el nombre a 'Autor - Título'")
            print("   • [ENTER] = Ignorar y siguiente  |  [S] = Salir al menú")
            sel = input("   Tu elección: ").strip().upper()

            if sel == 'S':
                print("Revisión de duplicados pausada por el usuario.")
                break

            if not sel:
                continue

            # Opción para corregir nombres invertidos en este grupo
            if sel == 'C' and has_inverted:
                for item in group:
                    if item.get('is_inverted') and item.get('suggested_fix'):
                        old_f = item['file']
                        parent = old_f.parent
                        new_name = item['suggested_fix']
                        dest = parent / new_name
                        if dest.exists() and dest != old_f:
                            dest = parent / f"{dest.stem} (corregido).epub"
                        try:
                            old_f.rename(dest)
                            logger.log(f"Corrected inverted filename: {old_f.name} -> {dest.name}")
                            print(f"   ✓ Corregido: '{old_f.name}' -> '{dest.name}'")
                        except Exception as e:
                            print(f"   Error al renombrar {old_f.name}: {e}")
                continue

            for char in sel:
                idx_sel = ord(char) - 65
                if 0 <= idx_sel < len(group):
                    item = group[idx_sel]
                    try:
                        try:
                            rel_dp = item['file'].resolve().relative_to(Path(folder_path).resolve())
                        except ValueError:
                            rel_dp = Path(item['file'].name)
                        dest = dupes_dir / rel_dp
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        item['file'].rename(dest)
                        logger.log(f"Moved duplicate: {rel_dp} -> {CARPETA_DUPLICADOS}/{rel_dp}")
                        print(f"   -> Movido a '{CARPETA_DUPLICADOS}/': {rel_dp}")
                    except Exception as e:
                        print(f"   Error moviendo {item['file'].name}: {e}")
