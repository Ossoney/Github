"""
Enriquecedor Online en Cascada con Caché SQLite (Bloque 3, 100% opt-in).
Cascada respetuosa con límites de tasa y diseñada para grandes bibliotecas:
  1. Caché local SQLite (epub_online_cache.sqlite en modo WAL):
     - Nunca repite consultas por el mismo ISBN o (autor, título).
     - Guarda portadas descargadas como BLOB JPEG validado (sRGB, >=250 px).
     - Cachea también resultados negativos (NOT_FOUND) con TTL de 30 días.
  2. Open Library Search API + Works API + Covers API (gratuita, sin clave, <=2.5 req/s).
  3. Google Books API (solo si aún falta sinopsis en español o portada; respeta cuota diaria en SQLite).

Seguridad editorial:
  - Exige coincidencia estricta de título y autor (>=0.72) para evitar contaminar libros con datos erróneos.
  - Se invoca únicamente para libros con huecos reales (sin portada, sinopsis, géneros o ISBN).
"""

import datetime
import io
import json
import os
import re
import sqlite3
import time
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from PIL import Image, UnidentifiedImageError

from audit_modules.epub_checks import _is_solid_image
from audit_modules.utils import logger, print_progress
from .fix_metadata import SUBJECT_EN_TO_ES

USER_AGENT = "EPUBaudit-Norm/1.1 (+https://github.com/Ossoney/Github; local-library-tool)"
NOT_FOUND_TTL_SECONDS = 30 * 24 * 3600  # 30 días


def _norm_key_text(text: str) -> str:
    s = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii").lower()
    s = re.sub(r"[\[\(].*?[\]\)]", " ", s)
    return " ".join(re.findall(r"[a-z0-9]+", s))


def _make_cache_key(title: str, author: str, isbn: str = "") -> str:
    clean_isbn = re.sub(r"[^0-9X]", "", (isbn or "").upper())
    if len(clean_isbn) in (10, 13):
        return f"isbn:{clean_isbn}"
    return f"at:{_norm_key_text(author)}|{_norm_key_text(title)}"


def _strict_book_match(
    q_title: str,
    q_author: str,
    cand_title: str,
    cand_authors: List[str],
    isbn_match: bool = False,
) -> bool:
    if isbn_match:
        return True
    nt_q = _norm_key_text(q_title)
    nt_c = _norm_key_text(cand_title)
    if not nt_q or not nt_c:
        return False
    title_sim = SequenceMatcher(None, nt_q, nt_c).ratio()
    if title_sim < 0.72 and nt_q not in nt_c and nt_c not in nt_q:
        return False

    na_q = _norm_key_text(q_author)
    if not na_q or na_q in ("vvaa", "varios", "anonimo"):
        return title_sim >= 0.85

    q_tokens = set(na_q.split())
    for ca in cand_authors:
        ca_tokens = set(_norm_key_text(ca).split())
        if q_tokens & ca_tokens:
            # Al menos el apellido (token más largo) debe coincidir
            longest_q = max(q_tokens, key=len)
            if any(SequenceMatcher(None, longest_q, ct).ratio() >= 0.82 for ct in ca_tokens):
                return True
    return False


def _validate_and_normalize_cover_bytes(raw: bytes, min_width: int = 250) -> Optional[bytes]:
    if not raw or len(raw) < 3000:
        return None
    try:
        with Image.open(io.BytesIO(raw)) as im:
            im.load()
            w, h = im.size
            if w < min_width or h < 300:
                return None
            if _is_solid_image(im):
                return None
            work = im
            if work.mode in ("RGBA", "LA") or (work.mode == "P" and "transparency" in work.info):
                bg = Image.new("RGB", work.size, (255, 255, 255))
                w_rgba = work.convert("RGBA")
                bg.paste(w_rgba, mask=w_rgba.split()[-1])
                work = bg
            elif work.mode != "RGB":
                work = work.convert("RGB")
            if w > 1200:
                nh = int(h * (1200 / w))
                work = work.resize((1200, nh), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            work.save(out, format="JPEG", quality=90, optimize=True)
            return out.getvalue()
    except (UnidentifiedImageError, OSError, Exception):
        return None


_OL_NOISE_SUBJECT_RE = re.compile(
    r"^(?:open library|protected daisy|accessible book|in library|overdrive|lending library|"
    r"new york times|bestseller|large type|reading level|spanish language|translations into|"
    r"fiction in spanish|general|award|hugo award|nebula award|pulitzer|internet archive)",
    re.I,
)


def _map_subjects_to_spanish(raw_subjects: List[str], limit: int = 6) -> List[str]:
    out: List[str] = []
    seen = set()
    for s in raw_subjects or []:
        # Separar encabezados concatenados de Library of Congress ('Fiction, science fiction, general', 'A -- B')
        for piece in re.split(r"[,;/]|--", str(s)):
            clean = " ".join(piece.split()).strip(" .:-")
            if not clean or len(clean) < 3 or len(clean) > 40:
                continue
            if _OL_NOISE_SUBJECT_RE.search(clean) or "(" in clean:
                continue
            low = clean.lower()
            if low in SUBJECT_EN_TO_ES:
                mapped = SUBJECT_EN_TO_ES[low]
                if not mapped:
                    continue
                clean = mapped
            key = _norm_key_text(clean)
            if key and key not in seen:
                seen.add(key)
                out.append(clean)
            if len(out) >= limit:
                return out
    return out


class OnlineEnricher:
    """Cliente con caché SQLite persistente y cascada Open Library -> Google Books."""

    def __init__(
        self,
        cache_db_path: Path,
        google_api_key: str = "",
        google_daily_limit: int = 900,
        ol_min_interval: float = 0.40,
        gb_min_interval: float = 0.25,
        timeout: float = 8.0,
        http_get: Optional[Callable[..., Any]] = None,
    ):
        self.cache_db_path = Path(cache_db_path)
        self.cache_db_path.parent.mkdir(parents=True, exist_ok=True)
        self.google_api_key = (google_api_key or os.environ.get("GOOGLE_BOOKS_API_KEY", "")).strip()
        self.google_daily_limit = max(0, int(google_daily_limit))
        self.ol_min_interval = ol_min_interval
        self.gb_min_interval = gb_min_interval
        self.timeout = timeout
        self._last_ol = 0.0
        self._last_gb = 0.0

        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT})
        retry_cfg = Retry(total=2, backoff_factor=0.6, status_forcelist=(500, 502, 503, 504), allowed_methods=("GET",))
        adapter = HTTPAdapter(max_retries=retry_cfg)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)
        self._http_get = http_get or self.session.get
        self._custom_http = http_get is not None
        self._gb_rate_limited = False

        self.conn = sqlite3.connect(str(self.cache_db_path), timeout=30)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self._init_schema()

        self.stats = {
            "cache_hits": 0,
            "ol_queries": 0,
            "gb_queries": 0,
            "enriched": 0,
            "covers_downloaded": 0,
            "not_found": 0,
            "errors": 0,
        }

    def _init_schema(self) -> None:
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS book_enrichment (
                cache_key TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                status TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                cover_blob BLOB,
                updated_at REAL NOT NULL
            )
            """
        )
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS api_quota (
                provider TEXT NOT NULL,
                day_str TEXT NOT NULL,
                count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (provider, day_str)
            )
            """
        )
        self.conn.commit()

    def close(self) -> None:
        try:
            self.session.close()
        except Exception:
            pass
        try:
            self.conn.close()
        except Exception:
            pass

    def _get_cached(self, key: str) -> Optional[Dict[str, Any]]:
        cur = self.conn.execute(
            "SELECT source, status, payload_json, cover_blob, updated_at FROM book_enrichment WHERE cache_key = ?",
            (key,),
        )
        row = cur.fetchone()
        if not row:
            return None
        source, status, payload_json, cover_blob, updated_at = row
        if status == "NOT_FOUND" and (time.time() - updated_at) > NOT_FOUND_TTL_SECONDS:
            return None
        try:
            data = json.loads(payload_json)
        except Exception:
            data = {}
        data["_cache_status"] = status
        data["source"] = source
        if cover_blob:
            data["cover_bytes"] = bytes(cover_blob)
        return data

    def _save_cache(self, key: str, source: str, status: str, payload: Dict[str, Any], cover_bytes: Optional[bytes]) -> None:
        clean_payload = {k: v for k, v in payload.items() if k not in ("cover_bytes", "_cache_status")}
        self.conn.execute(
            """
            INSERT OR REPLACE INTO book_enrichment
            (cache_key, source, status, payload_json, cover_blob, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                key,
                source,
                status,
                json.dumps(clean_payload, ensure_ascii=False),
                sqlite3.Binary(cover_bytes) if cover_bytes else None,
                time.time(),
            ),
        )
        self.conn.commit()

    def _can_use_google(self) -> bool:
        if self._gb_rate_limited or self.google_daily_limit <= 0:
            return False
        # Sin API key en tráfico real, Google Books devuelve 429 inmediatamente sobre su cuota anónima
        if not self.google_api_key and not self._custom_http:
            return False
        today = datetime.date.today().isoformat()
        cur = self.conn.execute(
            "SELECT count FROM api_quota WHERE provider = 'google_books' AND day_str = ?",
            (today,),
        )
        row = cur.fetchone()
        used = int(row[0]) if row else 0
        return used < self.google_daily_limit

    def _inc_quota(self, provider: str) -> None:
        today = datetime.date.today().isoformat()
        self.conn.execute(
            """
            INSERT INTO api_quota (provider, day_str, count) VALUES (?, ?, 1)
            ON CONFLICT(provider, day_str) DO UPDATE SET count = count + 1
            """,
            (provider, today),
        )
        self.conn.commit()

    def _throttle_ol(self) -> None:
        dt = time.time() - self._last_ol
        if dt < self.ol_min_interval:
            time.sleep(self.ol_min_interval - dt)
        self._last_ol = time.time()

    def _throttle_gb(self) -> None:
        dt = time.time() - self._last_gb
        if dt < self.gb_min_interval:
            time.sleep(self.gb_min_interval - dt)
        self._last_gb = time.time()

    def _query_open_library(self, title: str, author: str, isbn: str, need_cover: bool) -> Tuple[Dict[str, Any], bool]:
        """Consulta Open Library y devuelve (resultado, transient_error)."""
        result: Dict[str, Any] = {}
        ol_fields = "key,title,author_name,first_publish_year,isbn,subject,cover_i"
        try:
            self._throttle_ol()
            self.stats["ol_queries"] += 1
            params: Dict[str, Any] = {"limit": 5, "fields": ol_fields}
            isbn_mode = False
            if isbn:
                params["isbn"] = isbn
                isbn_mode = True
            else:
                params["title"] = title
                if author and _norm_key_text(author) not in ("vvaa", "varios", "anonimo"):
                    params["author"] = author

            resp = self._http_get("https://openlibrary.org/search.json", params=params, timeout=self.timeout)
            status = getattr(resp, "status_code", 0)
            if status in (429, 500, 502, 503, 504):
                return result, True
            if status != 200:
                return result, False
            docs = resp.json().get("docs") or []

            # Fallback con parámetro q= (Open Library indexa títulos traducidos al español mejor en q=)
            if not docs and not isbn_mode and title:
                self._throttle_ol()
                self.stats["ol_queries"] += 1
                q_str = f"{title} {author}".strip() if (author and _norm_key_text(author) not in ("vvaa", "varios", "anonimo")) else title
                resp2 = self._http_get(
                    "https://openlibrary.org/search.json",
                    params={"q": q_str, "limit": 5, "fields": ol_fields},
                    timeout=self.timeout,
                )
                if getattr(resp2, "status_code", 0) == 200:
                    docs = resp2.json().get("docs") or []

            matched_doc = None
            for doc in docs:
                c_title = doc.get("title") or ""
                c_authors = doc.get("author_name") or []
                if _strict_book_match(title, author, c_title, c_authors, isbn_match=isbn_mode):
                    matched_doc = doc
                    break
            if not matched_doc:
                return result, False

            result["source"] = "openlibrary"
            if matched_doc.get("first_publish_year"):
                result["year"] = str(matched_doc["first_publish_year"])
            isbns = matched_doc.get("isbn") or []
            isbn13 = [i for i in isbns if len(str(i)) == 13 and str(i).startswith(("978", "979"))]
            if isbn13:
                result["isbn"] = str(isbn13[0])
            elif isbns:
                result["isbn"] = str(isbns[0])

            raw_subjs = matched_doc.get("subject") or []
            mapped_subjs = _map_subjects_to_spanish(raw_subjs)
            if mapped_subjs:
                result["subjects"] = mapped_subjs

            # Intentar obtener sinopsis desde /works/{key}.json si hay work key
            work_key = matched_doc.get("key")
            if work_key and str(work_key).startswith("/works/"):
                self._throttle_ol()
                wresp = self._http_get(f"https://openlibrary.org{work_key}.json", timeout=self.timeout)
                if getattr(wresp, "status_code", 0) == 200:
                    wdata = wresp.json()
                    desc = wdata.get("description")
                    if isinstance(desc, dict):
                        desc = desc.get("value", "")
                    if isinstance(desc, str) and len(desc.strip()) >= 30:
                        result["description"] = desc.strip()[:1800]

            # Descargar portada si hace falta y existe cover_i
            cover_i = matched_doc.get("cover_i")
            if need_cover and cover_i:
                self._throttle_ol()
                cresp = self._http_get(f"https://covers.openlibrary.org/b/id/{cover_i}-L.jpg", timeout=self.timeout)
                if getattr(cresp, "status_code", 0) == 200:
                    valid_jpg = _validate_and_normalize_cover_bytes(cresp.content)
                    if valid_jpg:
                        result["cover_bytes"] = valid_jpg
                        self.stats["covers_downloaded"] += 1
            return result, False
        except Exception as e:
            self.stats["errors"] += 1
            logger.write(f"[ONLINE OL ERROR] {title}: {e}")
            return result, True

    def _query_google_books(self, title: str, author: str, isbn: str, need_cover: bool) -> Tuple[Dict[str, Any], bool]:
        result: Dict[str, Any] = {}
        if not self._can_use_google():
            return result, False
        try:
            self._throttle_gb()
            self._inc_quota("google_books")
            self.stats["gb_queries"] += 1

            isbn_mode = False
            if isbn:
                q = f"isbn:{isbn}"
                isbn_mode = True
            else:
                q = f'intitle:"{title}"'
                if author and _norm_key_text(author) not in ("vvaa", "varios", "anonimo"):
                    q += f' inauthor:"{author}"'

            params: Dict[str, Any] = {"q": q, "maxResults": 3, "langRestrict": "es"}
            if self.google_api_key:
                params["key"] = self.google_api_key

            resp = self._http_get("https://www.googleapis.com/books/v1/volumes", params=params, timeout=self.timeout)
            status = getattr(resp, "status_code", 0)
            if status == 429:
                self._gb_rate_limited = True
                logger.write("[ONLINE GB] Cuota 429 alcanzada; Google Books pausado para el resto de la sesión.")
                return result, True
            if status != 200:
                return result, status >= 500
            items = resp.json().get("items") or []
            matched_vi = None
            for it in items:
                vi = it.get("volumeInfo") or {}
                if _strict_book_match(title, author, vi.get("title", ""), vi.get("authors") or [], isbn_match=isbn_mode):
                    matched_vi = vi
                    break
            if not matched_vi:
                return result, False

            result["source"] = "google_books"
            desc = (matched_vi.get("description") or "").strip()
            if len(desc) >= 30:
                result["description"] = desc[:1800]

            cats = _map_subjects_to_spanish(matched_vi.get("categories") or [])
            if cats:
                result["subjects"] = cats

            pub_date = (matched_vi.get("publishedDate") or "").strip()
            m_y = re.match(r"^(\d{4})", pub_date)
            if m_y:
                result["year"] = m_y.group(1)

            for ind in matched_vi.get("industryIdentifiers") or []:
                if ind.get("type") == "ISBN_13" and ind.get("identifier"):
                    result["isbn"] = str(ind["identifier"])
                    break

            if need_cover:
                img_links = matched_vi.get("imageLinks") or {}
                img_url = img_links.get("medium") or img_links.get("thumbnail") or img_links.get("smallThumbnail")
                if img_url:
                    img_url = img_url.replace("http://", "https://").replace("&edge=curl", "")
                    cresp = self._http_get(img_url, timeout=self.timeout)
                    if getattr(cresp, "status_code", 0) == 200:
                        valid_jpg = _validate_and_normalize_cover_bytes(cresp.content, min_width=180)
                        if valid_jpg:
                            result["cover_bytes"] = valid_jpg
                            self.stats["covers_downloaded"] += 1
            return result, False
        except Exception as e:
            self.stats["errors"] += 1
            logger.write(f"[ONLINE GB ERROR] {title}: {e}")
            return result, True

    def lookup(
        self,
        title: str,
        author: str,
        isbn: str = "",
        need_cover: bool = False,
        need_description: bool = False,
        need_subjects: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """
        Busca enriquecimiento para un libro usando Caché SQLite -> Open Library -> Google Books.
        Devuelve diccionario con los campos encontrados (o None si no hay coincidencia).
        """
        if not isbn and not title:
            return None

        key = _make_cache_key(title, author, isbn)
        cached = self._get_cached(key)
        if cached is not None:
            self.stats["cache_hits"] += 1
            if cached.get("_cache_status") == "NOT_FOUND":
                return None
            return cached

        # 1. Open Library
        merged, ol_err = self._query_open_library(title, author, isbn, need_cover=need_cover)

        # 2. Google Books solo si está configurado y aún falta sinopsis, portada o géneros
        gb_err = False
        still_need_desc = need_description and not merged.get("description")
        still_need_cov = need_cover and not merged.get("cover_bytes")
        still_need_subjs = need_subjects and not merged.get("subjects")
        if still_need_desc or still_need_cov or still_need_subjs:
            gb_res, gb_err = self._query_google_books(title, author, isbn, need_cover=still_need_cov)
            if gb_res:
                if gb_res.get("description") and (not merged.get("description") or still_need_desc):
                    merged["description"] = gb_res["description"]
                if gb_res.get("cover_bytes") and not merged.get("cover_bytes"):
                    merged["cover_bytes"] = gb_res["cover_bytes"]
                if gb_res.get("subjects") and not merged.get("subjects"):
                    merged["subjects"] = gb_res["subjects"]
                if gb_res.get("isbn") and not merged.get("isbn"):
                    merged["isbn"] = gb_res["isbn"]
                if gb_res.get("year") and not merged.get("year"):
                    merged["year"] = gb_res["year"]
                merged["source"] = (
                    f"{merged['source']}+google_books"
                    if merged.get("source") and merged["source"] != "google_books"
                    else "google_books"
                )

        if not merged or not any(merged.get(k) for k in ("description", "subjects", "isbn", "year", "cover_bytes")):
            # Nunca cachear NOT_FOUND si hubo un error transitorio de red o 429
            if not ol_err and not gb_err:
                self._save_cache(key, "none", "NOT_FOUND", {}, None)
            self.stats["not_found"] += 1
            return None

        self._save_cache(key, merged.get("source", "online"), "FOUND", merged, merged.get("cover_bytes"))
        self.stats["enriched"] += 1
        return merged


def pre_enrich_library_gaps(
    epub_paths: List[Path],
    config: Dict[str, Any],
    cache_db_path: Path,
    show_progress: bool = True,
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, int]]:
    """
    Fase previa de enriquecimiento online controlada (con rate-limit y caché SQLite)
    antes de lanzar el ProcessPoolExecutor. Solo consulta libros que realmente tienen huecos.
    Devuelve ({file_path_str: enrichment_dict}, stats_dict).
    """
    from audit_modules.epub_checks import audit_single_epub
    from .fix_metadata import file_as_to_display, parse_filename_components

    norm_cfg = config.get("normalizer", {})
    enricher = OnlineEnricher(
        cache_db_path=cache_db_path,
        google_api_key=norm_cfg.get("google_books_api_key", ""),
        google_daily_limit=int(norm_cfg.get("google_daily_limit", 900)),
    )

    fast_cfg = dict(config)
    fast_cfg["profile"] = "fast"

    # Detectar qué archivos tienen huecos reales (sin portada, sinopsis, géneros o ISBN)
    candidates = []
    for p in epub_paths:
        a = audit_single_epub(str(p), fast_cfg)
        codes = {i["code"] for i in a.get("issues", [])}
        need_cover = "IMG-001" in codes
        need_desc = "META-009" in codes
        need_subjs = "META-010" in codes
        if not (need_cover or need_desc or need_subjs):
            continue
        m = a.get("meta", {})
        fn = parse_filename_components(p)
        title = m.get("title") or fn["title_raw"]
        author = (m.get("authors") or [""])[0] or file_as_to_display(fn["author_raw"])
        isbn = m.get("isbn") or ""
        if title or isbn:
            candidates.append((str(p), title, author, isbn, need_cover, need_desc, need_subjs))

    results: Dict[str, Dict[str, Any]] = {}
    if show_progress:
        print(f"Enriquecimiento online (Open Library -> Google Books): {len(candidates):,} libros con huecos de {len(epub_paths):,}...")

    try:
        for idx, (p_str, title, author, isbn, need_cov, need_desc, need_subjs) in enumerate(candidates, 1):
            data = enricher.lookup(
                title=title,
                author=author,
                isbn=isbn,
                need_cover=need_cov,
                need_description=need_desc,
                need_subjects=need_subjs,
            )
            if data:
                results[p_str] = data
            if show_progress and (idx % 5 == 0 or idx == len(candidates)):
                print_progress(
                    idx,
                    len(candidates),
                    prefix="Online:",
                    suffix=f"ok={enricher.stats['enriched']} cache={enricher.stats['cache_hits']} cov={enricher.stats['covers_downloaded']}",
                )
    finally:
        stats = dict(enricher.stats)
        enricher.close()

    return results, stats
