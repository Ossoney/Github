"""
Contenedor en memoria EpubPackage y Normalizador Nivel 1 (Cirugía Estructural Segura).
Cubre: ZIP-003/004/007/008/009/010, OPF-001/002/003/008/009/010,
       TOC-001/002/003/005, TXT-002, TXT-009.
Garantía estricta:
  - Jamás toca libros con DRM real (ZIP-006).
  - Jamás altera unique-identifier si existen fuentes ofuscadas (IDPF/Adobe).
"""

import html as html_mod
import posixpath
import re
import urllib.parse
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import lxml.etree as LET

from audit_modules.epub_checks import (
    FONT_OBFUSCATION_ALGS,
    HTML4_NAMED_ENTITIES_RE,
    OS_JUNK_PATTERNS,
    _local_tag,
    _norm_zip_href,
)

OPF_NS = "http://www.idpf.org/2007/opf"
DC_NS = "http://purl.org/dc/elements/1.1/"
NCX_NS = "http://www.daisy.org/z3986/2005/ncx/"
XHTML_NS = "http://www.w3.org/1999/xhtml"

ID_VALID_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-:]*$")
AUXILIARY_PRUNABLE_EXTS = {
    ".ttf", ".otf", ".woff", ".woff2", ".css",
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".svg",
}


def _xml_parse_recover(data: bytes) -> Optional[LET._Element]:
    cleaned = data.lstrip(b"\xef\xbb\xbf")
    try:
        parser = LET.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
        return LET.fromstring(cleaned, parser=parser)
    except Exception:
        try:
            parser = LET.XMLParser(recover=True, resolve_entities=False, no_network=True)
            return LET.fromstring(cleaned, parser=parser)
        except Exception:
            return None


def _replace_html4_entity(match: re.Match) -> str:
    name = match.group(1)
    if name in ("amp", "lt", "gt", "quot", "apos"):
        return match.group(0)
    if name == "nbsp":
        return "&#160;"
    ch = html_mod.unescape(f"&{name};")
    if ch != f"&{name};":
        return ch
    return match.group(0)


class EpubPackage:
    """Representación editable en memoria de un EPUB (nunca modifica el archivo fuente)."""

    def __init__(self, source_path: Path):
        self.source_path = Path(source_path)
        self.files: Dict[str, bytes] = {}
        self.opf_path: str = ""
        self.opf_dir: str = ""
        self.opf_root: Optional[LET._Element] = None
        self.is_epub3: bool = False
        self.has_real_drm: bool = False
        self.has_obfuscated_fonts: bool = False
        self.needs_repack: bool = False
        self.modified: bool = False
        self.changes: List[str] = []
        self.load_error: Optional[str] = None
        self._load()

    def record_change(self, msg: str) -> None:
        self.modified = True
        self.changes.append(msg)

    def _load(self) -> None:
        try:
            with zipfile.ZipFile(self.source_path, "r") as zf:
                infolist = zf.infolist()
                if not infolist:
                    self.load_error = "ZIP vacío"
                    return

                # Comprobar mimetype y compresión
                if infolist[0].filename != "mimetype" or infolist[0].compress_type != zipfile.ZIP_STORED:
                    self.needs_repack = True

                seen: Set[str] = set()
                for info in infolist:
                    raw_name = info.filename
                    if raw_name.endswith("/"):
                        continue
                    norm_name = raw_name.replace("\\", "/").lstrip("/")
                    while norm_name.startswith("../"):
                        norm_name = norm_name[3:]
                    if norm_name != raw_name:
                        self.needs_repack = True
                    if norm_name in seen:
                        self.needs_repack = True
                    seen.add(norm_name)
                    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                        self.needs_repack = True
                    self.files[norm_name] = zf.read(info)

        except Exception as e:
            self.load_error = f"Error abriendo ZIP: {e}"
            return

        if self.files.get("mimetype") != b"application/epub+zip":
            self.needs_repack = True

        # Comprobar DRM vs ofuscación de fuentes
        if "META-INF/encryption.xml" in self.files:
            enc_root = _xml_parse_recover(self.files["META-INF/encryption.xml"])
            if enc_root is not None:
                for el in enc_root.iter():
                    if _local_tag(el) == "encryptionmethod":
                        alg = el.attrib.get("Algorithm", "")
                        if alg in FONT_OBFUSCATION_ALGS:
                            self.has_obfuscated_fonts = True
                        elif alg:
                            self.has_real_drm = True

        # Localizar OPF desde container.xml
        if "META-INF/container.xml" in self.files:
            c_root = _xml_parse_recover(self.files["META-INF/container.xml"])
            if c_root is not None:
                for el in c_root.iter():
                    if _local_tag(el) == "rootfile":
                        fp = el.attrib.get("full-path", "").replace("\\", "/")
                        if fp in self.files:
                            self.opf_path = fp
                            break
                        # Coincidencia insensible a mayúsculas
                        for k in self.files:
                            if k.lower() == fp.lower():
                                self.opf_path = k
                                break
                        if self.opf_path:
                            break

        if not self.opf_path:
            for k in self.files:
                if k.lower().endswith(".opf"):
                    self.opf_path = k
                    break

        if not self.opf_path or self.opf_path not in self.files:
            self.load_error = "No se encontró archivo .opf"
            return

        self.opf_dir = posixpath.dirname(self.opf_path)
        self.opf_root = _xml_parse_recover(self.files[self.opf_path])
        if self.opf_root is None:
            self.load_error = "No se pudo parsear el archivo .opf"
            return

        ver = (self.opf_root.attrib.get("version") or "").strip()
        self.is_epub3 = ver.startswith("3")

    def opf_ns_prefix(self) -> str:
        if self.opf_root is None:
            return f"{{{OPF_NS}}}"
        ns = self.opf_root.nsmap.get(None, OPF_NS)
        return f"{{{ns}}}" if ns else ""

    def find_opf_section(self, local_name: str) -> Optional[LET._Element]:
        if self.opf_root is None:
            return None
        for ch in self.opf_root:
            if _local_tag(ch) == local_name:
                return ch
        return None

    def get_manifest_items(self) -> List[LET._Element]:
        man = self.find_opf_section("manifest")
        if man is None:
            return []
        return [el for el in man if _local_tag(el) == "item"]

    def get_spine_itemrefs(self) -> List[LET._Element]:
        sp = self.find_opf_section("spine")
        if sp is None:
            return []
        return [el for el in sp if _local_tag(el) == "itemref"]

    def resolve_href(self, base_dir: str, href: str) -> str:
        return _norm_zip_href(base_dir, href)

    def rel_href_from_opf(self, zpath: str) -> str:
        if self.opf_dir:
            return posixpath.relpath(zpath, self.opf_dir)
        return zpath

    def sync_opf_bytes(self) -> None:
        if self.opf_root is not None and self.opf_path:
            self.files[self.opf_path] = LET.tostring(
                self.opf_root,
                xml_declaration=True,
                encoding="UTF-8",
                pretty_print=True,
            )

    def write_to(self, dest_path: Path) -> None:
        """Escribe el EPUB normalizado garantizando mimetype primero y sin comprimir."""
        self.sync_opf_bytes()
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(dest_path, "w", zipfile.ZIP_DEFLATED) as zout:
            zout.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
            for name in sorted(self.files.keys()):
                if name == "mimetype":
                    continue
                zout.writestr(name, self.files[name], compress_type=zipfile.ZIP_DEFLATED)


# =========================================================
# NORMALIZADOR NIVEL 1 (CIRUGÍA ESTRUCTURAL SEGURA)
# =========================================================

def _extract_heading_from_xhtml(data: bytes, fallback: str) -> str:
    root = _xml_parse_recover(data)
    if root is None:
        return fallback
    for wanted in ("h1", "h2", "title"):
        for el in root.iter():
            if _local_tag(el) == wanted:
                txt = " ".join("".join(el.itertext()).split()).strip()
                if txt and txt.lower() not in ("unknown", "untitled", "sin título", "cover", "portada"):
                    return txt[:120]
    return fallback


def _collect_ids_in_xhtml(data: bytes) -> Set[str]:
    root = _xml_parse_recover(data)
    if root is None:
        return set()
    ids: Set[str] = set()
    for el in root.iter():
        for k in ("id", "name"):
            v = el.attrib.get(k)
            if v:
                ids.add(v)
    return ids


def _ensure_container_xml(pkg: EpubPackage) -> None:
    expected = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        "  <rootfiles>\n"
        f'    <rootfile full-path="{pkg.opf_path}" media-type="application/oebps-package+xml"/>\n'
        "  </rootfiles>\n"
        "</container>\n"
    ).encode("utf-8")
    cur = pkg.files.get("META-INF/container.xml")
    if cur is None or _xml_parse_recover(cur) is None or pkg.opf_path.encode("utf-8") not in cur:
        pkg.files["META-INF/container.xml"] = expected
        pkg.record_change("ZIP-005: Regenerado META-INF/container.xml")


def apply_level1_container_opf(pkg: EpubPackage) -> None:
    """Aplica todas las reparaciones estructurales seguras de Nivel 1."""
    if pkg.opf_root is None:
        return

    # 1. Eliminar basura de SO/editor del ZIP (ZIP-009)
    junk_keys = [
        k for k in list(pkg.files.keys())
        if any(p in k.lower() for p in OS_JUNK_PATTERNS) or k.lower().endswith(".bak")
    ]
    if junk_keys:
        for jk in junk_keys:
            del pkg.files[jk]
        pkg.record_change(f"ZIP-009: Eliminados {len(junk_keys)} archivo(s) basura SO/editor")

    # 2. Marcar reempaquetado si mimetype o rutas estaban mal (ZIP-003/004/007/008/010)
    if pkg.needs_repack:
        pkg.files["mimetype"] = b"application/epub+zip"
        pkg.record_change("ZIP-003/004: Normalizado mimetype (primera entrada, STORED) y rutas ZIP")

    # 3. Asegurar container.xml válido
    _ensure_container_xml(pkg)

    # 4. Asegurar que existan secciones <metadata>, <manifest>, <spine>
    ns = pkg.opf_ns_prefix()
    meta_el = pkg.find_opf_section("metadata")
    if meta_el is None:
        meta_el = LET.Element(f"{ns}metadata", nsmap={"dc": DC_NS, "opf": OPF_NS})
        pkg.opf_root.insert(0, meta_el)
        pkg.record_change("OPF-001: Creada sección <metadata> ausente")

    manifest_el = pkg.find_opf_section("manifest")
    spine_el = pkg.find_opf_section("spine")

    # 5. Coherencia EPUB 2 vs EPUB 3 (OPF-002)
    if pkg.is_epub3:
        has_mod = any(
            _local_tag(el) == "meta" and el.attrib.get("property", "").strip().lower() == "dcterms:modified"
            for el in meta_el
        )
        if not has_mod:
            import datetime
            m_el = LET.SubElement(meta_el, f"{ns}meta")
            m_el.set("property", "dcterms:modified")
            m_el.text = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            pkg.record_change("OPF-002: Añadido dcterms:modified en EPUB 3")
    else:
        if not pkg.opf_root.attrib.get("version"):
            pkg.opf_root.set("version", "2.0")
            pkg.record_change("OPF-002: Establecida version='2.0' en <package>")
        # Quitar properties exclusivas de EPUB 3 en OPF 2.0
        if manifest_el is not None:
            stripped_props = 0
            for item in pkg.get_manifest_items():
                if "properties" in item.attrib:
                    del item.attrib["properties"]
                    stripped_props += 1
            if stripped_props:
                pkg.record_change(f"OPF-002: Eliminado atributo properties de EPUB 3 en OPF 2.0 ({stripped_props} ítems)")

    # 6. Reparar IDs inválidos o duplicados en manifest (OPF-009)
    id_remap: Dict[str, str] = {}
    used_ids: Set[str] = set()
    if manifest_el is not None:
        for idx, item in enumerate(pkg.get_manifest_items(), 1):
            old_id = (item.attrib.get("id") or "").strip()
            new_id = old_id
            if not new_id or not ID_VALID_RE.match(new_id):
                safe = re.sub(r"[^A-Za-z0-9_.\-]", "_", new_id or f"item_{idx}")
                if not safe or not (safe[0].isalpha() or safe[0] == "_"):
                    safe = f"id_{safe}"
                new_id = safe
            while new_id in used_ids:
                new_id = f"{new_id}_{idx}"
            used_ids.add(new_id)
            if new_id != old_id:
                if old_id:
                    id_remap[old_id] = new_id
                item.set("id", new_id)

        if id_remap:
            # Propagar remapeo a spine, spine/@toc y <meta name="cover">
            if spine_el is not None:
                toc_ref = spine_el.attrib.get("toc", "")
                if toc_ref in id_remap:
                    spine_el.set("toc", id_remap[toc_ref])
                for ref in pkg.get_spine_itemrefs():
                    idref = ref.attrib.get("idref", "")
                    if idref in id_remap:
                        ref.set("idref", id_remap[idref])
            for m in meta_el:
                if _local_tag(m) == "meta" and m.attrib.get("name", "").lower() == "cover":
                    cval = m.attrib.get("content", "")
                    if cval in id_remap:
                        m.set("content", id_remap[cval])
            pkg.record_change(f"OPF-009: Saneados {len(id_remap)} ID(s) XML inválidos/duplicados en manifest")

    # 7. Podar ítems faltantes NO-spine del manifest (ej. fuentes borradas por Xteink) (OPF-003)
    spine_idrefs = {ref.attrib.get("idref", "") for ref in pkg.get_spine_itemrefs()}
    pruned_items: List[str] = []
    if manifest_el is not None:
        lower_files = {k.lower(): k for k in pkg.files}
        for item in list(pkg.get_manifest_items()):
            href = (item.attrib.get("href") or "").strip()
            if not href:
                continue
            zpath = pkg.resolve_href(pkg.opf_dir, href)
            if zpath in pkg.files:
                continue
            # Si solo difiere en mayúsculas/minúsculas, corregir href!
            if zpath.lower() in lower_files:
                exact_zpath = lower_files[zpath.lower()]
                item.set("href", pkg.rel_href_from_opf(exact_zpath))
                pkg.record_change(f"OPF-003: Corregido case-sensitive en href '{href}'")
                continue
            # Si es recurso auxiliar (fuente, CSS, imagen) y NO está en spine, podarlo
            ext = posixpath.splitext(zpath)[1].lower()
            iid = item.attrib.get("id", "")
            if iid not in spine_idrefs and ext in AUXILIARY_PRUNABLE_EXTS:
                manifest_el.remove(item)
                pruned_items.append(href)
        if pruned_items:
            pkg.record_change(f"OPF-003: Eliminadas {len(pruned_items)} referencia(s) rotas del manifest (ej. {pruned_items[0]})")

    # 7b. Reparar <spine> con idref duplicados, rotos o no-XHTML (OPF-005)
    if spine_el is not None and manifest_el is not None:
        manifest_map = {it.attrib.get("id", ""): it for it in pkg.get_manifest_items()}
        seen_idrefs: Set[str] = set()
        valid_refs = []
        bad_refs = []
        for ref in list(pkg.get_spine_itemrefs()):
            idref = (ref.attrib.get("idref") or "").strip()
            it = manifest_map.get(idref)
            if not idref or it is None:
                bad_refs.append((ref, "roto"))
                continue
            if idref in seen_idrefs:
                bad_refs.append((ref, "duplicado"))
                continue
            mt = (it.attrib.get("media-type") or "").lower()
            href = (it.attrib.get("href") or "").strip()
            zpath = pkg.resolve_href(pkg.opf_dir, href)
            if zpath not in pkg.files:
                bad_refs.append((ref, "faltante"))
                continue
            if mt and not any(k in mt for k in ("xhtml", "html", "svg", "xml")):
                bad_refs.append((ref, "no-xhtml"))
                continue
            seen_idrefs.add(idref)
            valid_refs.append(ref)
        if bad_refs and valid_refs:
            for ref, _ in bad_refs:
                spine_el.remove(ref)
            pkg.record_change(f"OPF-005: Limpiados {len(bad_refs)} itemref(s) duplicados/rotos/no-XHTML en <spine>")

    # 8. Limpiar referencias rotas en <guide> (OPF-010)
    guide_el = pkg.find_opf_section("guide")
    if guide_el is not None:
        removed_g = 0
        for ref in list(guide_el):
            if _local_tag(ref) == "reference":
                rh = ref.attrib.get("href", "").strip()
                if rh and pkg.resolve_href(pkg.opf_dir, rh) not in pkg.files:
                    guide_el.remove(ref)
                    removed_g += 1
        if removed_g:
            pkg.record_change(f"OPF-010: Eliminadas {removed_g} referencia(s) rotas en <guide>")

    # 9. Garantizar unique-identifier válido (OPF-008) — NUNCA si hay fuentes ofuscadas
    uid_attr = (pkg.opf_root.attrib.get("unique-identifier") or "").strip()
    ident_map: Dict[str, str] = {}
    first_ident_el = None
    for el in meta_el:
        if _local_tag(el) == "identifier":
            if first_ident_el is None:
                first_ident_el = el
            el_id = el.attrib.get("id", "").strip()
            if el_id and (el.text or "").strip():
                ident_map[el_id] = (el.text or "").strip()

    uid_val = ident_map.get(uid_attr, "")
    if not uid_val and not pkg.has_obfuscated_fonts:
        if first_ident_el is not None and (first_ident_el.text or "").strip():
            new_uid_id = first_ident_el.attrib.get("id", "").strip() or "BookId"
            first_ident_el.set("id", new_uid_id)
            pkg.opf_root.set("unique-identifier", new_uid_id)
            uid_val = (first_ident_el.text or "").strip()
        else:
            new_uid_id = "BookId"
            uid_val = f"urn:uuid:{uuid.uuid4()}"
            id_el = LET.SubElement(meta_el, f"{{{DC_NS}}}identifier")
            id_el.set("id", new_uid_id)
            id_el.text = uid_val
            pkg.opf_root.set("unique-identifier", new_uid_id)
        pkg.record_change("OPF-008: Generado/enlazado unique-identifier válido en OPF")

    # 10. Reparar o generar TOC (toc.ncx) (TOC-001, TOC-002, TOC-003, TOC-005)
    _repair_or_generate_toc(pkg, manifest_el, spine_el, uid_val)

    # 11. Limpiar contenido activo prohibido (TXT-009) y entidades HTML4 en EPUB 3 (TXT-002)
    _clean_xhtml_safety_and_entities(pkg)


def _repair_or_generate_toc(
    pkg: EpubPackage,
    manifest_el: Optional[LET._Element],
    spine_el: Optional[LET._Element],
    uid_val: str,
) -> None:
    if manifest_el is None or spine_el is None:
        return

    ns = pkg.opf_ns_prefix()
    manifest_by_id = {it.attrib.get("id", ""): it for it in pkg.get_manifest_items()}

    ncx_item = None
    ncx_zpath = ""
    for it in pkg.get_manifest_items():
        mtype = (it.attrib.get("media-type") or "").lower()
        href = (it.attrib.get("href") or "").strip()
        if mtype == "application/x-dtbncx+xml" or href.lower().endswith(".ncx"):
            zp = pkg.resolve_href(pkg.opf_dir, href)
            if zp in pkg.files:
                ncx_item = it
                ncx_zpath = zp
                break

    # Caso A: NO existe toc.ncx -> generarlo desde el spine (arregla los 65 relatos!)
    if not ncx_zpath:
        # Limpiar item roto de ncx si existía en manifest sin archivo
        for it in list(pkg.get_manifest_items()):
            if (it.attrib.get("media-type") or "").lower() == "application/x-dtbncx+xml":
                manifest_el.remove(it)

        ncx_zpath = posixpath.join(pkg.opf_dir, "toc.ncx") if pkg.opf_dir else "toc.ncx"
        ncx_dir = posixpath.dirname(ncx_zpath)

        # Construir entradas desde el spine
        nav_entries: List[Tuple[str, str]] = []
        for idx, ref in enumerate(pkg.get_spine_itemrefs(), 1):
            it = manifest_by_id.get(ref.attrib.get("idref", ""))
            if it is None:
                continue
            href = (it.attrib.get("href") or "").strip()
            zp = pkg.resolve_href(pkg.opf_dir, href)
            if zp not in pkg.files:
                continue
            base_low = posixpath.basename(zp).lower()
            if idx == 1 and any(k in base_low for k in ("cover", "portada", "cubierta")):
                label = "Portada"
            else:
                label = _extract_heading_from_xhtml(pkg.files[zp], fallback=f"Sección {idx}")
            rel_src = posixpath.relpath(zp, ncx_dir) if ncx_dir else zp
            nav_entries.append((label, rel_src))

        if nav_entries:
            ncx_root = LET.Element(f"{{{NCX_NS}}}ncx", nsmap={None: NCX_NS}, version="2005-1")
            head = LET.SubElement(ncx_root, f"{{{NCX_NS}}}head")
            m_uid = LET.SubElement(head, f"{{{NCX_NS}}}meta")
            m_uid.set("name", "dtb:uid")
            m_uid.set("content", uid_val or f"urn:uuid:{uuid.uuid4()}")
            m_dep = LET.SubElement(head, f"{{{NCX_NS}}}meta")
            m_dep.set("name", "dtb:depth")
            m_dep.set("content", "1")
            doc_t = LET.SubElement(ncx_root, f"{{{NCX_NS}}}docTitle")
            LET.SubElement(doc_t, f"{{{NCX_NS}}}text").text = nav_entries[0][0]
            nav_map = LET.SubElement(ncx_root, f"{{{NCX_NS}}}navMap")

            for i, (lbl, src) in enumerate(nav_entries, 1):
                np = LET.SubElement(nav_map, f"{{{NCX_NS}}}navPoint")
                np.set("id", f"navPoint-{i}")
                np.set("playOrder", str(i))
                nl = LET.SubElement(np, f"{{{NCX_NS}}}navLabel")
                LET.SubElement(nl, f"{{{NCX_NS}}}text").text = lbl
                ct = LET.SubElement(np, f"{{{NCX_NS}}}content")
                ct.set("src", src)

            pkg.files[ncx_zpath] = LET.tostring(ncx_root, xml_declaration=True, encoding="UTF-8", pretty_print=True)
            ncx_id = "ncx"
            if ncx_id in manifest_by_id:
                ncx_id = "ncx_toc"
            new_item = LET.SubElement(manifest_el, f"{ns}item")
            new_item.set("id", ncx_id)
            new_item.set("href", pkg.rel_href_from_opf(ncx_zpath))
            new_item.set("media-type", "application/x-dtbncx+xml")
            spine_el.set("toc", ncx_id)
            pkg.record_change(f"TOC-001: Generado toc.ncx automático ({len(nav_entries)} entrada(s))")
        return

    # Caso B: toc.ncx existe -> sincronizar dtb:uid, limpiar enlaces/anclas rotos y playOrder
    if ncx_item is not None and spine_el.attrib.get("toc") != ncx_item.attrib.get("id"):
        spine_el.set("toc", ncx_item.attrib.get("id", "ncx"))
        pkg.record_change("TOC-001: Enlazado atributo toc del <spine> con toc.ncx")

    ncx_root = _xml_parse_recover(pkg.files[ncx_zpath])
    if ncx_root is None:
        return

    ncx_changed = False
    ncx_dir = posixpath.dirname(ncx_zpath)

    # Sincronizar dtb:uid (TOC-002)
    if uid_val:
        for el in ncx_root.iter():
            if _local_tag(el) == "meta" and el.attrib.get("name", "").lower() == "dtb:uid":
                if el.attrib.get("content", "").strip() != uid_val:
                    el.set("content", uid_val)
                    ncx_changed = True
                    pkg.record_change("TOC-002: Sincronizado dtb:uid en toc.ncx con OPF")

    # Limpiar navPoints con archivo inexistente o ancla #id rota (TOC-003)
    ids_cache: Dict[str, Set[str]] = {}
    removed_np = 0
    fixed_anchors = 0
    for np in list(ncx_root.iter()):
        if _local_tag(np) != "navpoint":
            continue
        content_el = None
        for sub in np:
            if _local_tag(sub) == "content":
                content_el = sub
                break
        if content_el is None:
            continue
        src = (content_el.attrib.get("src") or "").strip()
        if not src:
            continue
        base_part, sep, frag = src.partition("#")
        tz = pkg.resolve_href(ncx_dir, base_part)
        if tz not in pkg.files:
            parent = np.getparent()
            if parent is not None:
                # Promover hijos válidos antes de eliminar
                sub_nps = [ch for ch in list(np) if _local_tag(ch) == "navpoint"]
                idx_p = list(parent).index(np)
                parent.remove(np)
                for ch in reversed(sub_nps):
                    parent.insert(idx_p, ch)
                removed_np += 1
                ncx_changed = True
        elif sep and frag:
            if tz not in ids_cache:
                ids_cache[tz] = _collect_ids_in_xhtml(pkg.files[tz])
            if urllib.parse.unquote(frag) not in ids_cache[tz]:
                # Quitar ancla rota preservando el enlace al archivo destino
                content_el.set("src", base_part)
                fixed_anchors += 1
                ncx_changed = True

    if removed_np or fixed_anchors:
        pkg.record_change(f"TOC-003: Reparado toc.ncx ({removed_np} entradas rotas eliminadas, {fixed_anchors} anclas saneadas)")

    # Renumerar playOrder secuencialmente (TOC-005)
    nav_points = [el for el in ncx_root.iter() if _local_tag(el) == "navpoint"]
    old_orders = [np.attrib.get("playOrder", "") for np in nav_points]
    new_orders = [str(i) for i in range(1, len(nav_points) + 1)]
    if nav_points and old_orders != new_orders:
        for np, po in zip(nav_points, new_orders):
            np.set("playOrder", po)
        ncx_changed = True
        pkg.record_change("TOC-005: Renumerado playOrder secuencial en toc.ncx")

    if ncx_changed:
        pkg.files[ncx_zpath] = LET.tostring(ncx_root, xml_declaration=True, encoding="UTF-8", pretty_print=True)

    # En EPUB 3: asegurar también documento de navegación properties="nav" si falta (OPF-002 / TOC-001)
    if pkg.is_epub3:
        has_nav = any(
            "nav" in (it.attrib.get("properties") or "").lower().split()
            and pkg.resolve_href(pkg.opf_dir, it.attrib.get("href", "")) in pkg.files
            for it in pkg.get_manifest_items()
        )
        if not has_nav:
            nav_zpath = posixpath.join(pkg.opf_dir, "nav.xhtml") if pkg.opf_dir else "nav.xhtml"
            nav_dir = posixpath.dirname(nav_zpath)
            li_items = []
            for idx, ref in enumerate(pkg.get_spine_itemrefs(), 1):
                it = manifest_by_id.get(ref.attrib.get("idref", ""))
                if it is None:
                    continue
                zp = pkg.resolve_href(pkg.opf_dir, it.attrib.get("href", ""))
                if zp not in pkg.files:
                    continue
                lbl = _extract_heading_from_xhtml(pkg.files[zp], fallback=f"Sección {idx}")
                rel_href = posixpath.relpath(zp, nav_dir) if nav_dir else zp
                li_items.append(f'      <li><a href="{html_mod.escape(rel_href)}">{html_mod.escape(lbl)}</a></li>')
            if li_items:
                nav_doc = (
                    '<?xml version="1.0" encoding="utf-8"?>\n'
                    '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/epub">\n'
                    "<head><title>Índice</title></head>\n"
                    '<body>\n  <nav epub:type="toc">\n    <ol>\n'
                    + "\n".join(li_items)
                    + "\n    </ol>\n  </nav>\n</body>\n</html>\n"
                ).encode("utf-8")
                pkg.files[nav_zpath] = nav_doc
                nav_id = "nav_toc"
                while nav_id in manifest_by_id:
                    nav_id += "_1"
                new_nav = LET.SubElement(manifest_el, f"{ns}item")
                new_nav.set("id", nav_id)
                new_nav.set("href", pkg.rel_href_from_opf(nav_zpath))
                new_nav.set("media-type", "application/xhtml+xml")
                new_nav.set("properties", "nav")
                pkg.record_change(f"OPF-002/TOC-001: Generado nav.xhtml obligatorio para EPUB 3 ({len(li_items)} entradas)")


def _clean_xhtml_safety_and_entities(pkg: EpubPackage) -> None:
    stripped_active = 0
    fixed_entities = 0
    for zpath, data in list(pkg.files.items()):
        ext = posixpath.splitext(zpath)[1].lower()
        if ext not in (".xhtml", ".html", ".htm"):
            continue
        text = data.decode("utf-8", errors="replace")
        orig_text = text

        # TXT-002: Entidades HTML4 nombradas sin DTD en EPUB 3
        if pkg.is_epub3 and "<!ENTITY" not in text and "DTD XHTML" not in text:
            if HTML4_NAMED_ENTITIES_RE.search(text):
                text = HTML4_NAMED_ENTITIES_RE.sub(_replace_html4_entity, text)
                fixed_entities += 1

        # TXT-009: Eliminar <script>, <iframe>, <object>, <embed>
        if re.search(r"<(?:script|iframe|object|embed)\b", text, re.I):
            new_text = re.sub(
                r"<(script|iframe|object|embed)\b[^>]*>.*?</\1>",
                "",
                text,
                flags=re.I | re.DOTALL,
            )
            new_text = re.sub(r"<(?:script|iframe|object|embed)\b[^>]*/>", "", new_text, flags=re.I)
            if new_text != text:
                text = new_text
                stripped_active += 1

        if text != orig_text:
            pkg.files[zpath] = text.encode("utf-8")

    if fixed_entities:
        pkg.record_change(f"TXT-002: Sustituidas entidades HTML4 por UTF-8/numéricas en {fixed_entities} archivo(s) EPUB 3")
    if stripped_active:
        pkg.record_change(f"TXT-009: Eliminado contenido activo (<script>/<iframe>) en {stripped_active} archivo(s)")
