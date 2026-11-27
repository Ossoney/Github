import os
import re
import shutil
from pathlib import Path
from collections import defaultdict
from typing import Optional, Tuple, Dict, Any, List, Set, Union

from .utils import (
    logger, ask_yes_no, COMMON_TEXTS, EXCLUDED_DIRS,
    load_config, find_epub_files, print_progress
)
from .audit_bridge import detect_real_epub_language

# =========================================================
# CONFIGURACIÓN
# =========================================================

CARPETA_BORRADOS = "_BORRADOS_IDIOMA"

LANG_NAMES: Dict[str, str] = {
    'EN': 'Inglés', 'ENG': 'Inglés',
    'FR': 'Francés', 'FRA': 'Francés',
    'IT': 'Italiano', 'ITA': 'Italiano',
    'PT': 'Portugués', 'POR': 'Portugués',
    'DE': 'Alemán', 'GER': 'Alemán', 'DEU': 'Alemán',
    'RU': 'Ruso', 'RUS': 'Ruso',
    'GL': 'Gallego', 'GLG': 'Gallego',
    'EU': 'Euskera', 'EUS': 'Euskera',
    'CA': 'Catalán', 'CAT': 'Catalán',
    'ZH': 'Chino', 'CHI': 'Chino',
    'JA': 'Japonés', 'JPN': 'Japonés',
    'KO': 'Coreano', 'KOR': 'Coreano',
    'PL': 'Polaco', 'POL': 'Polaco',
    'NL': 'Holandés', 'NLD': 'Holandés',
    'SV': 'Sueco', 'SWE': 'Sueco',
    'DA': 'Danés', 'DAN': 'Danés',
    'FI': 'Finés', 'FIN': 'Finés',
    'TR': 'Turco', 'TUR': 'Turco',
    'AR': 'Árabe', 'ARA': 'Árabe',
    'HE': 'Hebreo', 'HEB': 'Hebreo',
    'EL': 'Griego', 'ELL': 'Griego'
}

# =========================================================
# CLASE LANG CLEANER
# =========================================================

class LangCleanerModule:
    def __init__(self):
        self.lang_pattern = re.compile(r'[\[\(]([a-zA-Z]{2,3})[\]\)]')
        self.valid_langs = set(LANG_NAMES.keys())

    def _is_valid_tag(self, tag_content: str) -> bool:
        content = tag_content.upper()
        if re.match(r'^(II|III|IV|VI|VII|VIII|IX|X|XI|XII)$', content):
            return False
        return content in self.valid_langs

    def _find_tagged_files(self, folder_path: Union[str, Path], recursive: bool = True) -> Tuple[int, Dict[str, Dict[str, Any]]]:
        """
        Encuentra archivos con etiquetas de idioma y los agrupa por código canónico.
        Retorna: (total_escaneados, dict_por_codigo_idioma)
        """
        folder = Path(folder_path)
        epubs = find_epub_files(folder, recursive=recursive)
        total_scanned = len(epubs)

        # code -> {'name': str, 'files': set(Path), 'variants': defaultdict(int)}
        lang_groups: Dict[str, Dict[str, Any]] = {}

        for f in epubs:
            matches = list(self.lang_pattern.finditer(f.name))
            for match in matches:
                tag_full = match.group(0).upper()
                code = match.group(1).upper()

                if self._is_valid_tag(code):
                    if code not in lang_groups:
                        lang_groups[code] = {
                            'code': code,
                            'name': LANG_NAMES.get(code, code),
                            'files': [],
                            'file_paths': set(),
                            'variants': defaultdict(int)
                        }
                    # Evitar duplicar el mismo archivo en el mismo grupo de idioma
                    if f not in lang_groups[code]['file_paths']:
                        lang_groups[code]['files'].append(f)
                        lang_groups[code]['file_paths'].add(f)
                    lang_groups[code]['variants'][tag_full] += 1

        return total_scanned, lang_groups

    def analyze(self, folder_path: Union[str, Path], limit: Optional[int] = None, recursive: Optional[bool] = None, epubs: Optional[List[Path]] = None) -> Dict[str, Any]:
        if epubs is None:
            cfg = load_config()
            is_rec = recursive if recursive is not None else cfg.get('recursive_scan', False)
            epubs = find_epub_files(folder_path, recursive=is_rec)
        total = len(epubs)

        found_count = 0
        items_to_check = epubs if limit is None else epubs[:limit]
        for f in items_to_check:
            matches = self.lang_pattern.finditer(f.name)
            if any(self._is_valid_tag(m.group(1)) for m in matches):
                found_count += 1

        if limit and limit < total:
            ratio = found_count / limit if limit > 0 else 0
            estimated = int(total * ratio)
            desc = f"archivos en otros idiomas (muestra de {limit})"
        else:
            estimated = found_count
            desc = "archivos en otros idiomas"

        return {
            "total_files": total,
            "needs_action": estimated,
            "description": desc
        }

    def _parse_user_selection(self, raw_input: str, letter_map: Dict[str, str], lang_groups: Dict[str, Dict[str, Any]]) -> List[str]:
        """
        Interpreta la selección del usuario admitiendo letras simples, compuestas (ej: 'ab', 'a, b'),
        números (ej: '1, 2'), código del idioma (ej: 'EN') o 'T'/'ALL' para todos.
        Retorna lista de códigos de idioma seleccionados sin duplicados.
        """
        txt = raw_input.strip().upper()
        if not txt:
            return []

        all_codes = list(lang_groups.keys())
        if txt in ('T', 'ALL', 'TODOS', 'TODO'):
            return all_codes

        selected_codes: List[str] = []

        # Separar por comas o espacios
        tokens = [t.strip() for t in re.split(r'[,;\s]+', txt) if t.strip()]

        for tok in tokens:
            # 1. ¿Es una letra asignada directa (ej: 'A', 'B')?
            if tok in letter_map:
                code = letter_map[tok]
                if code not in selected_codes:
                    selected_codes.append(code)
                continue

            # 2. ¿Es un número de opción (ej: '1', '2')?
            if tok.isdigit():
                idx = int(tok) - 1
                letters = sorted(letter_map.keys())
                if 0 <= idx < len(letters):
                    code = letter_map[letters[idx]]
                    if code not in selected_codes:
                        selected_codes.append(code)
                continue

            # 3. ¿Es una combinación de letras juntas (ej: 'AB', 'ACD')?
            if len(tok) > 1 and all(ch in letter_map for ch in tok):
                for ch in tok:
                    code = letter_map[ch]
                    if code not in selected_codes:
                        selected_codes.append(code)
                continue

            # 4. ¿Es un código de idioma directo (ej: 'EN', 'CA', '[EN]', '(EN)')?
            clean_code = re.sub(r'[\[\]\(\)]', '', tok)
            if clean_code in lang_groups:
                if clean_code not in selected_codes:
                    selected_codes.append(clean_code)
                continue

        return selected_codes

    def run(self, folder_path: Union[str, Path], dry_run: bool = False, recursive: Optional[bool] = None) -> None:
        cfg = load_config()
        is_rec = recursive if recursive is not None else cfg.get('recursive_scan', False)
        folder = Path(folder_path)
        
        if dry_run:
            print("\n[SIMULACIÓN] Modo Dry-Run activo. No se moverá ningún archivo.\n")

        print(f"Escaneando carpeta: {folder} ...")
        total, lang_groups = self._find_tagged_files(folder, recursive=is_rec)

        if not lang_groups:
            print("No se encontraron archivos con etiquetas de idioma extranjeras.")
            return

        borrados_path = folder / CARPETA_BORRADOS

        while lang_groups:
            # Ordenar grupos por cantidad de archivos descendente o alfabético
            sorted_codes = sorted(lang_groups.keys(), key=lambda c: len(lang_groups[c]['files']), reverse=True)

            # Generar mapeo de letras A, B, C...
            letter_map: Dict[str, str] = {}
            print(f"\n{'='*60}")
            print(f"IDIOMAS DETECTADOS ({total} libros escaneados):")
            print(f"{'='*60}")

            for idx, code in enumerate(sorted_codes):
                letter = chr(65 + idx) if idx < 26 else str(idx + 1)
                letter_map[letter] = code
                g = lang_groups[code]
                var_str = ", ".join(f"{tag}: {cnt}" for tag, cnt in sorted(g['variants'].items()))
                print(f"  [{letter}] {code} ({g['name']}) -> {len(g['files'])} archivo(s)  [{var_str}]")

            print(f"{'-'*60}")
            print("¿Qué idiomas deseas MOVER a '_BORRADOS_IDIOMA/'?")
            print(" • Letra(s) de opción: escribe una o varias (ej: a, b  o  ab  o  1, 2)")
            print(" • Código de idioma:   puedes escribir directamente EN, CA, etc.")
            print(" • [T] = Mover TODOS los idiomas detectados de una vez")
            print(" • [ENTER] = Cancelar y volver al menú")
            print(f"{'-'*60}")

            raw_input = input("Selección: ").strip()
            if not raw_input:
                print("Operación finalizada por el usuario.")
                break

            selected_codes = self._parse_user_selection(raw_input, letter_map, lang_groups)

            if not selected_codes:
                print(f"Opción '{raw_input}' no reconocida. Introduce las letras de la lista (ej: A o A, B).")
                continue

            # Recolectar archivos a mover, protegiendo falsos positivos cuyo texto real sea español
            to_move_files: List[Tuple[Path, str]] = []
            protected_es: List[Path] = []
            print(f"\nVerificando idioma real del texto interior en los idiomas seleccionados...")
            for code in selected_codes:
                g = lang_groups[code]
                kept_for_code = 0
                for f in g['files']:
                    real_lang = detect_real_epub_language(f)
                    if real_lang == 'es':
                        protected_es.append(f)
                        logger.log(f"Protected false positive [{code}] (real text=es): {f.name}")
                    else:
                        to_move_files.append((f, code))
                        kept_for_code += 1
                print(f"  • [{code}] {g['name']}: {kept_for_code} confirmado(s) para mover")

            if protected_es:
                print(f"\n[PROTEGIDOS] {len(protected_es)} libro(s) tienen etiqueta extranjera pero su texto real es ESPAÑOL (no se moverán):")
                for pf in protected_es[:10]:
                    print(f"   ✓ {pf.name}")
                if len(protected_es) > 10:
                    print(f"   ... y {len(protected_es) - 10} más.")

            total_to_move = len(to_move_files)
            if total_to_move == 0:
                print("\nNo hay archivos confirmados para mover en esta selección.")
                for code in selected_codes:
                    del lang_groups[code]
                continue

            if dry_run:
                print(f"\n[SIMULACIÓN] Se moverían {total_to_move} archivos a '{CARPETA_BORRADOS}/'.")
                for code in selected_codes:
                    del lang_groups[code]
            else:
                if ask_yes_no(f"\n¿Confirmar movimiento de estos {total_to_move} archivos?"):
                    borrados_path.mkdir(exist_ok=True)
                    count_moved = 0
                    count_err = 0

                    for idx, (f, code) in enumerate(to_move_files, 1):
                        try:
                            try:
                                rel_l = f.resolve().relative_to(folder.resolve())
                            except ValueError:
                                rel_l = Path(f.name)
                            dest = borrados_path / rel_l
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            shutil.move(str(f), str(dest))
                            count_moved += 1
                            logger.log(f"Moved [{code}]: {rel_l} -> {CARPETA_BORRADOS}/{rel_l}")
                        except Exception as e:
                            count_err += 1
                            logger.log(f"Error moving {f.name}: {e}")
                            print(f"\n  [Error] {f.name}: {e}")

                        if idx % 10 == 0 or idx == total_to_move:
                            print_progress(idx, total_to_move, prefix="Moviendo:", suffix=f"{count_moved} ok")

                    print(f"\n✓ Movidos {count_moved} archivos a '{CARPETA_BORRADOS}/' (Errores: {count_err}).")
                    for code in selected_codes:
                        del lang_groups[code]
                else:
                    print("Operación cancelada para esta selección.")

        if not dry_run and borrados_path.exists():
            total_in_folder = len(list(borrados_path.glob("*.epub")))
            print(f"\n[INFO] La carpeta '{CARPETA_BORRADOS}/' contiene {total_in_folder} archivo(s).")
            print(f"[INFO] Revísalos y bórralos manualmente cuando estés seguro.")
