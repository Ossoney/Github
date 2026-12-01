import re
import shutil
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

LANG_TAG_RE = re.compile(r'[\[\(]\s*(GL|EN|FR|DE|IT|PT|CA|EU|EO|RU|JA|ZH|NL|PL|SV)\s*[\]\)]', re.I)
ROMAN_TOKEN_RE = re.compile(r'\b(i|ii|iii|iv|v|vi|vii|viii|ix|x|xi|xii|xiii|xiv|xv|xvi|xvii|xviii|xix|xx)\b', re.I)
_ROMAN_MAP = {
    'i': 1, 'ii': 2, 'iii': 3, 'iv': 4, 'v': 5, 'vi': 6, 'vii': 7, 'viii': 8, 'ix': 9, 'x': 10,
    'xi': 11, 'xii': 12, 'xiii': 13, 'xiv': 14, 'xv': 15, 'xvi': 16, 'xvii': 17, 'xviii': 18, 'xix': 19, 'xx': 20,
}
_VOL_PAREN_RE = re.compile(
    r'[\[\(]\s*(?:'
    r'(?:parte|tomo|vol\.?|volumen|libro|single|entrega|cap[ií]tulo|libro|n[úu]m\.?|nº|episodio|cuaderno|fasc[ií]culo)\s*'
    r'(\d{1,3}[ºª]?|x{0,2}(?:ix|iv|v?i{0,3}))'
    r'|(\d{1,2}[ºª]?\s*(?:parte|tomo|vol\.?|entrega|libro))'
    r'|(x{0,2}(?:ix|iv|v?i{1,3})|x{1,2})'
    r'|(\d{1,2}[ºª]?)'
    r')\s*[\]\)]',
    re.I,
)


def _extract_lang_tag(filename: str) -> str:
    """Extrae la etiqueta de idioma explícita ([GL], [EN], etc.) o '' si no tiene."""
    m = LANG_TAG_RE.search(filename)
    return m.group(1).upper() if m else ""


def _extract_volume_tag(filename: str) -> str:
    """
    Extrae un identificador de tomo/parte/volumen dentro de paréntesis o corchetes:
      (I) -> '1', (II) -> '2', (Parte IV) -> '4', (Single 2º) -> '2', (01) -> '1'.
    Ignora revisiones (r1.0) e IDs largos de ePubLibre [12345].
    """
    stem = re.sub(r'\.epub$', '', filename, flags=re.I)
    # Quitar primero etiquetas de revisión para no confundirlas con volúmenes
    stem = re.sub(r'[\[\(]\s*(?:r|rev|v|ver|vers|version)\.?\s*[0-9]+(?:\.[0-9]+)*(?:\s+[a-z]{2,6})?\s*[\]\)]', '', stem, flags=re.I)
    vols = []
    for m in _VOL_PAREN_RE.finditer(stem):
        raw = next((g for g in m.groups() if g), "").strip().lower()
        if not raw:
            continue
        num_m = re.search(r'\d+', raw)
        if num_m:
            vols.append(str(int(num_m.group(0))))
        elif raw in _ROMAN_MAP:
            vols.append(str(_ROMAN_MAP[raw]))
    return "-".join(vols)


def _parse_version_tag(filename: str) -> Optional[Tuple[int, ...]]:
    """
    Busca etiquetas específicas de versión o revisión (ej: (r1.0), (r1.0 EPL), [v2], (rev 2.1)).
    Retorna una tupla numérica (ej: (2, 1)) o None si no tiene versión.
    """
    m = re.findall(r'[\[\(]\s*(?:r|rev|v|ver|vers|version)\.?\s*([0-9]+(?:\.[0-9]+)*)(?:\s+[a-z]{2,6})?\s*[\]\)]', filename, re.I)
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
    name = re.sub(r'[\[\(]\s*(?:r|rev|v|ver|vers|version)\.?\s*[0-9]+(?:\.[0-9]+)*(?:\s+[a-z]{2,6})?\s*[\]\)]', '', name, flags=re.I)
    name = re.sub(r'[\[\(]\s*[0-9]{1,8}\s*[\]\)]', '', name)
    editorial_pattern = r'[\[\(]\s*(?:trad|traducc|ilustr|ilus|ed|edic|edicion|prol|prologo|notas?|intro|introducc)\.?\b.*?[\]\)]'
    name = re.sub(editorial_pattern, '', name, flags=re.I)
    norm = unicodedata.normalize('NFKD', name).encode('ASCII', 'ignore').decode('utf-8').lower()
    cleaned = re.sub(r'[^a-z0-9]+', ' ', norm)
    return ' '.join(cleaned.split()).strip()

def _extract_epl_id(filename: str) -> str:
    """Extrae el ID numérico de catálogo ePubLibre (ej. '[67157]' -> '67157') si existe."""
    m = re.findall(r'\[\s*([0-9]{4,7})\s*\]', filename)
    return m[-1] if m else ""


def _check_version_only_difference(group_items: List[Dict[str, Any]]) -> Tuple[Optional[Dict[str, Any]], Optional[List[Dict[str, Any]]]]:
    """
    Si en un grupo de duplicados TODOS los libros representan exactamente la misma obra
    (mismo nombre base, mismas palabras normalizadas independientemente del orden de
    partículas como 'de'/'del', o mismo ID de catálogo ePubLibre [67157]) y solo difieren
    en la revisión, retorna: (winner_item, [loser_items])
    """
    if len(group_items) < 2:
        return None, None

    base_names = [_strip_version_tag(item['file'].name) for item in group_items]
    same_base = len(set(base_names)) == 1
    same_sorted_words = len({' '.join(sorted(b.split())) for b in base_names}) == 1
    epl_ids = [_extract_epl_id(item['file'].name) for item in group_items]
    same_epl_id = bool(epl_ids[0]) and len(set(epl_ids)) == 1

    if not (same_base or same_sorted_words or same_epl_id):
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

def _detect_orientation_and_suggest_fix(f: Path, part_a: str, part_b: str, read_metadata: bool = True) -> Tuple[bool, Optional[str]]:
    """
    Determina si un libro tiene el nombre invertido (Título - Autor en vez de Autor - Título).
    Evita abrir ZIPs innecesariamente cuando el formato 'Apellido, Nombre - Título' ya es inequívoco
    o cuando read_metadata=False (diagnóstico rápido).
    Retorna: (is_inverted, nuevo_nombre_sugerido)
    """
    # Atajo O(1): si ya es 'Apellido, Nombre - Título' (coma clara a la izquierda, sin coma a la derecha)
    # o 'VV.AA. - Título', no hace falta abrir el ZIP.
    if (',' in part_a and ',' not in part_b) or _canonical_key(part_a) in ('vvaa', 'variosautores', 'antologia'):
        return False, None

    # Heurística estructural instantánea (si parte B tiene coma de apellido, nombre y parte A no)
    if ',' in part_b and ',' not in part_a:
        return True, f"{part_b.strip()} - {part_a.strip()}.epub"

    norm_b = _canonical_key(part_b)
    if norm_b in ('vvaa', 'variosautores', 'antologia') and _canonical_key(part_a) not in ('vvaa', 'variosautores', 'antologia'):
        return True, f"VV.AA. - {part_a.strip()}.epub"

    if not read_metadata:
        return False, None

    # Validación con certeza mediante metadatos OPF solo para nombres ambiguos sin coma
    title_meta, author_meta = get_epub_metadata_cached(f)
    if title_meta and author_meta:
        norm_a = _normalize_words(part_a)
        norm_b_w = _normalize_words(part_b)
        norm_title = _normalize_words(title_meta)
        norm_author = _normalize_words(author_meta)

        match_inverted = (norm_a and norm_a == norm_title) and (norm_b_w and norm_b_w == norm_author)
        match_direct = (norm_a and norm_a == norm_author) and (norm_b_w and norm_b_w == norm_title)

        if match_inverted and not match_direct:
            corrected_author = author_meta
            if ',' not in corrected_author and ' ' in corrected_author:
                parts = corrected_author.split()
                corrected_author = f"{parts[-1]}, {' '.join(parts[:-1])}"
            new_name = f"{corrected_author} - {title_meta}.epub"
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

        # Guardia de volúmenes/tomos distintos: 'Más Allá 17' vs '18', '01' vs '02' o 'Tomo I' vs 'II'
        # (usando int() para que '01' y '1' sí se reconozcan como el mismo volumen)
        nums1 = [int(n) for n in re.findall(r'\d+', t1_clean)]
        nums2 = [int(n) for n in re.findall(r'\d+', t2_clean)]
        if nums1 != nums2:
            return False
        rom1 = [r.lower() for r in ROMAN_TOKEN_RE.findall(t1_clean)]
        rom2 = [r.lower() for r in ROMAN_TOKEN_RE.findall(t2_clean)]
        if rom1 != rom2:
            return False

        max_len = max(len1, len2)
        if abs(len1 - len2) / max_len > (1.0 - threshold):
            return False

        return SequenceMatcher(None, t1_clean, t2_clean).ratio() >= threshold

    def _find_duplicate_groups(self, epubs: List[Path], threshold: Optional[float] = None, read_metadata: bool = True) -> List[List[Dict[str, Any]]]:
        if threshold is None:
            threshold = _get_similarity_threshold()

        # Extraer metadatos e indexar libros
        book_items = []
        for f in epubs:
            part_a, part_b = self._get_info(f.name)
            is_inverted, suggested_fix = _detect_orientation_and_suggest_fix(f, part_a, part_b, read_metadata=read_metadata)
            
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
                'lang_tag': _extract_lang_tag(f.name),
                'vol_tag': _extract_volume_tag(f.name),
                'is_inverted': is_inverted,
                'suggested_fix': suggested_fix
            })

        dupe_groups: List[List[Dict[str, Any]]] = []
        grouped_files: Set[Path] = set()

        # =========================================================
        # FASE 1: Agrupación Simétrica O(1) (respetando idioma y tomo/parte explícitos)
        # Encuentra duplicados directos e invertidos (Autor - Título vs Título - Autor)
        # =========================================================
        sym_dict = defaultdict(list)
        for b in book_items:
            # Solo si ambas partes tienen contenido significativo
            if b['sym_key'][0] and b['sym_key'][1]:
                sym_dict[(b['sym_key'], b['lang_tag'], b['vol_tag'])].append(b)

        for s_key, group in sym_dict.items():
            if len(group) > 1:
                dupe_groups.append(group)
                for item in group:
                    grouped_files.add(item['file'])

        # =========================================================
        # FASE 2: Búsqueda difusa dentro del mismo autor, idioma y tomo para libros no agrupados
        # =========================================================
        remaining_books = [b for b in book_items if b['file'] not in grouped_files]
        by_author = defaultdict(list)
        for b in remaining_books:
            by_author[(b['auth_key'], b['lang_tag'], b['vol_tag'])].append(b)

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
                # Si un autor (ej. VV.AA., Corín Tellado, Clark Carrados) tiene muchos libros,
                # sub-agrupar por prefijo de 3 caracteres del título canónico para evitar O(N²)
                if len(unmatched) > 40:
                    sub_buckets = defaultdict(list)
                    for b in unmatched:
                        ct = b['canon_title']
                        sub_buckets[ct[:3] if len(ct) >= 3 else ct].append(b)
                    bucket_lists = [bl for bl in sub_buckets.values() if len(bl) >= 2]
                else:
                    bucket_lists = [unmatched]

                for blist in bucket_lists:
                    while blist:
                        current = blist.pop(0)
                        fuzzy_group = [current]
                        i = 0
                        while i < len(blist):
                            candidate = blist[i]
                            if self._compare_titles(current['clean_title'], candidate['clean_title'], threshold):
                                fuzzy_group.append(candidate)
                                blist.pop(i)
                            else:
                                i += 1

                        if len(fuzzy_group) > 1:
                            dupe_groups.append(fuzzy_group)
                            for fb in fuzzy_group:
                                grouped_files.add(fb['file'])

        return dupe_groups

    def analyze(self, folder_path: Union[str, Path], limit: Optional[int] = None, recursive: Optional[bool] = None, epubs: Optional[List[Path]] = None) -> Dict[str, Any]:
        if epubs is None:
            cfg = load_config()
            is_rec = recursive if recursive is not None else cfg.get('recursive_scan', False)
            epubs = find_epub_files(folder_path, recursive=is_rec)
        total = len(epubs)

        sample = epubs[:limit] if limit and len(epubs) > limit else epubs
        # En el diagnóstico rápido del menú NO abrimos 76k ZIPs (read_metadata=False -> <0.5s)
        dupe_groups = self._find_duplicate_groups(sample, read_metadata=False)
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

        def _move_to_dupes(src_file: Path) -> Path:
            try:
                rel_p = src_file.resolve().relative_to(folder.resolve())
            except ValueError:
                rel_p = Path(src_file.name)
            dest = dupes_dir / rel_p
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                dest = dest.with_name(f"{dest.stem}_dup{dest.suffix}")
            shutil.move(str(src_file), str(dest))
            return rel_p

        manual_groups = []
        auto_count = 0

        # Auto-resolución de versiones idénticas (preservando árbol de subcarpetas)
        for group in dupe_groups:
            winner, losers = _check_version_only_difference(group)
            if winner and losers:
                print(f"\n[AUTO-RESOLUCIÓN] Versión más reciente detectada:")
                print(f"   Conservar: {winner['file'].name}")
                for loser in losers:
                    try:
                        rel_m = _move_to_dupes(loser['file'])
                        logger.log(f"Auto-resolved version duplicate: {rel_m} -> {CARPETA_DUPLICADOS}/{rel_m}")
                        print(f"   -> Movido a '{CARPETA_DUPLICADOS}/': {rel_m}")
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
            try:
                import os
                if hasattr(os, "startfile"):
                    os.startfile(str(html_out))
                else:
                    import webbrowser
                    webbrowser.open(html_out.resolve().as_uri())
                print("✓ Abierto automáticamente en tu navegador predeterminado.")
            except Exception as e:
                print(f"[Aviso] No se pudo abrir automáticamente ({e}). Ábrelo manualmente desde la ruta anterior.")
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
                        rel_dp = _move_to_dupes(item['file'])
                        logger.log(f"Moved duplicate: {rel_dp} -> {CARPETA_DUPLICADOS}/{rel_dp}")
                        print(f"   -> Movido a '{CARPETA_DUPLICADOS}/': {rel_dp}")
                    except Exception as e:
                        print(f"   Error moviendo {item['file'].name}: {e}")
