# EPUBaudit — Motor de Auditoría Masiva de Bibliotecas EPUB / ePubLibre

> **Ubicación:** `Epub/EPUBaudit`  
> **Versión:** 1.1.1 (Auditoría 81 reglas + Normalizador L1–L4 + Bloque 1 Offline + Bloque 3 Online con caché SQLite)  
> **Garantía de integridad:** **Auditor 100% SOLO LECTURA**; Normalizador con copia inmutable en `ORIGINAL/` + journal acumulativo `ORIGINAL/norm_journal.json` + puerta anti-regresión + `--restore`.

---

## 1. Propósito

**EPUBaudit** analiza bibliotecas masivas de ePubLibre (diseñado para catálogos de **>74.000 EPUBs**) para detectar con precisión **qué fallos existen y en qué volumen aparecen** antes de construir o ejecutar cualquier normalizador automático.

Su arquitectura modular (`audit_modules/`) permite usarlo hoy como proyecto independiente y, en el futuro, integrarlo directamente dentro de `EPUBmaster` como módulo adicional.

---

## 2. Arquitectura y Rendimiento

- **Lectura directa ZIP + lxml/XML + Pillow** (sin descomprimir libros en disco temporal ni usar librerías lentas).
- **Paralelismo multi-núcleo (`ProcessPoolExecutor`)** por ventanas para mantener bajo el uso de RAM en catálogos de decenas de miles de libros.
- **Caché incremental SQLite (`epubaudit_cache.sqlite` en modo WAL)** indexada por `(ruta, mtime_ns, size, perfil, versión_motor)`:
  - Permite re-auditar la biblioteca en segundos.
  - Si se interrumpe con `Ctrl+C`, conserva en disco todo lo ya auditado (guardado por lotes de 200 libros).
- **Dos perfiles de auditoría:**
  - `fast`: ZIP, `mimetype`, `container.xml`, DRM, OPF, manifest, spine, TOC, todos los metadatos/convenciones ePubLibre, tamaños de capítulos, rutas Windows, nomenclatura y duplicados de catálogo.
  - `deep` *(por defecto)*: Todo lo anterior + validación XML estricta de XHTML, entidades HTML4 en EPUB 3, mojibake / codificación corrupta, páginas vacías, idioma real del texto vs `dc:language`, artefactos PDF/OCR, libros truncados/muestra, enlaces y notas al pie rotas, validación de imágenes con Pillow (corruptas, CMYK, extensión falsa, portada diminuta/sólida, SVG `viewBox`), CSS/fuentes y duplicados binarios exactos SHA-256 (calculado únicamente entre archivos con el mismo tamaño en bytes).

---

## 3. Catálogo de Reglas (81 reglas en 8 categorías)

| Categoría | Código | Qué detecta |
|---|---|---|
| **ZIP** | `ZIP-001`..`ZIP-010` | ZIP corrupto/0B, falso EPUB (PDF/RAR/MOBI/HTML), `mimetype` ausente/comprimido/no primero, `container.xml` roto, DRM real vs ofuscación de fuentes, rutas Windows `\`/`..`, entradas duplicadas, basura SO (`__MACOSX`, `Thumbs.db`), compresión incompatible. |
| **OPF** | `OPF-001`..`OPF-012` | XML roto, incoherencia EPUB 2/3, ítems faltantes o desajuste mayúsculas, archivos huérfanos en ZIP, spine vacío/roto/duplicado, XHTML fuera del spine, MIME incoherente, `unique-identifier` roto, IDs inválidos/duplicados, `<guide>` roto, **maquetación fija (`pre-paginated`)**, **orden lexicográfico sospechoso del spine (`cap1, cap10, cap2`)**. |
| **TOC** | `TOC-001`..`TOC-006` | Sin NCX ni NAV, `dtb:uid` ≠ OPF, enlaces/anclas `#id` rotas, TOC vacío o con títulos genéricos (`Section0001`), `playOrder` roto, desincronización NCX ↔ NAV. |
| **META** | `META-001`..`META-015` | Título/autor ausente o basura, autoría colectiva sin unificar (`AA. VV.`, `Varios autores`, `Anónimo`), coautores (`&`/múltiples `dc:creator`), `opf:file-as`, `dc:language` no ISO, **contradicción `dc:language` vs idioma real del texto**, saga en título sin `calibre:series`, sinopsis ausente/mojibake, géneros (`dc:subject`) vacíos/en inglés/concatenados, fecha inválida, ISBN checksum inválido, spam en metadatos, desajuste nombre ↔ OPF, **título/autor en TODO MAYÚSCULAS o todo minúsculas**. |
| **IMG** | `IMG-001`..`IMG-010` | Portada ausente/mal declarada, portada duplicada, portada diminuta/sólida, SVG `viewBox` desajustado, imágenes **CMYK**, imágenes corruptas, extensión falsa vs magic bytes, imágenes sobredimensionadas/sólidas, `<img src>` roto o URL remota, **relación de aspecto anómala en portada (apaisada/deformada)**. |
| **TXT** | `TXT-001`..`TXT-013` | XHTML mal formado, entidades HTML4 sin DTD en EPUB 3, **mojibake / `\ufffd` / BOM / control chars**, capítulos >300 KB, páginas vacías, artefactos PDF/OCR, libro truncado/muestra, enlaces/notas internas rotas, contenido activo/remoto prohibido, plantilla incompleta/spam web, **capítulos duplicados idénticos**, **EPUB solo-imagen/escaneado**, **muros de texto o diálogos con guion corto `-`**. |
| **CSS** | `CSS-001`..`CSS-006` | CSS enlazado inexistente, CSS destructivo (modo oscuro, `position:fixed`), bloat Calibre/Word, `@font-face` roto, fuentes embebidas sin usar, ofuscación de fuentes incoherente. |
| **LIB** | `LIB-001`..`LIB-009` | Nombre no canónico, nombre invertido (`Título - Autor`), signos huérfanos Windows (`¿` sin `?`)/etiquetas duplicadas, nombre ASCII vs OPF con tildes, ruta Windows >255 caracteres, etiqueta de idioma extranjero (`[EN]`, `[CA]`, `[GL]`), duplicado binario exacto (SHA-256), duplicado de obra / múltiples revisiones ePubLibre (`[ID]` `r1.0` vs `r1.4`), **duplicado de contenido real por huella de texto**. |

---

## 4. Informes Generados

Cada auditoría guarda sus resultados en `Epub/EPUBaudit/reports/audit_<carpeta>_<fecha>/` (sin escribir jamás en la carpeta de tu biblioteca):

- **`informe_auditoria.html`**: Panel interactivo offline en modo oscuro con KPIs, resumen por categoría, volumen por regla y buscador/filtro instantáneo de libros afectados.
- **`resumen_reglas.csv`**: Conteo y % de biblioteca por cada regla detectada (UTF-8 con BOM, compatible directo con Excel).
- **`libros_resumen.csv`**: Una fila por cada EPUB con metadatos extraídos, idioma declarado vs detectado, portada, ID/revisión ePubLibre y códigos de fallo.
- **`hallazgos_detalle.csv`**: Listado completo libro × fallo para filtrado fino.
- **`duplicados.csv`**: Grupos de duplicados binarios exactos, grupos por mismo ID ePubLibre (con revisión recomendada a conservar) y duplicados de obra.
- **`auditoria.json`**: Salida estructurada lista para alimentar la futura Fase 2 (normalizador).

---

## 5. Uso — Auditoría (Fase 1, Solo Lectura) y Normalización (Fase 2, Segura)

```bash
# --- FASE 1: AUDITORÍA SOLO LECTURA ---
python EPUBAudit.py
python EPUBAudit.py --folder "C:\Ruta\TuBiblioteca" --profile deep --limit 500
python EPUBAudit.py --folder "C:\Ruta\TuBiblioteca" --profile fast

# --- FASE 2: NORMALIZACIÓN SEGURA (L1..L4) ---
# Simulación completa (Dry-Run) con informe Delta Antes/Después sin modificar nada
python EPUBNorm.py --folder "C:\Ruta\TuBiblioteca" --dry-run

# Ejecución real por defecto (backup inmutable en ORIGINAL/ + verificación anti-regresión)
python EPUBNorm.py --folder "C:\Ruta\TuBiblioteca" --levels 1,2,3,4

# Ejecución real con enriquecimiento online opt-in (Open Library -> Google Books + caché SQLite)
python EPUBNorm.py --folder "C:\Ruta\TuBiblioteca" --levels 1,2,3,4 --enrich-online

# Ejecución en carpeta espejo sin tocar la carpeta origen
python EPUBNorm.py --folder "C:\Ruta\TuBiblioteca" --out-dir "C:\Ruta\Normalizada"

# Deshacer / Restaurar todos los originales desde ORIGINAL/ (auto-detecta ORIGINAL/norm_journal.json)
python EPUBNorm.py --folder "C:\Ruta\TuBiblioteca" --restore
```

### Niveles de Normalización (`EPUBNorm.py`)
- **Nivel 1 (`L1`)**: `mimetype` primero y `STORED`, basura SO/Calibre, rutas ZIP, OPF XML/IDs inválidos, poda de referencias rotas de fuentes/CSS/guías, `unique-identifier` (protegido si hay fuentes ofuscadas), generación/reparación de `toc.ncx` y `nav.xhtml` (EPUB 3), entidades HTML4 en EPUB 3 y eliminación de `<script>`/`<iframe>`.
- **Nivel 2 (`L2`)**: Reconstrucción de `<metadata/>` vacío desde nombre de archivo, corrección de título/autor intercambiados (con guardia anti-falsos-positivos), `VV.AA.` unificado, `opf:file-as` respetando apellidos hispanos/partículas/coautores/iniciales, `dc:language` ISO + detección real, sagas en `calibre:series`, separación y traducción de `<dc:subject>`, normalización de TODO MAYÚSCULAS (`META-015`), rescate offline desde `sinopsis.xhtml`/`info.xhtml`, limpieza de fechas `0101-01-01`/spam y enriquecimiento online opt-in (`--enrich-online`).
- **Nivel 3 (`L3`)**: Reparación de mojibake/UTF-8, incrustación prioritaria de portada real descargada online o generación automática de **portada tipográfica minimalista (600×900)**, CMYK→sRGB, extensión engañosa, eliminación de imágenes interiores sólidas negras/blancas y páginas vacías (renumerando `playOrder`), eliminación de capítulos duplicados (`TXT-011`), guardia de maquetación fija (`OPF-011`), división de capítulos >300 KB, CSS compatible con Modo Oscuro, re-enlazado de anclas movidas (`TXT-008`) y limpieza de fuentes huérfanas.
- **Nivel 4 (`L4`)**: Renombrado completo ePubLibre (`Apellido, Nombre - [Saga NN] Título [ID] (rX.Y).epub`, respetando 2 apellidos, iniciales como `Clifford D.`, coautores, guiones, tildes/ñ, sin `¿` huérfanos y rutas Windows ≤255) + movimiento seguro de duplicados exactos y revisiones obsoletas a `POSIBLES_DUPLICADOS/`.

---

## 6. Pruebas Unitarias y de Estrés (29 pruebas)

```bash
python -m unittest discover -s tests -p "test_*.py" -v
```
