#!/usr/bin/env python3
"""
local_server.py — Servidor OPDS 1.2 local en Python (espejo 1:1 de functions/[[path]].js).
Sirve exactamente la estructura de carpetas de dist/catalog.json.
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


def encode_folder_path(path: str) -> str:
    return "/".join(quote(seg, safe="") for seg in path.split("/") if seg)


def decode_folder_path(raw: str) -> str:
    return "/".join(unquote(seg) for seg in raw.split("/") if seg)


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
    folders = catalog.get("folders", {})
    books = catalog.get("books", [])
    page_size = int(catalog.get("page_size", 25))
    updated = catalog.get("updated", "")

    class OPDSHandler(BaseHTTPRequestHandler):
        def _origin(self) -> str:
            host = self.headers.get("Host") or f"localhost:{self.server.server_port}"
            return f"http://{host}"

        def _folder_href(self, origin: str, fpath: str) -> str:
            return f"{origin}/opds/folder/{encode_folder_path(fpath)}" if fpath else f"{origin}/opds"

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

        def _folder_entry(self, node: dict, origin: str) -> str:
            has_books = len(node.get("book_indices", [])) > 0
            has_subs = len(node.get("subfolders", [])) > 0
            kind = "acquisition" if (has_books and not has_subs) else "navigation"
            cnt = node.get("total_books", 0)
            txt = f"{cnt} {'libro' if cnt == 1 else 'libros'}"
            if has_subs:
                txt += f" · {len(node['subfolders'])} carpetas"
            return "\n".join([
                "  <entry>",
                f'    <id>{xml_escape("urn:xteink:folder:" + node["path"])}</id>',
                f'    <title>{xml_escape(f"{node["name"]} ({cnt})")}</title>',
                f"    <updated>{xml_escape(updated)}</updated>",
                f'    <content type="text">{xml_escape(txt)}</content>',
                f'    <link rel="subsection" href="{xml_escape(self._folder_href(origin, node["path"]))}" type="application/atom+xml;profile=opds-catalog;kind={kind}"/>',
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
            parts = []
            if b.get("size"):
                parts.append(f"[{max(1, round(b['size'] / 1024))} KB]")
            if b.get("summary"):
                parts.append(b["summary"])
            if parts:
                lines.append(f'    <summary type="text">{xml_escape(" ".join(parts))}</summary>')
            if b.get("cover"):
                cu = origin + b["cover"]
                lines.append(f'    <link rel="http://opds-spec.org/image" href="{xml_escape(cu)}" type="image/jpeg"/>')
                lines.append(f'    <link rel="http://opds-spec.org/image/thumbnail" href="{xml_escape(cu)}" type="image/jpeg"/>')
            lines.append(
                f'    <link rel="http://opds-spec.org/acquisition" href="{xml_escape(origin + b["href"])}" type="application/epub+zip" length="{b.get("size", 0)}"/>'
            )
            lines.append("  </entry>")
            return "\n".join(lines)

        def _render_folder(self, node: dict, page: int, origin: str):
            subs = node.get("subfolders", [])
            bidx = node.get("book_indices", [])
            has_books = len(bidx) > 0
            kind = "acquisition" if (has_books and not subs) else "navigation"
            base = self._folder_href(origin, node["path"])

            def purl(n: int) -> str:
                return f"{base}?page={n}" if n > 1 else base

            total_pages = max(1, math.ceil(len(bidx) / page_size)) if has_books else 1
            p = min(max(1, page), total_pages)
            extra = []
            if node.get("parent") is not None:
                extra.append(f'<link rel="up" href="{xml_escape(self._folder_href(origin, node["parent"]))}" type="application/atom+xml;profile=opds-catalog;kind=navigation"/>')
            if p > 1:
                extra.append(f'<link rel="previous" href="{xml_escape(purl(p - 1))}" type="application/atom+xml;profile=opds-catalog;kind={kind}"/>')
            if p < total_pages:
                extra.append(f'<link rel="next" href="{xml_escape(purl(p + 1))}" type="application/atom+xml;profile=opds-catalog;kind={kind}"/>')

            lbl = f" ({p}/{total_pages})" if total_pages > 1 else ""
            fid = f"urn:xteink:folder:{node['path']}:p{p}" if node["path"] else f"urn:xteink:opds:root:p{p}"
            hdr = self._feed_header(fid, f"{node['name']}{lbl}", purl(p), origin, kind, extra)
            entries = []
            if p == 1:
                for sp in subs:
                    if sp in folders:
                        entries.append(self._folder_entry(folders[sp], origin))
            if has_books:
                for idx in bidx[(p - 1) * page_size : p * page_size]:
                    entries.append(self._book_entry(books[idx], origin))
            self._send_atom(f"{hdr}\n" + "\n".join(entries) + "\n</feed>", kind)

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

            if raw_path == "/opds/search":
                q = (qs.get("q", [""])[0] or "").strip()
                terms = norm_search(q).split()
                flt = [
                    b for b in books
                    if terms and all(t in norm_search(f"{b['title']} {b['author']} {b.get('folder','')} {b.get('filename','')}") for t in terms)
                ]
                total_pages = max(1, math.ceil(len(flt) / page_size))
                p = min(max(1, page), total_pages)
                sl = flt[(p - 1) * page_size : p * page_size]
                base = f"{origin}/opds/search?q={quote(q)}" if q else f"{origin}/opds/search"
                sep = "&" if "?" in base else "?"
                purl = lambda n: f"{base}{sep}page={n}" if n > 1 else base
                extra = []
                if p > 1:
                    extra.append(f'<link rel="previous" href="{xml_escape(purl(p - 1))}" type="application/atom+xml;profile=opds-catalog;kind=acquisition"/>')
                if p < total_pages:
                    extra.append(f'<link rel="next" href="{xml_escape(purl(p + 1))}" type="application/atom+xml;profile=opds-catalog;kind=acquisition"/>')
                lbl = f" ({p}/{total_pages})" if total_pages > 1 else ""
                title = f"Buscar: {q} ({len(flt)}){lbl}" if q else "Búsqueda"
                hdr = self._feed_header(f"urn:xteink:opds:search:{q}:p{p}", title, purl(p), origin, "acquisition", extra)
                body = "\n".join(self._book_entry(b, origin) for b in sl)
                self._send_atom(f"{hdr}\n{body}\n</feed>", "acquisition")
                return

            if raw_path in ("/", "/opds"):
                self._render_folder(folders[""], page, origin)
                return

            if raw_path.startswith("/opds/folder/"):
                fp = decode_folder_path(raw_path[len("/opds/folder/") :])
                node = folders.get(fp)
                if not node:
                    self._send_bytes(404, "text/plain", b"Carpeta no encontrada")
                    return
                self._render_folder(node, page, origin)
                return

            self._send_bytes(404, "text/plain", b"Not Found")

    return OPDSHandler


def main():
    parser = argparse.ArgumentParser(description="Servidor OPDS local por carpetas para Xteink.")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--user", default="")
    parser.add_argument("--password", default="")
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
    print("  Pulsa Ctrl+C para detener.")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nServidor detenido.")


if __name__ == "__main__":
    main()
