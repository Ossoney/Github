"""
Caché incremental en SQLite (modo WAL) para auditorías sobre bibliotecas masivas (>74.000 EPUBs).
Indexa por (ruta_normalizada, mtime_ns, size, profile, engine_version) para re-escanear en segundos
y permitir reanudar auditorías interrumpidas sin repetir trabajo.
"""

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import ENGINE_VERSION


def _norm_key(file_path: str) -> str:
    return os.path.normcase(os.path.abspath(file_path))


class AuditCacheDB:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), timeout=30)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA temp_store=MEMORY")
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS file_audits (
                path_norm TEXT NOT NULL,
                profile TEXT NOT NULL,
                engine_version TEXT NOT NULL,
                mtime_ns INTEGER NOT NULL,
                size_bytes INTEGER NOT NULL,
                result_json TEXT NOT NULL,
                updated_at REAL NOT NULL,
                PRIMARY KEY (path_norm, profile, engine_version)
            )
            """
        )
        self.conn.commit()

    def load_valid_map(
        self,
        file_stats: List[Tuple[str, int, int]],
        profile: str,
    ) -> Dict[str, Dict[str, Any]]:
        """
        Devuelve {path_norm: result_dict} para todos los archivos cuya entrada en caché
        coincide exactamente en mtime_ns, size_bytes, profile y ENGINE_VERSION.
        """
        if not file_stats:
            return {}

        expected = {_norm_key(p): (mtime_ns, size) for p, mtime_ns, size in file_stats}
        hits: Dict[str, Dict[str, Any]] = {}

        cur = self.conn.execute(
            """
            SELECT path_norm, mtime_ns, size_bytes, result_json
            FROM file_audits
            WHERE profile = ? AND engine_version = ?
            """,
            (profile, ENGINE_VERSION),
        )
        for path_norm, mtime_ns, size_bytes, res_json in cur:
            exp = expected.get(path_norm)
            if exp and exp[0] == mtime_ns and exp[1] == size_bytes:
                try:
                    hits[path_norm] = json.loads(res_json)
                except Exception:
                    continue
        return hits

    def save_batch(
        self,
        records: List[Tuple[str, int, int, Dict[str, Any]]],
        profile: str,
    ) -> None:
        if not records:
            return
        now = time.time()
        rows = [
            (
                _norm_key(path_str),
                profile,
                ENGINE_VERSION,
                mtime_ns,
                size_bytes,
                json.dumps(result, ensure_ascii=False),
                now,
            )
            for path_str, mtime_ns, size_bytes, result in records
        ]
        self.conn.executemany(
            """
            INSERT OR REPLACE INTO file_audits
            (path_norm, profile, engine_version, mtime_ns, size_bytes, result_json, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        self.conn.commit()

    def clear(self) -> None:
        self.conn.execute("DELETE FROM file_audits")
        self.conn.commit()

    def count(self) -> int:
        cur = self.conn.execute("SELECT COUNT(*) FROM file_audits")
        row = cur.fetchone()
        return int(row[0]) if row else 0

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass
