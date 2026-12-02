# EPUBtoXteink

## 📖 ¿Qué hace y para qué sirve?
`EPUBtoXteink.py` es una utilidad de optimización creada para adaptar libros electrónicos (EPUBs) y fondos de pantalla a lectores de tinta electrónica (e-readers) con hardware limitado, como los modelos **Xteink X3**, **Xteink X4** y **Xteink X4 Pro**.

Los lectores de tinta electrónica de gama baja suelen congelarse, sufrir cuelgues por falta de RAM o renderizar mal las imágenes en color y el CSS complejo. Este programa soluciona todo eso al purgar fuentes, CSS externos y páginas vacías, reparar codificaciones corruptas (mojibake), dividir los capítulos inmensos por tamaño exacto en bytes y procesar todas las imágenes al formato nativo del panel. Genera un nuevo archivo **`_X3.epub`**, **`_X4.epub`** o **`_X4p.epub`** mediante escritura atómica (`.tmp`), traslada de forma segura el original a la subcarpeta **`ORIGINAL/`** (preservando el árbol de subcarpetas y sin sobrescribir copias distintas) y muestra al final un resumen con estadísticas de tamaño y tiempo.

### 📱 Perfiles de Dispositivo Soportados

| Modelo | Selección | Pantalla | Resolución (portrait) | PPI | RAM / CPU | Sufijo |
|--------|-----------|----------|-----------------------|-----|-----------|--------|
| **Xteink X3** | [1] | 3.7" | 480 × 640 px | ≈250 | 128 MB / ESP32 | `_X3` |
| **Xteink X4** | [2] | 4.3" | 480 × 800 px | ≈220 | 128 MB / ESP32-S3R8 | `_X4` |
| **Xteink X4 Pro** | [3] | 4.3" | 480 × 800 px | ≈220 | 128 MB / ESP32-S3R8 | `_X4p` |

Al arrancar, el programa recuerda tu último modelo, carpeta, modo de escaneo y ajustes de fondo en `config.json`. El umbral de splitting (300 KB por capítulo) es idéntico en todos los modelos por compartir la misma restricción de RAM por página.

## ⚙️ Funciones Principales

- **Validación de seguridad (`_has_drm`, `_safe_extract_zip`)**:
  - Detecta archivos EPUB protegidos con DRM (`META-INF/encryption.xml`, ignorando la ofuscación estándar de fuentes IDPF/Adobe) y los omite sin dañarlos ni moverlos.
  - Valida las rutas del archivo ZIP antes de extraer para evitar ataques *Zip Slip*.
- **Pipeline de imágenes multihilo (`_optimize_image`)**:
  1. Corrige orientación EXIF automáticamente (`ImageOps.exif_transpose`).
  2. Elimina miniaturas decorativas (≤ 15 px) e imágenes interiores totalmente blancas o negras sólidas.
  3. Redimensiona al máximo de la pantalla del dispositivo (X3: 480×640 px, X4/X4p: 480×800 px).
  4. Aplana canal Alpha (`RGBA`, `LA`, `PA`, `P` transparente) sobre fondo blanco.
  5. **Portadas**: escala de grises limpia en **JPEG** (calidad 95) para compatibilidad con el *bookshelf*.
  6. **Imágenes interiores**: **Dithering Floyd-Steinberg** cuantizado a los 4 niveles de gris nativos del panel (`#000000`, `#555555`, `#AAAAAA`, `#FFFFFF`) guardado como **BMP 24 bits RGB** sin paleta CLUT, garantizando extensión en minúsculas incluso en Windows.
- **Limpieza HTML/XHTML y reparación de mojibake (`clean_mojibake_and_typography`, `_purge_html_soup`, `_is_empty_or_blank_html`)**:
  - Repara errores habituales de doble codificación UTF-8 (`camiÃ³n` → `camión`, `Â¿` → `¿`) y elimina BOM residuales.
  - Preserva XHTML válido con `lxml` en modo XML cuando el documento está bien formado (manteniendo `<br/>`, `<img .../>` y atributos SVG `viewBox`/`xlink:href`), con fallback automático a parser HTML si el archivo original está mal formado.
  - Elimina scripts, `<style>`, `<link rel="stylesheet">`, archivos `.css` externos, fuentes (`.ttf`, `.otf`, `.woff`, `.woff2`), iframes, multimedia y atributos `style`/`class`.
  - Detecta y elimina páginas en blanco o vacías (sin texto ni imágenes reales), preservando portadas y tablas de contenidos.
  - Actualiza únicamente las imágenes efectivamente convertidas (resolviendo rutas URL-encoded como `%20`) y retira las referencias de imágenes eliminadas.
- **Splitting exacto por bytes (`_optimize_and_split_html`)**:
  - Divide capítulos > 300 KB agrupando nodos hijos por tamaño acumulado real en bytes en una sola pasada (`_part2`, `_part3`, ...), garantizando que **todos** los fragmentos —incluida la parte 1— queden por debajo del umbral.
- **Actualización consolidada de manifiestos (`_update_opf`, `_patch_ncx`, `_patch_nav`)**:
  - Lee y escribe `content.opf` en una sola pasada: retira fuentes, CSS, imágenes y páginas borradas, actualiza extensiones/media-types de imágenes y registra todos los capítulos divididos en `manifest` y `spine`.
  - Sincroniza `toc.ncx` (EPUB 2) y `nav.xhtml`/`toc.xhtml` (EPUB 3) eliminando enlaces a páginas vacías e insertando las continuaciones de capítulos divididos.
- **Optimizador de Fondos de Pantalla (`[5]` / `--wallpapers`)**:
  - Permite configurar brillo, contraste, giro (`0°/90°/180°/270°`), inversión de colores, modo de ajuste (`fit` o recorte centrado `fill`) y tramado (`floyd` o 4 grises puros).
  - Evita colisiones cuando coexisten imágenes con el mismo nombre y distinta extensión (p. ej. `fondo.jpg` y `fondo.png`).
- **Traslado seguro a `ORIGINAL/` y Estadísticas**:
  - Preserva el árbol exacto de subcarpetas dentro de `ORIGINAL/`. Si ya existe un archivo en destino, compara su hash SHA-256: solo descarta duplicados idénticos; si es distinto, guarda con sufijo único ` (1)`, ` (2)`, etc.
  - Muestra progreso con ETA en lotes grandes y un resumen final bilingüe (ES/EN) con archivos tratados, omitidos/errores, originales movidos, peso original vs. optimizado, porcentaje de reducción o incremento, desglose por archivo y tiempo total.
- **Escaneo Recursivo (`[6]` / `--recursive` / `--no-recursive`)**:
  - Permite incluir o excluir subcarpetas, ignorando siempre carpetas reservadas (`ORIGINAL`, `DOUBT`, `QUARANTINE`, `.git`, etc.) sin distinguir mayúsculas/minúsculas.
- **Logger con rotación**:
  - Guarda el registro en `EPUBtoXteink.log` (carpeta del programa) con rotación automática (`2 MB × 3 copias`).

## 🚀 Uso por Línea de Comandos (CLI) y Menú Interactivo

```bash
# Abrir menú interactivo
python EPUBtoXteink.py

# Optimizar una carpeta completa (recursivo)
python EPUBtoXteink.py "C:\MisLibros" --device X4p --recursive

# Optimizar en paralelo con 4 hilos de libros
python EPUBtoXteink.py "C:\MisLibros" --device X4p --jobs 4

# Solo carpeta raíz (sin subcarpetas)
python EPUBtoXteink.py "C:\MisLibros" --no-recursive

# Optimizar un único archivo EPUB
python EPUBtoXteink.py "C:\MisLibros\libro.epub" --device X4p

# Simulación (Dry-Run) sin modificar ni mover archivos
python EPUBtoXteink.py "C:\MisLibros" --dry-run

# Optimizar imágenes como fondos de pantalla (recorte centrado + contraste)
python EPUBtoXteink.py "C:\MisFondos" --wallpapers --device X4p --fill --contrast 1.2
```

## 📦 Librerías Necesarias

```bash
pip install -r EPUBtoXteink_requirements.txt
```

- **`beautifulsoup4`**: Navega y modifica los archivos `.xhtml`/`.html` y `.xml` internos del EPUB.
- **`Pillow` (PIL)**: Corrección EXIF, redimensionamiento, aplanado Alpha, brillo/contraste, detección de páginas sólidas y dithering Floyd-Steinberg a BMP 24 bits.
- **`lxml`**: *Opcional pero altamente recomendado*. Parser XML/HTML ultrarrápido que preserva sintaxis XHTML estricta y namespaces en OPF y NCX.

## 🧪 Pruebas Automáticas

```bash
python -m unittest discover -s tests -v
```
