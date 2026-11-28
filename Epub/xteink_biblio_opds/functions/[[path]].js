/**
 * Cloudflare Pages Function — Servidor OPDS 1.2 por carpetas exactas + OpenSearch + HTTP Basic Auth
 * Optimizado para lectores e-ink (Xteink X3 / X4 / X4 Pro + CrossPoint).
 *
 * Muestra únicamente las carpetas y libros tal como están en la biblioteca fuente,
 * sin categorías ni agrupaciones inventadas.
 *
 * Variables de entorno (Cloudflare Pages -> Settings -> Environment Variables):
 *   OPDS_USER : Usuario HTTP Basic Auth
 *   OPDS_PASS : Contraseña HTTP Basic Auth
 */

let cachedCatalog = null;

function xmlEscape(str) {
  return String(str ?? "")
    .replace(/[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]/g, "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&apos;");
}

function normalizeSearch(str) {
  return String(str ?? "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .trim();
}

function encodeFolderPath(path) {
  return path
    .split("/")
    .filter(Boolean)
    .map((seg) => encodeURIComponent(seg))
    .join("/");
}

function decodeFolderPath(raw) {
  return raw
    .split("/")
    .filter(Boolean)
    .map((seg) => decodeURIComponent(seg))
    .join("/");
}

function timingSafeEqual(a, b) {
  const enc = new TextEncoder();
  const ba = enc.encode(a);
  const bb = enc.encode(b);
  if (ba.length !== bb.length) return false;
  let diff = 0;
  for (let i = 0; i < ba.length; i++) diff |= ba[i] ^ bb[i];
  return diff === 0;
}

function checkBasicAuth(request, env) {
  const expectedUser = env.OPDS_USER || "";
  const expectedPass = env.OPDS_PASS || "";
  if (!expectedUser || !expectedPass) {
    return { ok: true, protected: false };
  }

  const header = request.headers.get("Authorization") || "";
  if (!header.startsWith("Basic ")) {
    return { ok: false, protected: true };
  }

  let decoded = "";
  try {
    decoded = atob(header.slice(6).trim());
  } catch {
    return { ok: false, protected: true };
  }

  const sep = decoded.indexOf(":");
  if (sep < 0) return { ok: false, protected: true };
  const user = decoded.slice(0, sep);
  const pass = decoded.slice(sep + 1);

  const ok = timingSafeEqual(user, expectedUser) && timingSafeEqual(pass, expectedPass);
  return { ok, protected: true };
}

function unauthorizedResponse() {
  return new Response("Autenticacion requerida", {
    status: 401,
    headers: {
      "WWW-Authenticate": 'Basic realm="Xteink Biblio OPDS", charset="UTF-8"',
      "Content-Type": "text/plain; charset=utf-8",
      "Cache-Control": "no-store",
    },
  });
}

async function loadCatalog(request, env) {
  if (cachedCatalog) return cachedCatalog;
  const url = new URL("/catalog.json", request.url);
  const res = await env.ASSETS.fetch(new Request(url.toString(), { method: "GET" }));
  if (!res.ok) {
    throw new Error(`No se pudo cargar catalog.json (${res.status})`);
  }
  cachedCatalog = await res.json();
  return cachedCatalog;
}

function atomResponse(xml, kind = "navigation") {
  return new Response(xml, {
    status: 200,
    headers: {
      "Content-Type": `application/atom+xml;profile=opds-catalog;kind=${kind};charset=utf-8`,
      "Cache-Control": "private, max-age=300",
    },
  });
}

function folderHref(origin, folderPath) {
  return folderPath ? `${origin}/opds/folder/${encodeFolderPath(folderPath)}` : `${origin}/opds`;
}

function buildFeedHeader({ id, title, updated, selfUrl, origin, kind, extraLinks = [] }) {
  const lines = [
    '<?xml version="1.0" encoding="UTF-8"?>',
    '<feed xmlns="http://www.w3.org/2005/Atom"',
    '      xmlns:dc="http://purl.org/dc/terms/"',
    '      xmlns:opds="http://opds-spec.org/2010/catalog">',
    `  <id>${xmlEscape(id)}</id>`,
    `  <title>${xmlEscape(title)}</title>`,
    `  <updated>${xmlEscape(updated)}</updated>`,
    `  <link rel="self" href="${xmlEscape(selfUrl)}" type="application/atom+xml;profile=opds-catalog;kind=${kind}"/>`,
    `  <link rel="start" href="${xmlEscape(origin + "/opds")}" type="application/atom+xml;profile=opds-catalog;kind=navigation"/>`,
    `  <link rel="search" href="${xmlEscape(origin + "/opds/opensearch.xml")}" type="application/opensearchdescription+xml" title="Buscar libros"/>`,
  ];
  for (const lnk of extraLinks) {
    lines.push(`  ${lnk}`);
  }
  return lines.join("\n");
}

function folderEntry(node, origin, updated) {
  const hasBooks = (node.book_indices || []).length > 0;
  const hasSubs = (node.subfolders || []).length > 0;
  const kind = hasBooks && !hasSubs ? "acquisition" : "navigation";
  const countTxt = `${node.total_books} ${node.total_books === 1 ? "libro" : "libros"}`;
  const subTxt = hasSubs ? ` · ${node.subfolders.length} carpetas` : "";

  return [
    "  <entry>",
    `    <id>${xmlEscape("urn:xteink:folder:" + node.path)}</id>`,
    `    <title>${xmlEscape(`${node.name} (${node.total_books})`)}</title>`,
    `    <updated>${xmlEscape(updated)}</updated>`,
    `    <content type="text">${xmlEscape(countTxt + subTxt)}</content>`,
    `    <link rel="subsection" href="${xmlEscape(folderHref(origin, node.path))}" type="application/atom+xml;profile=opds-catalog;kind=${kind}"/>`,
    "  </entry>",
  ].join("\n");
}

function bookEntry(book, origin) {
  const lines = [
    "  <entry>",
    `    <id>${xmlEscape(book.id)}</id>`,
    `    <title>${xmlEscape(book.title)}</title>`,
    `    <updated>${xmlEscape(book.updated)}</updated>`,
    `    <author><name>${xmlEscape(book.author)}</name></author>`,
    `    <dc:language>${xmlEscape(book.language || "es")}</dc:language>`,
  ];

  const sizeKb = book.size ? `${Math.max(1, Math.round(book.size / 1024))} KB` : "";
  const summaryParts = [];
  if (sizeKb) summaryParts.push(`[${sizeKb}]`);
  if (book.summary) summaryParts.push(book.summary);
  if (summaryParts.length) {
    lines.push(`    <summary type="text">${xmlEscape(summaryParts.join(" "))}</summary>`);
  }

  if (book.cover) {
    const coverUrl = origin + book.cover;
    lines.push(`    <link rel="http://opds-spec.org/image" href="${xmlEscape(coverUrl)}" type="image/jpeg"/>`);
    lines.push(`    <link rel="http://opds-spec.org/image/thumbnail" href="${xmlEscape(coverUrl)}" type="image/jpeg"/>`);
  }

  const dlUrl = origin + book.href;
  lines.push(
    `    <link rel="http://opds-spec.org/acquisition" href="${xmlEscape(dlUrl)}" type="application/epub+zip" length="${book.size || 0}"/>`
  );
  lines.push("  </entry>");
  return lines.join("\n");
}

function renderFolderFeed({ node, catalog, page, origin }) {
  const folders = catalog.folders || {};
  const books = catalog.books || [];
  const pageSize = catalog.page_size || 25;
  const updated = catalog.updated;

  const subPaths = node.subfolders || [];
  const bookIndices = node.book_indices || [];
  const hasBooks = bookIndices.length > 0;
  const kind = hasBooks && subPaths.length === 0 ? "acquisition" : "navigation";

  const baseUrl = folderHref(origin, node.path);
  const pageUrl = (p) => {
    const u = new URL(baseUrl);
    if (p > 1) u.searchParams.set("page", String(p));
    else u.searchParams.delete("page");
    return u.toString();
  };

  const totalPages = hasBooks ? Math.max(1, Math.ceil(bookIndices.length / pageSize)) : 1;
  const safePage = Math.min(Math.max(1, page), totalPages);

  const extraLinks = [];
  if (node.parent !== null && node.parent !== undefined) {
    extraLinks.push(
      `<link rel="up" href="${xmlEscape(folderHref(origin, node.parent))}" type="application/atom+xml;profile=opds-catalog;kind=navigation"/>`
    );
  }
  if (safePage > 1) {
    extraLinks.push(
      `<link rel="previous" href="${xmlEscape(pageUrl(safePage - 1))}" type="application/atom+xml;profile=opds-catalog;kind=${kind}"/>`
    );
  }
  if (safePage < totalPages) {
    extraLinks.push(
      `<link rel="next" href="${xmlEscape(pageUrl(safePage + 1))}" type="application/atom+xml;profile=opds-catalog;kind=${kind}"/>`
    );
  }

  const pageLabel = totalPages > 1 ? ` (${safePage}/${totalPages})` : "";
  const feedId = node.path ? `urn:xteink:folder:${node.path}:p${safePage}` : `urn:xteink:opds:root:p${safePage}`;
  const header = buildFeedHeader({
    id: feedId,
    title: `${node.name}${pageLabel}`,
    updated,
    selfUrl: pageUrl(safePage),
    origin,
    kind,
    extraLinks,
  });

  const entries = [];
  // Mostrar subcarpetas en la página 1
  if (safePage === 1) {
    for (const sp of subPaths) {
      if (folders[sp]) {
        entries.push(folderEntry(folders[sp], origin, updated));
      }
    }
  }
  // Mostrar libros paginados de esta carpeta
  if (hasBooks) {
    const start = (safePage - 1) * pageSize;
    const slice = bookIndices.slice(start, start + pageSize);
    for (const idx of slice) {
      if (books[idx]) {
        entries.push(bookEntry(books[idx], origin));
      }
    }
  }

  return atomResponse(`${header}\n${entries.join("\n")}\n</feed>`, kind);
}

function renderSearchFeed({ qRaw, catalog, page, origin }) {
  const books = catalog.books || [];
  const pageSize = catalog.page_size || 25;
  const updated = catalog.updated;

  const terms = normalizeSearch(qRaw).split(/\s+/).filter(Boolean);
  const filtered = terms.length
    ? books.filter((b) => {
        const hay = normalizeSearch(`${b.title} ${b.author} ${b.folder || ""} ${b.filename || ""}`);
        return terms.every((t) => hay.includes(t));
      })
    : [];

  const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
  const safePage = Math.min(Math.max(1, page), totalPages);
  const slice = filtered.slice((safePage - 1) * pageSize, safePage * pageSize);

  const pageUrl = (p) => {
    const u = new URL(`${origin}/opds/search`);
    if (qRaw) u.searchParams.set("q", qRaw);
    if (p > 1) u.searchParams.set("page", String(p));
    return u.toString();
  };

  const extraLinks = [];
  if (safePage > 1) {
    extraLinks.push(
      `<link rel="previous" href="${xmlEscape(pageUrl(safePage - 1))}" type="application/atom+xml;profile=opds-catalog;kind=acquisition"/>`
    );
  }
  if (safePage < totalPages) {
    extraLinks.push(
      `<link rel="next" href="${xmlEscape(pageUrl(safePage + 1))}" type="application/atom+xml;profile=opds-catalog;kind=acquisition"/>`
    );
  }

  const title = qRaw ? `Buscar: ${qRaw} (${filtered.length})` : "Búsqueda";
  const pageLabel = totalPages > 1 ? ` (${safePage}/${totalPages})` : "";
  const header = buildFeedHeader({
    id: `urn:xteink:opds:search:${qRaw}:p${safePage}`,
    title: `${title}${pageLabel}`,
    updated,
    selfUrl: pageUrl(safePage),
    origin,
    kind: "acquisition",
    extraLinks,
  });

  const body = slice.map((b) => bookEntry(b, origin)).join("\n");
  return atomResponse(`${header}\n${body}\n</feed>`, "acquisition");
}

function openSearchXml(origin, catalog) {
  const xml = [
    '<?xml version="1.0" encoding="UTF-8"?>',
    '<OpenSearchDescription xmlns="http://a9.com/-/spec/opensearch/1.1/">',
    `  <ShortName>${xmlEscape(catalog.title)}</ShortName>`,
    `  <Description>Buscar en ${xmlEscape(catalog.title)}</Description>`,
    `  <Url type="application/atom+xml;profile=opds-catalog;kind=acquisition" template="${xmlEscape(origin)}/opds/search?q={searchTerms}"/>`,
    "  <InputEncoding>UTF-8</InputEncoding>",
    "  <OutputEncoding>UTF-8</OutputEncoding>",
    "</OpenSearchDescription>",
  ].join("\n");

  return new Response(xml, {
    status: 200,
    headers: {
      "Content-Type": "application/opensearchdescription+xml; charset=utf-8",
      "Cache-Control": "private, max-age=3600",
    },
  });
}

function htmlLandingPage(origin, catalog, isProtected) {
  const opdsUrl = `${origin}/opds`;
  const authBadge = isProtected
    ? '<span class="badge ok">Privada (HTTP Basic Auth activa)</span>'
    : '<span class="badge warn">Sin contraseña (configura OPDS_USER y OPDS_PASS en Cloudflare)</span>';

  const rootNode = (catalog.folders || {})[""] || { subfolders: [] };
  const folderItems = (rootNode.subfolders || [])
    .map((sp) => {
      const f = catalog.folders[sp];
      return `<li><a href="${xmlEscape(folderHref(origin, sp))}">${xmlEscape(f.name)}</a> (${f.total_books} libros)</li>`;
    })
    .join("\n");

  const html = `<!doctype html>
<html lang="es">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width,initial-scale=1"/>
  <title>${xmlEscape(catalog.title)}</title>
  <style>
    body{font-family:system-ui,-apple-system,sans-serif;background:#0f172a;color:#e2e8f0;margin:0;padding:24px;line-height:1.5}
    .wrap{max-width:720px;margin:0 auto}
    .card{background:#1e293b;border:1px solid #334155;border-radius:12px;padding:20px;margin-bottom:16px}
    h1{margin:0 0 6px;font-size:1.5rem}
    .muted{color:#94a3b8;margin:0 0 14px}
    code{background:#0f172a;border:1px solid #334155;padding:8px 12px;border-radius:8px;display:block;font-size:1rem;color:#38bdf8;word-break:break-all}
    .badge{display:inline-block;padding:4px 10px;border-radius:999px;font-size:.82rem;font-weight:600;margin-bottom:12px}
    .ok{background:#064e3b;color:#6ee7b7}
    .warn{background:#78350f;color:#fde68a}
    a{color:#38bdf8;text-decoration:none}
    a:hover{text-decoration:underline}
    ul{padding-left:20px;margin:8px 0 0}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="card">
      ${authBadge}
      <h1>${xmlEscape(catalog.title)}</h1>
      <p class="muted">${xmlEscape(catalog.subtitle)} · <strong>${catalog.book_count} libros</strong></p>
      <p>URL OPDS para tu <strong>Xteink / CrossPoint</strong>:</p>
      <code>${xmlEscape(opdsUrl)}</code>
      <p style="margin-top:16px;margin-bottom:6px"><strong>Carpetas:</strong></p>
      <ul>
        ${folderItems}
      </ul>
    </div>
  </div>
</body>
</html>`;

  return new Response(html, {
    status: 200,
    headers: { "Content-Type": "text/html; charset=utf-8" },
  });
}

export async function onRequest(context) {
  const { request, env } = context;
  const auth = checkBasicAuth(request, env);
  if (!auth.ok) {
    return unauthorizedResponse();
  }

  const url = new URL(request.url);
  const origin = url.origin;
  const rawPath = url.pathname.replace(/\/+$/, "") || "/";

  // Servir archivos estáticos protegidos (EPUBs y portadas)
  if (rawPath.startsWith("/books/") || rawPath.startsWith("/covers/")) {
    const assetRes = await env.ASSETS.fetch(request);
    if (!assetRes.ok) return assetRes;
    const headers = new Headers(assetRes.headers);
    if (rawPath.startsWith("/books/")) {
      const fname = decodeURIComponent(rawPath.split("/").pop() || "book.epub");
      headers.set("Content-Type", "application/epub+zip");
      headers.set("Content-Disposition", `attachment; filename="${fname.replace(/"/g, "")}"`);
    }
    return new Response(assetRes.body, { status: assetRes.status, headers });
  }

  if (rawPath === "/catalog.json") {
    return env.ASSETS.fetch(request);
  }

  const catalog = await loadCatalog(request, env);
  const folders = catalog.folders || {};
  const page = Math.max(1, parseInt(url.searchParams.get("page") || "1", 10) || 1);

  if (rawPath === "/") {
    const accept = (request.headers.get("Accept") || "").toLowerCase();
    if (accept.includes("text/html") && !accept.includes("application/atom+xml")) {
      return htmlLandingPage(origin, catalog, auth.protected);
    }
  }

  if (rawPath === "/opds/opensearch.xml") {
    return openSearchXml(origin, catalog);
  }

  if (rawPath === "/opds/search") {
    const qRaw = (url.searchParams.get("q") || "").trim();
    return renderSearchFeed({ qRaw, catalog, page, origin });
  }

  // Raíz OPDS -> carpetas de primer nivel exactas
  if (rawPath === "/" || rawPath === "/opds") {
    const rootNode = folders[""];
    if (!rootNode) return new Response("Catalog empty", { status: 404 });
    return renderFolderFeed({ node: rootNode, catalog, page, origin });
  }

  // Subcarpetas exactas: /opds/folder/<ruta>
  if (rawPath.startsWith("/opds/folder/")) {
    const folderPath = decodeFolderPath(rawPath.slice("/opds/folder/".length));
    const node = folders[folderPath];
    if (!node) {
      return new Response("Carpeta no encontrada", { status: 404 });
    }
    return renderFolderFeed({ node, catalog, page, origin });
  }

  return new Response("Not Found", { status: 404 });
}
