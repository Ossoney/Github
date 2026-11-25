/**
 * Cloudflare Pages Function — Servidor OPDS 1.2 + OpenSearch + HTTP Basic Auth
 * Optimizado para lectores e-ink con poca RAM (Xteink X3 / X4 / X4 Pro + CrossPoint).
 *
 * Variables de entorno (Cloudflare Pages -> Settings -> Environment Variables):
 *   OPDS_USER  : Usuario HTTP Basic Auth (recomendado para mantener la biblioteca privada)
 *   OPDS_PASS  : Contraseña HTTP Basic Auth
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

function navEntry({ id, title, subtitle, href, updated, kind = "navigation" }) {
  return [
    "  <entry>",
    `    <id>${xmlEscape(id)}</id>`,
    `    <title>${xmlEscape(title)}</title>`,
    `    <updated>${xmlEscape(updated)}</updated>`,
    `    <content type="text">${xmlEscape(subtitle)}</content>`,
    `    <link rel="subsection" href="${xmlEscape(href)}" type="application/atom+xml;profile=opds-catalog;kind=${kind}"/>`,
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

  const metaBits = [];
  if (book.series) {
    metaBits.push(book.series_index ? `${book.series} #${book.series_index}` : book.series);
  }
  if (book.size) {
    metaBits.push(`${Math.max(1, Math.round(book.size / 1024))} KB`);
  }
  const summaryParts = [];
  if (metaBits.length) summaryParts.push(`[${metaBits.join(" · ")}]`);
  if (book.summary) summaryParts.push(book.summary);
  if (summaryParts.length) {
    lines.push(`    <summary type="text">${xmlEscape(summaryParts.join(" "))}</summary>`);
  }

  for (const tag of book.tags || []) {
    lines.push(`    <category term="${xmlEscape(tag)}" label="${xmlEscape(tag)}"/>`);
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

function paginatedAcquisitionFeed({ id, title, books, page, pageSize, baseUrl, origin, updated }) {
  const total = books.length;
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const safePage = Math.min(Math.max(1, page), totalPages);
  const start = (safePage - 1) * pageSize;
  const slice = books.slice(start, start + pageSize);

  const pageUrl = (p) => {
    const u = new URL(baseUrl);
    if (p > 1) u.searchParams.set("page", String(p));
    else u.searchParams.delete("page");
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

  const pageLabel = totalPages > 1 ? ` (${safePage}/${totalPages})` : "";
  const header = buildFeedHeader({
    id: `${id}:p${safePage}`,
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
      <p>URL OPDS para configurar en tu <strong>Xteink / CrossPoint</strong>:</p>
      <code>${xmlEscape(opdsUrl)}</code>
      <ul>
        <li><a href="/opds">Feed raíz OPDS (XML)</a></li>
        <li><a href="/opds/all">Todos los libros (A-Z)</a></li>
        <li><a href="/opds/authors">Por autor</a></li>
        <li><a href="/opds/collections">Por colección</a></li>
        <li><a href="/opds/tags">Por género / etiqueta</a></li>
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

function getAuthorsMap(books) {
  const map = new Map();
  for (const b of books) {
    const key = b.author_slug;
    if (!map.has(key)) {
      map.set(key, {
        slug: key,
        name: b.author,
        sort: b.author_sort || b.author.toLowerCase(),
        displaySort: b.author_display_sort || b.author,
        books: [],
      });
    }
    map.get(key).books.push(b);
  }
  return Array.from(map.values()).sort((a, b) => a.sort.localeCompare(b.sort));
}

function getGroupsMap(books, field) {
  const map = new Map();
  for (const b of books) {
    for (const val of b[field] || []) {
      if (!val) continue;
      if (!map.has(val)) map.set(val, []);
      map.get(val).push(b);
    }
  }
  return Array.from(map.entries()).sort((a, b) => b[1].length - a[1].length || a[0].localeCompare(b[0]));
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

  // Servir archivos estáticos protegidos (EPUBs y portadas) directamente desde Pages Assets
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

  // Bloquear descarga directa innecesaria de archivos internos si alguien los pide
  if (rawPath === "/catalog.json") {
    return env.ASSETS.fetch(request);
  }

  const catalog = await loadCatalog(request, env);
  const books = catalog.books || [];
  const pageSize = catalog.page_size || 25;
  const page = Math.max(1, parseInt(url.searchParams.get("page") || "1", 10) || 1);

  // Raíz: HTML para navegadores humanos, OPDS XML para lectores e-ink
  if (rawPath === "/") {
    const accept = (request.headers.get("Accept") || "").toLowerCase();
    if (accept.includes("text/html") && !accept.includes("application/atom+xml")) {
      return htmlLandingPage(origin, catalog, auth.protected);
    }
    // Si un lector OPDS apunta directo a "/", servir el feed raíz OPDS
  }

  if (rawPath === "/opds/opensearch.xml") {
    return openSearchXml(origin, catalog);
  }

  // 1. Feed raíz de navegación
  if (rawPath === "/" || rawPath === "/opds") {
    const authorsCount = getAuthorsMap(books).length;
    const colsCount = getGroupsMap(books, "collections").length;
    const tagsCount = getGroupsMap(books, "tags").length;

    const header = buildFeedHeader({
      id: "urn:xteink:opds:root",
      title: catalog.title,
      updated: catalog.updated,
      selfUrl: `${origin}/opds`,
      origin,
      kind: "navigation",
    });

    const entries = [
      navEntry({
        id: "urn:xteink:opds:all",
        title: `Todos los libros (${books.length})`,
        subtitle: "Catálogo completo ordenado alfabéticamente por título",
        href: `${origin}/opds/all`,
        updated: catalog.updated,
        kind: "acquisition",
      }),
      navEntry({
        id: "urn:xteink:opds:authors",
        title: `Por Autor (${authorsCount})`,
        subtitle: "Explorar libros agrupados por inicial del apellido",
        href: `${origin}/opds/authors`,
        updated: catalog.updated,
        kind: "navigation",
      }),
      navEntry({
        id: "urn:xteink:opds:collections",
        title: `Colecciones y Sagas (${colsCount})`,
        subtitle: "Super Ficción, Ultramar, Premios, Sagas y Relatos cortos",
        href: `${origin}/opds/collections`,
        updated: catalog.updated,
        kind: "navigation",
      }),
      navEntry({
        id: "urn:xteink:opds:tags",
        title: `Géneros y Etiquetas (${tagsCount})`,
        subtitle: "Ciencia Ficción, Novela, Relatos, Fantasía, Humor…",
        href: `${origin}/opds/tags`,
        updated: catalog.updated,
        kind: "navigation",
      }),
      navEntry({
        id: "urn:xteink:opds:recent",
        title: "Añadidos recientemente",
        subtitle: "Últimos libros incorporados a la biblioteca",
        href: `${origin}/opds/recent`,
        updated: catalog.updated,
        kind: "acquisition",
      }),
    ].join("\n");

    return atomResponse(`${header}\n${entries}\n</feed>`, "navigation");
  }

  // 2. Todos los libros (A-Z)
  if (rawPath === "/opds/all") {
    return paginatedAcquisitionFeed({
      id: "urn:xteink:opds:all",
      title: "Todos los libros",
      books,
      page,
      pageSize,
      baseUrl: `${origin}/opds/all`,
      origin,
      updated: catalog.updated,
    });
  }

  // 3. Añadidos recientemente
  if (rawPath === "/opds/recent") {
    const recent = [...books].sort((a, b) => (b.updated || "").localeCompare(a.updated || ""));
    return paginatedAcquisitionFeed({
      id: "urn:xteink:opds:recent",
      title: "Añadidos recientemente",
      books: recent,
      page,
      pageSize,
      baseUrl: `${origin}/opds/recent`,
      origin,
      updated: catalog.updated,
    });
  }

  // 4. Autores agrupados por inicial (A-Z) -> evita feeds enormes en el ESP32
  if (rawPath === "/opds/authors") {
    const authors = getAuthorsMap(books);
    const letterMap = new Map();
    for (const a of authors) {
      const ch = (a.sort[0] || "#").toUpperCase();
      const letter = /[A-Z]/.test(ch) ? ch : "#";
      if (!letterMap.has(letter)) letterMap.set(letter, []);
      letterMap.get(letter).push(a);
    }
    const letters = Array.from(letterMap.keys()).sort();

    const header = buildFeedHeader({
      id: "urn:xteink:opds:authors",
      title: "Autores (A-Z)",
      updated: catalog.updated,
      selfUrl: `${origin}/opds/authors`,
      origin,
      kind: "navigation",
    });

    const entries = letters
      .map((L) => {
        const list = letterMap.get(L);
        const totalBooks = list.reduce((acc, a) => acc + a.books.length, 0);
        return navEntry({
          id: `urn:xteink:opds:authors:letter:${L}`,
          title: `${L} (${list.length} autores · ${totalBooks} libros)`,
          subtitle: list.slice(0, 4).map((a) => a.name).join(", "),
          href: `${origin}/opds/authors/letter/${encodeURIComponent(L)}`,
          updated: catalog.updated,
          kind: "navigation",
        });
      })
      .join("\n");

    return atomResponse(`${header}\n${entries}\n</feed>`, "navigation");
  }

  // 4b. Autores por inicial concreta
  if (rawPath.startsWith("/opds/authors/letter/")) {
    const letter = decodeURIComponent(rawPath.slice("/opds/authors/letter/".length)).toUpperCase();
    const authors = getAuthorsMap(books).filter((a) => {
      const ch = (a.sort[0] || "#").toUpperCase();
      return (/[A-Z]/.test(ch) ? ch : "#") === letter;
    });

    const header = buildFeedHeader({
      id: `urn:xteink:opds:authors:letter:${letter}`,
      title: `Autores — ${letter}`,
      updated: catalog.updated,
      selfUrl: `${origin}/opds/authors/letter/${encodeURIComponent(letter)}`,
      origin,
      kind: "navigation",
    });

    const entries = authors
      .map((a) =>
        navEntry({
          id: `urn:xteink:opds:author:${a.slug}`,
          title: `${a.displaySort} (${a.books.length})`,
          subtitle: `${a.books.length} ${a.books.length === 1 ? "libro" : "libros"} de ${a.name}`,
          href: `${origin}/opds/author/${encodeURIComponent(a.slug)}`,
          updated: catalog.updated,
          kind: "acquisition",
        })
      )
      .join("\n");

    return atomResponse(`${header}\n${entries}\n</feed>`, "navigation");
  }

  // 4c. Libros de un autor
  if (rawPath.startsWith("/opds/author/")) {
    const slug = decodeURIComponent(rawPath.slice("/opds/author/".length));
    const filtered = books.filter((b) => b.author_slug === slug);
    const authorName = filtered[0]?.author || slug;
    return paginatedAcquisitionFeed({
      id: `urn:xteink:opds:author:${slug}`,
      title: authorName,
      books: filtered,
      page,
      pageSize,
      baseUrl: `${origin}/opds/author/${encodeURIComponent(slug)}`,
      origin,
      updated: catalog.updated,
    });
  }

  // 5. Colecciones
  if (rawPath === "/opds/collections") {
    const groups = getGroupsMap(books, "collections");
    const header = buildFeedHeader({
      id: "urn:xteink:opds:collections",
      title: "Colecciones y Sagas",
      updated: catalog.updated,
      selfUrl: `${origin}/opds/collections`,
      origin,
      kind: "navigation",
    });

    const entries = groups
      .map(([name, list]) =>
        navEntry({
          id: `urn:xteink:opds:collection:${name}`,
          title: `${name} (${list.length})`,
          subtitle: `${list.length} libros en ${name}`,
          href: `${origin}/opds/collection/${encodeURIComponent(name)}`,
          updated: catalog.updated,
          kind: "acquisition",
        })
      )
      .join("\n");

    return atomResponse(`${header}\n${entries}\n</feed>`, "navigation");
  }

  if (rawPath.startsWith("/opds/collection/")) {
    const name = decodeURIComponent(rawPath.slice("/opds/collection/".length));
    const filtered = books.filter((b) => (b.collections || []).includes(name));
    return paginatedAcquisitionFeed({
      id: `urn:xteink:opds:collection:${name}`,
      title: name,
      books: filtered,
      page,
      pageSize,
      baseUrl: `${origin}/opds/collection/${encodeURIComponent(name)}`,
      origin,
      updated: catalog.updated,
    });
  }

  // 6. Etiquetas / Géneros
  if (rawPath === "/opds/tags") {
    const groups = getGroupsMap(books, "tags");
    const header = buildFeedHeader({
      id: "urn:xteink:opds:tags",
      title: "Géneros y Etiquetas",
      updated: catalog.updated,
      selfUrl: `${origin}/opds/tags`,
      origin,
      kind: "navigation",
    });

    const entries = groups
      .map(([name, list]) =>
        navEntry({
          id: `urn:xteink:opds:tag:${name}`,
          title: `${name} (${list.length})`,
          subtitle: `${list.length} libros con etiqueta ${name}`,
          href: `${origin}/opds/tag/${encodeURIComponent(name)}`,
          updated: catalog.updated,
          kind: "acquisition",
        })
      )
      .join("\n");

    return atomResponse(`${header}\n${entries}\n</feed>`, "navigation");
  }

  if (rawPath.startsWith("/opds/tag/")) {
    const name = decodeURIComponent(rawPath.slice("/opds/tag/".length));
    const filtered = books.filter((b) => (b.tags || []).includes(name));
    return paginatedAcquisitionFeed({
      id: `urn:xteink:opds:tag:${name}`,
      title: name,
      books: filtered,
      page,
      pageSize,
      baseUrl: `${origin}/opds/tag/${encodeURIComponent(name)}`,
      origin,
      updated: catalog.updated,
    });
  }

  // 7. Búsqueda OpenSearch (/opds/search?q=...)
  if (rawPath === "/opds/search") {
    const qRaw = (url.searchParams.get("q") || "").trim();
    const terms = normalizeSearch(qRaw).split(/\s+/).filter(Boolean);
    const filtered = terms.length
      ? books.filter((b) => {
          const hay = normalizeSearch(
            `${b.title} ${b.author} ${b.series || ""} ${(b.collections || []).join(" ")} ${(b.tags || []).join(" ")}`
          );
          return terms.every((t) => hay.includes(t));
        })
      : [];

    const searchBase = new URL(`${origin}/opds/search`);
    if (qRaw) searchBase.searchParams.set("q", qRaw);

    return paginatedAcquisitionFeed({
      id: `urn:xteink:opds:search:${qRaw}`,
      title: qRaw ? `Buscar: ${qRaw} (${filtered.length})` : "Búsqueda",
      books: filtered,
      page,
      pageSize,
      baseUrl: searchBase.toString(),
      origin,
      updated: catalog.updated,
    });
  }

  return new Response("Not Found", { status: 404 });
}
