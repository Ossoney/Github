# EPUB Master Suite — Estado del Proyecto y Documentación de Funcionalidades

> **Ubicación:** `C:\Users\OscarSson\Videos\GitHub\Epub\EPUBmaster`  
> **Versión:** 2.0 (Arquitectura Modular de Alto Rendimiento)  
> **Última actualización:** 2026-10-30  

---

## 1. Resumen General

**EPUB Master Suite** es una suite completa de utilidades para la gestión masiva de bibliotecas de libros electrónicos en formato `.epub` (optimizada para catálogos masivos de más de 75.000 títulos). 

El sistema combina:
- **Lectura directa del formato ZIP/OPF** (sin necesidad de descomprimir libros completos en memoria, de 15x a 50x más rápido que librerías tradicionales).
- **Procesamiento paralelo**: `ThreadPoolExecutor` para operaciones intensivas de I/O (lectura de metadatos, renombrado y actualización de OPF) y `ProcessPoolExecutor` para tareas intensivas de CPU (compresión de imágenes con Pillow y detección de páginas en blanco/sólidas).
- **Caché persistente en disco** de metadatos (`.epub_metadata_cache.json`).
- **Diagnóstico instantáneo del 100% de la biblioteca**: Nombres, idiomas y libros pesados se analizan al completo en ~0.05 segundos sin muestreos artificiales ni bloqueos.
- **Indexación y agrupación en $O(1)$** con algoritmos difusos y huella simétrica de palabras.

---

## 2. Funcionalidades Principales

### [1] Renombrado Inteligente de Archivos y Metadatos OPF
- **Formato estándar:** `Apellido, Nombre - Título.epub` (o `VV.AA. - Título.epub`).
- **Detección de autoría colectiva / varios autores:**  
  Identifica variantes como `VV.AA.`, `Varios autores`, `Autores varios`, `Various`, `Colectivo`, `Antología`, etc. (incluso sin tildes ni puntos).
- **Normalización integral:** Estandariza el nombre a `VV.AA. - Título.epub` y actualiza **en paralelo** la etiqueta interna `<dc:creator>` y el atributo `opf:file-as` del archivo `content.opf` dentro del ZIP.
- **Protección de copias de seguridad:** Antes de renombrar un libro en la biblioteca, guarda una copia original en la subcarpeta `ORIGINAL/` (sin sobreescritura accidental si ya existía).
- **Tratamiento de extras y versiones:** Extrae y preserva etiquetas de versión como `[v2]`, `(r1.0)`, `[Calibre]`, deduplicándolas para evitar repeticiones.
- **Detección de nombres invertidos en fallback:** Si un EPUB no contiene metadatos Dublin Core internos y su nombre estaba como `Título - Autor, Nombre`, detecta la inversión y lo corrige al orden canónico.
- **Casos dudosos:** Si un archivo no contiene metadatos recuperables ni estructura reconocible, se aísla de forma segura en `DOUBT/`.

---

### [2] Detección y Gestión de Duplicados (con Reconocimiento Simétrico)
- **Embudo de búsqueda masiva en $O(1)$:** Agrupa inicialmente por autor canónico y título normalizado (eliminando acentos, mayúsculas, notas de edición y corchetes).
- **Reconocimiento Simétrico de Nombres Invertidos:**  
  Detecta duplicados cruzados donde un libro tiene formato `Autor - Título` y otro `Título - Autor` (ejemplo: `Asimov, Isaac - Fundación.epub` frente a `Fundación - Isaac Asimov.epub`).  
  Utiliza una huella simétrica de palabras ordenadas alfabéticamente (`_symmetric_fingerprint`), encontrándolos de inmediato sin penalización de rendimiento.
- **Detección de orientación y corrección en 1 clic:**  
  Si detecta que uno de los libros del grupo está invertido (`Título - Autor`), lo marca visualmente:  
  `[⚠ INVERTIDO: Título - Autor -> Sugerido: Asimov, Isaac - Fundación.epub]`  
  Pulsando la opción **`[C]`**, el usuario puede **corregir y renombrar automáticamente** el archivo invertido a su forma canónica.
- **Auto-resolución por versión más reciente:**  
  Si en un grupo de duplicados los libros son idénticos y solo difieren en la etiqueta de versión (ejemplo: `r1.0` frente a `v2.1` o sin versión), el programa **conserva automáticamente la versión más alta** y traslada las versiones obsoletas a `POSIBLES_DUPLICADOS/`.
- **Revisión manual asistida:** Para los casos ambiguos, muestra tamaño en KB y opciones rápidas para mover copias no deseadas a `POSIBLES_DUPLICADOS/` o pausar (`S`).

---

### [3] Limpieza y Filtrado de Idiomas
- **Detección por etiquetas:** Escanea códigos ISO 639-1 y 639-2 entre corchetes o paréntesis en el nombre de archivo (ejemplo: `[EN]`, `[FR]`, `(GL)`, `[DE]`, `[IT]`, `[PT]`, etc.).
- **Unificación por idioma:** Agrupa variantes de un mismo idioma (como `[EN]` y `(EN)`) bajo un único código con nombre legible (`EN (Inglés)`).
- **Selección simplificada por letras o números:** Permite seleccionar qué idiomas mover mediante letras individuales o combinadas (`a`, `b`, `a, c` o `ab`), números (`1`, `2`), códigos (`EN`) o `[T]` para todos, tanto en mayúsculas como en minúsculas.
- **Lista blanca inteligente:** Evita falsos positivos con palabras comunes en español (ejemplo: `[NO]`, `[SIN]`) y números romanos (`[II]`, `[IV]`, `[IX]`).
- **Movimiento seguro (sin borrado destructivo):**  
  Los archivos filtrados se trasladan a la carpeta `_BORRADOS_IDIOMA/` para que el usuario pueda revisarlos antes de eliminarlos definitivamente.

---

### [4] Optimización Profunda de EPUBs (Tamaño y Páginas Vacías)
- **Procesamiento paralelo multi-proceso (`ProcessPoolExecutor`):** Distribución equitativa en todos los núcleos de la CPU.
- **Optimización de imágenes:**  
  - Redimensionamiento proporcional de imágenes con ancho superior al configurado (`MAX_IMAGE_WIDTH`, por defecto 1000 px) mediante filtro Lanczos.  
  - Compresión JPEG/PNG inteligente (`QUALITY_COMPRESSION = 75`) con preservación de canales alfa / transparencia (`RGBA`, `P`).
- **Eliminación de páginas en blanco o páginas negras/sólidas:**  
  - Escanea archivos XHTML en busca de páginas sin texto visible ni imágenes.  
  - Detecta páginas con una sola imagen completamente blanca, negra o transparente mediante análisis de extremos de canal (`_is_solid_color_image`).  
  - Limpia las referencias en el `manifest` y `spine` del archivo `OPF`, y elimina los nodos huérfanos correspondientes en el árbol de navegación `NCX`.  
  - **Protección estricta de portadas:** No elimina jamás las páginas o imágenes designadas como `cover` o portada.
- **Minificación de código:** Limpieza de comentarios HTML/CSS y espacios en blanco redundantes.
- **Reemplazo atómico seguro:** Solo modifica el archivo en disco si se logra un ahorro efectivo de espacio o se eliminaron páginas vacías, garantizando la validez de la especificación EPUB (`mimetype` sin comprimir al inicio).

---

### [5] Estadísticas de la Biblioteca
- Recuento total de EPUBs y libros ubicados en subcarpetas.
- Tamaño total, promedio por libro y extremos (más pesado / más ligero).
- Distribución por rangos: ligeros (<1 MB), normales (1–10 MB) y pesados (>10 MB).
- Autores únicos detectados.
- Porcentaje de libros con nombres no normalizados o con etiquetas de idioma.
- Muestreo rápido de metadatos Dublin Core (`dc:title`, `dc:creator`).

---

### [6] Modo Simulación (Dry-Run)
- Permite ejecutar cualquier operación (Renombrar, Optimizar, Limpiar Idiomas, etc.) mostrando en pantalla lo que haría paso a paso **sin tocar ni un solo archivo en el disco**.

---

### [7] Restauración / Deshacer (`restore_originals`)
- Permite revertir de forma limpia cualquier renombramiento anterior.
- Lee los archivos respaldados en `ORIGINAL/`, los devuelve a la carpeta principal restaurando su nombre original y limpia la carpeta de respaldo tras confirmación del usuario.

---

### [8] Alternancia de Escaneo Recursivo
- Permite alternar con una sola tecla entre procesar **solo la carpeta raíz** o **incluir subcarpetas**, omitiendo automáticamente carpetas del sistema (`ORIGINAL`, `DOUBT`, `_BORRADOS_IDIOMA`, `POSIBLES_DUPLICADOS`, `.git`).

---

## 3. Modo CLI / Automatización Headless

El programa puede ejecutarse como script o tarea programada sin necesidad de interfaz interactiva:

```bash
# Ver ayuda y parámetros disponibles
python EPUBMaster.py --help

# Renombrar biblioteca en modo simulación
python EPUBMaster.py --folder "C:\Ruta\Libros" --action rename --dry-run

# Renombrar de forma recursiva (incluyendo subcarpetas)
python EPUBMaster.py --folder "C:\Ruta\Libros" --action rename --recursive

# Buscar y auto-resolver duplicados
python EPUBMaster.py --folder "C:\Ruta\Libros" --action dupes

# Optimizar EPUBs (imágenes, páginas vacías)
python EPUBMaster.py --folder "C:\Ruta\Libros" --action optimize

# Obtener informe de estadísticas
python EPUBMaster.py --folder "C:\Ruta\Libros" --action stats

# Deshacer renombrados restaurando copias originales
python EPUBMaster.py --folder "C:\Ruta\Libros" --action restore
```

---

## 4. Archivo de Configuración (`config.json`)

Ubicado en la raíz del proyecto. Si no existe, se genera automáticamente con los siguientes valores:

```json
{
  "quality_compression": 75,
  "max_image_width": 1000,
  "umbral_similitud": 0.85,
  "recursive_scan": false,
  "diagnostics_cache_ttl": 30,
  "enable_metadata_cache": true
}
```

---

## 5. Estructura del Código

```text
EPUBmaster/
├── EPUBMaster.py             # Entrada principal (Menú interactivo y despachador CLI)
├── config.json               # Configuración global del usuario
├── requirements.txt          # Dependencias de Python (Pillow, ebooklib)
├── epubmaster-estado.md      # Este documento de referencia y arquitectura
├── epubmaster.log            # Fichero de registro persistente de operaciones
├── .epub_metadata_cache.json # Caché de metadatos en disco (ignorado en git)
├── epub_modules/
│   ├── __init__.py
│   ├── utils.py              # Logging, caché persistente, XML/ZIP parsing, barra de progreso
│   ├── renamer.py            # Renombrado, VV.AA. paralelo, extras, restore_originals
│   ├── dupe_finder.py        # Agrupación canónica y huella simétrica invertidos
│   ├── optimizer.py          # Multiprocessing, Pillow, páginas en blanco/sólidas, minificado
│   ├── lang_cleaner.py       # Detección y segregación segura por etiquetas de idioma
│   └── stats.py              # Diagnóstico y métricas de la biblioteca
└── tests/
    ├── __init__.py
    ├── test_renamer.py       # Tests de inversión, VV.AA., extras, expresiones regulares
    ├── test_dupe_finder.py   # Tests de claves canónicas, huella simétrica y auto-resolución
    └── test_utils.py         # Tests de caché de metadatos, búsqueda de archivos y configuración
```

---

## 6. Pruebas Unitarias

Para ejecutar la batería completa de tests unitarios:

```bash
python -m unittest discover -s tests -p "test_*.py"
```

*Estado actual de la suite:* **23 pruebas ejecutadas, 0 fallos.**
