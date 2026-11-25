#!/usr/bin/env python3
"""
local_server.py — Servidor OPDS 1.2 local en Python para probar dist/ al instante
en tu Wi-Fi con tu Xteink / CrossPoint (mismas rutas que Cloudflare Pages Function).

Uso:
    python local_server.py
    python local_server.py --port 8080 --user oscar --password mipass
"""

import argparse
import base64
import html
import json
import math
import secrets
import socket
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

BASE_DIR = Path(__file__).resolve().parent
DIST_DIR = BASE_DIR / "dist"


def xml_escape(val) -> str:
    return html.escape(str(val or ""), quote=True)


def norm_search(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in nfkd if not unicodedata.combining(c)).lower().strip()


def get_lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def make_handler(catalog: dict, dist_dir: Path, auth_user: str, auth_pass: str):
    books = catalog.get("books", [])
    page_size = int(catalog.get("page_size", 25))
    updated = catalog.get("updated", "")

    def get_authors():
        m = {}
        for b in books:
            k = b["author_slug"]
            if k not in m:
                m[k] = {
                    "slug": k,
                    "name": b["author"],
                    "sort": b.get("author_sort", b["author"].lower()),
                    "displaySort": b.get("author_display_sort", b["author"]),
                    "books": [],
                }
            m[k]["books"].append(b)
        return sorted(m.values(), key=lambda x: x["sort"])

    def get_groups(field: str):
        m = {}
        for b in books:
            for v in b.get(field, []):
                m.setdefault(v, []).append(b)
        return sorted(m.items(), key=lambda kv: (-len(kv[1]), kv[0]))

    class OPDSHandler(BaseHTTPRequestHandler):
        def _origin(self) -> str:
            host = self.headers.get("Host") or f"localhost:{self.server.server_port}"
            return f"http://{host}"

        def _check_auth(self) -> bool:
            if not auth_user or not auth_pass:
                return True
            hdr = self.headers.get("Authorization", "")
            if not hdr.startswith("Basic "):
                return False
            try:
                raw = base64.b64decode(hdr[6:].strip()).decode("utf-8")
                u, p = raw.split(":", 1)
                return secrets.compare_digest(u, auth_user) and secrets.compare_digest(p, auth_pass)
            except Exception:
                return False

        def _send_bytes(self, code: int, content_type: str, data: bytes, extra_headers=None):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _send_atom(self, xml_str: str, kind: str = "navigation"):
            self._send_bytes(
                200,
                f"application/atom+xml;profile=opds-catalog;kind={kind};charset=utf-8",
                xml_str.encode("utf-8"),
            )

        def _feed_header(self, fid: str, title: str, self_url: str, origin: str, kind: str, extra_links=None) -> str:
            lines = [
                '<?xml version="1.0" encoding="UTF-8"?>',
                '<feed xmlns="http://www.w3.org/2005/Atom"',
                '      xmlns:dc="http://purl.org/dc/terms/"',
                '      xmlns:opds="http://opds-spec.org/2010/catalog">',
                f"  <id>{xml_escape(fid)}</id>",
                f"  <title>{xml_escape(title)}</title>",
                f"  <updated>{xml_escape(updated)}</updated>",
                f'  <link rel="self" href="{xml_escape(self_url)}" type="application/atom+xml;profile=opds-catalog;kind={kind}"/>',
                f'  <link rel="start" href="{xml_escape(origin + "/opds")}" type="application/atom+xml;profile=opds-catalog;kind=navigation"/>',
                f'  <link rel="search" href="{xml_escape(origin + "/opds/opensearch.xml")}" type="application/opensearchdescription+xml" title="Buscar libros"/>',
            ]
            for lnk in extra_links or []:
                lines.append(f"  {lnk}")
            return "\n".join(lines)

        def _nav_entry(self, eid: str, title: str, subtitle: str, href: str, kind: str = "navigation") -> str:
            return "\n".join([
                "  <entry>",
                f"    <id>{xml_escape(eid)}</id>",
                f"    <title>{xml_escape(title)}</title>",
                f"    <updated>{xml_escape(updated)}</updated>",
                f'    <content type="text">{xml_escape(subtitle)}</content>',
                f'    <link rel="subsection" href="{xml_escape(href)}" type="application/atom+xml;profile=opds-catalog;kind={kind}"/>',
                "  </entry>",
            ])

        def _book_entry(self, b: dict, origin: str) -> str:
            lines = [
                "  <entry>",
                f"    <id>{xml_escape(b['id'])}</id>",
                f"    <title>{xml_escape(b['title'])}</title>",
                f"    <updated>{xml_escape(b['updated'])}</updated>",
                f"    <author><name>{xml_escape(b['author'])}</name></author>",
                f"    <dc:language>{xml_escape(b.get('language', 'es'))}</dc:language>",
            ]
            bits = []
            if b.get("series"):
                bits.append(f"{b['series']} #{b['series_index']}" if b.get("series_index") else b["series"])
            if b.get("size"):
                bits.append(f"{max(1, round(b['size'] / 1024))} KB")
            parts = []
            if bits:
                parts.append(f"[{' · '.join(bits)}]")
            if b.get("summary"):
                parts.append(b["summary"])
            if parts:
                lines.append(f'    <summary type="text">{xml_escape(" ".join(parts))}</summary>')
            for t in b.get("tags", []):
                lines.append(f'    <category term="{xml_escape(t)}" label="{xml_escape(t)}"/>')
            if b.get("cover"):
                cu = origin + b["cover"]
                lines.append(f'    <link rel="http://opds-spec.org/image" href="{xml_escape(cu)}" type="image/jpeg"/>')
                lines.append(f'    <link rel="http://opds-spec.org/image/thumbnail" href="{xml_escape(cu)}" type="image/jpeg"/>')
            lines.append(
                f'    <link rel="http://opds-spec.org/acquisition" href="{xml_escape(origin + b["href"])}" type="application/epub+zip" length="{b.get("size", 0)}"/>'
            )
            lines.append("  </entry>")
            return "\n".join(lines)

        def _paginated(self, fid: str, title: str, items: list, page: int, base_url: str, origin: str):
            total_pages = max(1, math.ceil(len(items) / page_size))
            p = min(max(1, page), total_pages)
            sl = items[(p - 1) * page_size : p * page_size]

            def purl(n: int) -> str:
                sep = "&" if "?" in base_url else "?"
                return f"{base_url}{sep}page={n}" if n > 1 else base_url

            extra = []
            if p > 1:
                extra.append(f'<link rel="previous" href="{xml_escape(purl(p - 1))}" type="application/atom+xml;profile=opds-catalog;kind=acquisition"/>')
            if p < total_pages:
                extra.append(f'<link rel="next" href="{xml_escape(purl(p + 1))}" type="application/atom+xml;profile=opds-catalog;kind=acquisition"/>')

            lbl = f" ({p}/{total_pages})" if total_pages > 1 else ""
            hdr = self._feed_header(f"{fid}:p{p}", f"{title}{lbl}", purl(p), origin, "acquisition", extra)
            body = "\n".join(self._book_entry(b, origin) for b in sl)
            self._send_atom(f"{hdr}\n{body}\n</feed>", "acquisition")

        def do_GET(self):
            if not self._check_auth():
                self._send_bytes(
                    401,
                    "text/plain; charset=utf-8",
                    b"Autenticacion requerida",
                    {"WWW-Authenticate": 'Basic realm="Xteink Biblio OPDS", charset="UTF-8"'},
                )
                return

            parsed = urlparse(self.path)
            raw_path = parsed.path.rstrip("/") or "/"
            qs = parse_qs(parsed.query)
            page = int(qs.get("page", ["1"])[0] or "1")
            origin = self._origin()

            if raw_path.startswith("/books/") or raw_path.startswith("/covers/"):
                rel = unquote(raw_path.lstrip("/"))
                fpath = (dist_dir / rel).resolve()
                if not str(fpath).startswith(str(dist_dir.resolve())) or not fpath.is_file():
                    self._send_bytes(404, "text/plain", b"Not Found")
                    return
                ctype = "application/epub+zip" if raw_path.startswith("/books/") else "image/jpeg"
                extra = {"Content-Disposition": f'attachment; filename="{fpath.name}"'} if raw_path.startswith("/books/") else None
                self._send_bytes(200, ctype, fpath.read_bytes(), extra)
                return

            if raw_path == "/opds/opensearch.xml":
                xml = "\n".join([
                    '<?xml version="1.0" encoding="UTF-8"?>',
                    '<OpenSearchDescription xmlns="http://a9.com/-/spec/opensearch/1.1/">',
                    f"  <ShortName>{xml_escape(catalog['title'])}</ShortName>",
                    f"  <Description>Buscar en {xml_escape(catalog['title'])}</Description>",
                    f'  <Url type="application/atom+xml;profile=opds-catalog;kind=acquisition" template="{xml_escape(origin)}/opds/search?q={{searchTerms}}"/>',
                    "  <InputEncoding>UTF-8</InputEncoding>",
                    "  <OutputEncoding>UTF-8</OutputEncoding>",
                    "</OpenSearchDescription>",
                ])
                self._send_bytes(200, "application/opensearchdescription+xml; charset=utf-8", xml.encode("utf-8"))
                return

            if raw_path in ("/", "/opds"):
                authors = get_authors()
                cols = get_groups("collections")
                tags = get_groups("tags")
                hdr = self._feed_header("urn:xteink:opds:root", catalog["title"], f"{origin}/opds", origin, "navigation")
                entries = "\n".join([
                    self._nav_entry("urn:xteink:opds:all", f"Todos los libros ({len(books)})", "Catálogo completo A-Z", f"{origin}/opds/all", "acquisition"),
                    self._nav_entry("urn:xteink:opds:authors", f"Por Autor ({len(authors)})", "Agrupados por inicial", f"{origin}/opds/authors", "navigation"),
                    self._nav_entry("urn:xteink:opds:collections", f"Colecciones y Sagas ({len(cols)})", "Super Ficción, Ultramar, Premios…", f"{origin}/opds/collections", "navigation"),
                    self._nav_entry("urn:xteink:opds:tags", f"Géneros y Etiquetas ({len(tags)})", "Ciencia Ficción, Novela, Relatos…", f"{origin}/opds/tags", "navigation"),
                    self._nav_entry("urn:xteink:opds:recent", "Añadidos recientemente", "Últimos incorporados", f"{origin}/opds/recent", "acquisition"),
                ])
                self._send_atom(f"{hdr}\n{entries}\n</feed>", "navigation")
                return

            if raw_path == "/opds/all":
                self._paginated("urn:xteink:opds:all", "Todos los libros", books, page, f"{origin}/opds/all", origin)
                return

            if raw_path == "/opds/recent":
                rec = sorted(books, key=lambda b: b.get("updated", ""), reverse=True)
                self._paginated("urn:xteink:opds:recent", "Añadidos recientemente", rec, page, f"{origin}/opds/recent", origin)
                return

            if raw_path == "/opds/authors":
                lmap = {}
                for a in get_authors():
                    ch = (a["sort"][0] if a["sort"] else "#").upper()
                    L = ch if "A" <= ch <= "Z" else "#"
                    lmap.setdefault(L, []).append(a)
                hdr = self._feed_header("urn:xteink:opds:authors", "Autores (A-Z)", f"{origin}/opds/authors", origin, "navigation")
                entries = "\n".join(
                    self._nav_entry(
                        f"urn:xteink:opds:authors:letter:{L}",
                        f"{L} ({len(lst)} autores · {sum(len(a['books']) for a in lst)} libros)",
                        ", ".join(a["name"] for a in lst[:4]),
                        f"{origin}/opds/authors/letter/{quote(L)}",
                    )
                    for L, lst in sorted(lmap.items())
                )
                self._send_atom(f"{hdr}\n{entries}\n</feed>", "navigation")
                return

            if raw_path.startswith("/opds/authors/letter/"):
                L = unquote(raw_path[len("/opds/authors/letter/") :]).upper()
                alist = [a for a in get_authors() if ((a["sort"][0].upper() if a["sort"] else "#") if (a["sort"] and "a" <= a["sort"][0].lower() <= "z") else "#") == L]
                hdr = self._feed_header(f"urn:xteink:opds:authors:letter:{L}", f"Autores — {L}", f"{origin}/opds/authors/letter/{quote(L)}", origin, "navigation")
                entries = "\n".join(
                    self._nav_entry(f"urn:xteink:opds:author:{a['slug']}", f"{a['displaySort']} ({len(a['books'])})", f"{len(a['books'])} libros de {a['name']}", f"{origin}/opds/author/{quote(a['slug'])}", "acquisition")
                    for a in alist
                )
                self._send_atom(f"{hdr}\n{entries}\n</feed>", "navigation")
                return

            if raw_path.startswith("/opds/author/"):
                slug = unquote(raw_path[len("/opds/author/") :])
                flt = [b for b in books if b["author_slug"] == slug]
                name = flt[0]["author"] if flt else slug
                self._paginated(f"urn:xteink:opds:author:{slug}", name, flt, page, f"{origin}/opds/author/{quote(slug)}", origin)
                return

            if raw_path == "/opds/collections":
                groups = get_groups("collections")
                hdr = self._feed_header("urn:xteink:opds:collections", "Colecciones y Sagas", f"{origin}/opds/collections", origin, "navigation")
                entries = "\n".join(
                    self._nav_entry(f"urn:xteink:opds:collection:{n}", f"{n} ({len(lst)})", f"{len(lst)} libros", f"{origin}/opds/collection/{quote(n)}", "acquisition")
                    for n, lst in groups
                )
                self._send_atom(f"{hdr}\n{entries}\n</feed>", "navigation")
                return

            if raw_path.startswith("/opds/collection/"):
                name = unquote(raw_path[len("/opds/collection/") :])
                flt = [b for b in books if name in b.get("collections", [])]
                self._paginated(f"urn:xteink:opds:collection:{name}", name, flt, page, f"{origin}/opds/collection/{quote(name)}", origin)
                return

            if raw_path == "/opds/tags":
                groups = get_groups("tags")
                hdr = self._feed_header("urn:xteink:opds:tags", "Géneros y Etiquetas", f"{origin}/opds/tags", origin, "navigation")
                entries = "\n".join(
                    self._nav_entry(f"urn:xteink:opds:tag:{n}", f"{n} ({len(lst)})", f"{len(lst)} libros", f"{origin}/opds/tag/{quote(n)}", "acquisition")
                    for n, lst in groups
                )
                self._send_atom(f"{hdr}\n{entries}\n</feed>", "navigation")
                return

            if raw_path.startswith("/opds/tag/"):
                name = unquote(raw_path[len("/opds/tag/") :])
                flt = [b for b in books if name in b.get("tags", [])]
                self._paginated(f"urn:xteink:opds:tag:{name}", name, flt, page, f"{origin}/opds/tag/{quote(name)}", origin)
                return

            if raw_path == "/opds/search":
                q = (qs.get("q", [""])[0] or "").strip()
                terms = norm_search(q).split()
                flt = []
                if terms:
                    for b in books:
                        hay = norm_search(f"{b['title']} {b['author']} {b.get('series','')} {' '.join(b.get('collections',[]))} {' '.join(b.get('tags',[]))}")
                        if all(t in hay for t in terms):
                            flt.append(b)
                base = f"{origin}/opds/search?q={quote(q)}" if q else f"{origin}/opds/search"
                self._paginated(f"urn:xteink:opds:search:{q}", f"Buscar: {q} ({len(flt)})" if q else "Búsqueda", flt, page, base, origin)
                return

            self._send_bytes(404, "text/plain", b"Not Found")

    return OPDSHandler


def main():
    parser = argparse.ArgumentParser(description="Servidor OPDS local de prueba para Xteink.")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--user", default="", help="Usuario opcional para probar Basic Auth")
    parser.add_argument("--password", default="", help="Contraseña opcional para probar Basic Auth")
    args = parser.parse_args()

    cat_path = DIST_DIR / "catalog.json"
    if not cat_path.exists():
        print("[ERROR] No existe dist/catalog.json. Ejecuta primero: python build_catalog.py")
        raise SystemExit(1)

    catalog = json.loads(cat_path.read_text(encoding="utf-8"))
    lan_ip = get_lan_ip()
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(catalog, DIST_DIR, args.user, args.password))

    print("=" * 60)
    print(f"  {catalog['title']} — Servidor OPDS local ({catalog['book_count']} libros)")
    print("=" * 60)
    print(f"  URL en este PC   : http://127.0.0.1:{args.port}/opds")
    print(f"  URL en tu Xteink : http://{lan_ip}:{args.port}/opds")
    if args.user and args.password:
        print(f"  Basic Auth       : ACTIVA (usuario: {args.user})")
    else:
        print("  Basic Auth       : desactivada (usa --user y --password para probarla)")
    print("  Pulsa Ctrl+C para detener.")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nServidor detenido.")


if __name__ == "__main__":
    main()
