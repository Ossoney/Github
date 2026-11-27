"""
Operaciones de archivo seguras en Windows, respaldo inmutable en ORIGINAL/
y diario de transacciones (journal) para restauración limpia con --restore.
"""

import datetime
import json
import os
import shutil
import stat
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union


def safe_replace(src: Union[str, Path], dst: Union[str, Path], retries: int = 6, delay: float = 0.15) -> None:
    """
    Reemplaza dst con src de forma atómica y segura en Windows.
    Limpia atributos READONLY y reintenta ante bloqueos breves de antivirus/Indexador.
    """
    src_p = Path(src)
    dst_p = Path(dst)
    dst_p.parent.mkdir(parents=True, exist_ok=True)

    for p in (dst_p, src_p):
        try:
            if p.exists():
                os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass

    for attempt in range(retries):
        try:
            src_p.replace(dst_p)
            return
        except PermissionError:
            if attempt < retries - 1:
                time.sleep(delay)
            else:
                if dst_p.exists():
                    os.chmod(dst_p, stat.S_IWRITE | stat.S_IREAD)
                shutil.copyfile(str(src_p), str(dst_p))
                src_p.unlink(missing_ok=True)
                return


def backup_original_once(
    src_file: Path,
    library_root: Path,
    backup_dir_name: str = "ORIGINAL",
) -> Path:
    """
    Guarda una copia inmutable del archivo original dentro de <library_root>/ORIGINAL/
    respetando su ruta relativa para evitar colisiones entre subcarpetas.
    Si la copia ya existe (ejecuciones previas), NO la sobrescribe nunca.
    """
    src_abs = src_file.resolve()
    root_abs = library_root.resolve()
    try:
        rel = src_abs.relative_to(root_abs)
    except ValueError:
        rel = Path(src_abs.name)

    backup_path = root_abs / backup_dir_name / rel
    if not backup_path.exists():
        backup_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(src_abs), str(backup_path))
    return backup_path


def mirror_destination_path(src_file: Path, library_root: Path, out_dir: Path) -> Path:
    """Calcula la ruta espejo dentro de out_dir preservando subcarpetas."""
    src_abs = src_file.resolve()
    root_abs = library_root.resolve()
    try:
        rel = src_abs.relative_to(root_abs)
    except ValueError:
        rel = Path(src_abs.name)
    dest = out_dir.resolve() / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    return dest


def save_norm_journal(journal_path: Path, payload: Dict[str, Any]) -> Path:
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = journal_path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    safe_replace(tmp, journal_path)
    return journal_path


def update_original_journal(
    library_root: Union[str, Path],
    payload: Dict[str, Any],
    backup_dir_name: str = "ORIGINAL",
) -> Path:
    """
    Mantiene un diario acumulativo dentro de <library_root>/ORIGINAL/norm_journal.json
    encadenando múltiples ejecuciones reales in-place (A -> B -> C => original=A, final=C)
    para que --restore revierta siempre al estado original exacto.
    """
    root = Path(library_root).resolve()
    orig_dir = root / backup_dir_name
    jpath = orig_dir / "norm_journal.json"

    prev_by_final: Dict[str, Dict[str, Any]] = {}
    prev_dupes: List[Dict[str, Any]] = []
    if jpath.is_file():
        try:
            old = json.loads(jpath.read_text(encoding="utf-8"))
            for ent in old.get("entries", []):
                fp = str(Path(ent.get("final_path", ent.get("original_path", ""))))
                if fp:
                    prev_by_final[fp.lower()] = {
                        "original_path": ent["original_path"],
                        "final_path": ent.get("final_path", ent["original_path"]),
                    }
            prev_dupes = list(old.get("duplicates_moved", []))
        except Exception:
            pass

    merged: Dict[str, Dict[str, Any]] = dict(prev_by_final)
    for ent in payload.get("entries", []):
        cur_orig = str(Path(ent["original_path"]))
        cur_final = str(Path(ent.get("final_path", cur_orig)))
        key_orig = cur_orig.lower()
        if key_orig in merged:
            true_orig = merged.pop(key_orig)["original_path"]
        else:
            true_orig = cur_orig
        merged[cur_final.lower()] = {
            "original_path": true_orig,
            "final_path": cur_final,
        }

    # Evitar duplicados en duplicates_moved
    seen_mv = {(d.get("original_path", "").lower(), d.get("moved_to", "").lower()) for d in prev_dupes}
    for mv in payload.get("duplicates_moved", []):
        sig = (mv.get("original_path", "").lower(), mv.get("moved_to", "").lower())
        if sig not in seen_mv:
            prev_dupes.append(mv)
            seen_mv.add(sig)

    cumulative = {
        "meta": dict(payload.get("meta", {})),
        "entries": list(merged.values()),
        "duplicates_moved": prev_dupes,
    }
    return save_norm_journal(jpath, cumulative)


def restore_from_original_folder(
    library_root: Union[str, Path],
    backup_dir_name: str = "ORIGINAL",
    journal_path: Optional[Union[str, Path]] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """
    Restaura los archivos originales desde ORIGINAL/ a la biblioteca.
    Si no se indica journal_path, busca automáticamente ORIGINAL/norm_journal.json.
    Elimina los archivos renombrados distintos al nombre original y devuelve
    los duplicados movidos a su ruta previa.
    """
    root = Path(library_root).resolve()
    orig_dir = root / backup_dir_name
    restored = 0
    removed_renamed = 0
    restored_dupes = 0
    errors: List[str] = []

    auto_orig_journal = orig_dir / "norm_journal.json"
    effective_journal = Path(journal_path) if journal_path else (auto_orig_journal if auto_orig_journal.is_file() else None)

    # 1. Si existe journal, revertir primero renombrados y movimientos de duplicados
    if effective_journal and effective_journal.is_file():
        try:
            jdata = json.loads(effective_journal.read_text(encoding="utf-8"))
            # Devolver duplicados movidos
            for mv in jdata.get("duplicates_moved", []):
                cur_p = Path(mv["moved_to"])
                old_p = Path(mv["original_path"])
                if cur_p.exists() and not old_p.exists():
                    if not dry_run:
                        old_p.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(cur_p), str(old_p))
                    restored_dupes += 1

            # Eliminar archivos que cambiaron de nombre (el original volverá desde ORIGINAL/)
            for entry in jdata.get("entries", []):
                old_p = Path(entry["original_path"])
                new_p = Path(entry.get("final_path", entry["original_path"]))
                if new_p != old_p and new_p.exists():
                    if not dry_run:
                        try:
                            os.chmod(new_p, stat.S_IWRITE | stat.S_IREAD)
                            new_p.unlink()
                        except OSError as e:
                            errors.append(f"No se pudo borrar renombrado {new_p.name}: {e}")
                    removed_renamed += 1
        except Exception as e:
            errors.append(f"Error leyendo journal {effective_journal}: {e}")

    # 2. Restaurar todos los archivos de ORIGINAL/
    if orig_dir.exists():
        for dirpath, _, filenames in os.walk(orig_dir):
            for fname in filenames:
                if not fname.lower().endswith(".epub"):
                    continue
                b_file = Path(dirpath) / fname
                rel = b_file.relative_to(orig_dir)
                target = root / rel
                try:
                    if not dry_run:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(str(b_file), str(target))
                        b_file.unlink()
                    restored += 1
                except Exception as e:
                    errors.append(f"Error restaurando {rel}: {e}")

        # Si la restauración fue limpia, eliminar el journal interno de ORIGINAL/ y carpetas vacías
        if not dry_run and not errors and auto_orig_journal.is_file():
            try:
                auto_orig_journal.unlink()
            except OSError:
                pass

        if not dry_run:
            for dirpath, dirnames, filenames in os.walk(orig_dir, topdown=False):
                if not dirnames and not filenames:
                    try:
                        Path(dirpath).rmdir()
                    except OSError:
                        pass

    return {
        "restored": restored,
        "removed_renamed": removed_renamed,
        "restored_dupes": restored_dupes,
        "errors": errors,
        "dry_run": dry_run,
        "timestamp": datetime.datetime.now().isoformat(timespec="seconds"),
    }
