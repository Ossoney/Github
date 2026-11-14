# Informe de Diagnóstico, Mejoras Implementadas y Próximos Pasos
**Proyecto:** PDFCBZtoEPUB  
**Fecha:** 3 de noviembre de 2026  

---

## 1. Diagnóstico de la Conversión (Colección Walter Riso)

Durante la inspección de los PDFs originales en `ORIGINAL/` y los EPUBs generados en `C:\Users\OscarSson\Videos\Autodesarrollo\AUTOAYUDA\Walter Riso\`, se detectaron 6 deficiencias críticas:

1. **Pérdida total de portadas en modo texto:**
   * `convert_pdf_text_to_epub()` no extraía ni empaquetaba imágenes.
   * La página 0 se procesaba como un capítulo de texto vacío (`chapter_001.xhtml`) con números huérfanos (`<p>2</p><p>3</p>`). En `content.opf` no existía `cover-image`.
2. **Fragmentación en micro-capítulos y capítulos vacíos (TOC nativo):**
   * El detector tomaba indistintamente niveles 1, 2 y 3 del índice.
   * Al compartir dos entradas la misma página (ej: *Eros* y *Philia* en pág. 11), `end_page = next_start - 1` producía rangos vacíos (`range(10, 10)`), creando capítulos sin texto (`<h1>Eros</h1></body>`).
   * Las oraciones quedaban partidas entre capítulos a mitad de frase.
3. **Detección heurística defectuosa (sin TOC):**
   * En libros sin índice, las letras capitulares (*Drop Caps* como «U», «Q», «L») con tamaño grande eran interpretadas como capítulos independientes.
   * Títulos en varias líneas quedaban truncados (ej: `HACIA UN BUEN`).
4. **Contaminación del texto con cabeceras y números de página:**
   * Números de pie (`10`, `11`, `12`) y cabeceras repetidas se incrustaban dentro del texto como párrafos o cortando oraciones.
5. **Pérdida de imágenes interiores:**
   * Ilustraciones, esquemas y fotos del autor dentro del cuerpo del libro se ignoraban en modo texto.
6. **Saltos de línea rígidos dentro de párrafos:**
   * Cada renglón físico del PDF contenía `\n`, impidiendo la justificación fluida en lectores de tinta electrónica.

---

## 2. Mejoras y Correcciones Implementadas

### A. Portada Oficial EPUB
* Se implementó `_extract_cover_image()` para extraer la página 0 en alta definición.
* Se crea `cover.xhtml` y se registra en `content.opf` con:
  * `<item id="cover-image" href="images/cover.jpg" media-type="image/jpeg" properties="cover-image"/>`
  * `<item id="cover-page" href="cover.xhtml" media-type="application/xhtml+xml"/>`
  * `<meta name="cover" content="cover-image"/>`
  * Inserción como primer elemento en el `spine`.
* Se descartan del flujo de texto entradas preliminares redundantes («Portada», «Página de título»).

### B. Extracción Limpia y Maquetación Editorial
* Nueva función `_extract_clean_page_paragraphs()`:
  * Supresión de números de pie de página y cabeceras repetidas.
  * *De-hyphenation* automático para palabras partidas con guion al final de renglón.
  * Reconstrucción de párrafos fluidos y continuidad de oraciones entre páginas consecutivas.
  * Supresión del título de capítulo duplicado como primer párrafo del texto.

### C. Detección Inteligente de Capítulos
* **Con TOC nativo:** Filtrado jerárquico que garantiza que cada archivo de capítulo tenga contenido real y que no existan capítulos vacíos ni frases cortadas.
* **Heurística (sin TOC):** Filtrado de letras capitulares individuales (`len <= 2`), fusión de títulos multilínea y supresión de encabezados recurrentes.

### D. Preservación de Imágenes Interiores
* Las imágenes incrustadas significativas (>100x100 px) se extraen, se guardan en `images/img_p{pag}_{idx}.jpg`, se declaran en el `manifest` y se insertan con `<div class="img-container"><img .../></div>`.

### E. Restauración Ortográfica Avanzada (`repair_damaged_text_artifacts`)
* Se expandieron las reglas de reparación para caracteres corruptos (`\ufffd`):
  * Tildes y eñes frecuentes: `prólogo`, `española`, `corazón`, `razón`, `más`, `mí`, `él`, `está`, `año`, etc.
  * Desinencias verbales: condicional e imperfecto (`-aría`, `-ería`, `-iría`, `-ía`).
  * Signos ortográficos de apertura: interrogación (`¿`), admiración (`¡`) y comillas tipográficas (`“...”`).

---

## 3. Instalación de Tesseract OCR y Modelos Multilingües

* **Motor:** Instalado en `C:\Program Files\Tesseract-OCR\tesseract.exe`.
* **Modelos descargados y configurados** en `%LOCALAPPDATA%\Tesseract-OCR\tessdata`:
  * 🇪🇸 **Español (`spa`)** *(causa principal por la que antes fallaba el OCR)*
  * 🇪🇸 Catalán (`cat`)
  * 🇵🇹 Portugués (`por`)
  * 🇫🇷 Francés (`fra`)
  * 🇩🇪 Alemán (`deu`)
  * 🇮🇹 Italiano (`ita`)
  * 🇬🇧 Inglés (`eng`)
  * 📐 Orientación y script (`osd`)
* **Variable de entorno:** `TESSDATA_PREFIX` configurada permanentemente en Windows.
* **Muestreo de viabilidad corregido:** `_test_ocr_quality` ahora muestrea páginas interiores de lectura (3, 5, 8) en lugar de limitarse a la portada (página 0).
* **Resultado:** Los 4 libros escaneados de Walter Riso que antes fallaban ahora son **100% OCR viables**:
  * `El Camino De Los Sabios` → Viable (2.004 caracteres extraídos en pág. 6).
  * `El poder del pensamiento flexible` → Viable.
  * `La Afectividad Masculina` → Viable.
  * `Sabiduria Emocional` → Viable.

---

## 4. Formato de Ahorro / Variación de Tamaño

Se ajustó la fórmula y presentación:
* **Reducción de tamaño (Ahorro):** Signo negativo explícito.
  * Pantalla: `Original: 10.00 MB → EPUB: 1.50 MB (Ahorro: -85.0%)`
  * Tabla resumen: `-8.50 MB (-85.0%)`
* **Aumento de tamaño:** Signo positivo explícito.
  * Pantalla: `Original: 3.79 MB → EPUB: 22.76 MB (Aumento: +500.3%)`
  * Tabla resumen: `+18.97 MB (+500.3%)`

---

## 5. Mejoras Implementadas de Control de Tamaño (Enfoque Opción C)

Se implementó el sistema de alerta y política configurable de aumento de tamaño:
1. **Opción en Menú Principal `[ 9 ]` y CLI:**
   * Menú interactivo TUI: `[ 9 ] Permitir Aumento de Tamaño: SÍ / NO`.
   * CLI: argumentos `--allow-increase` / `--no-allow-increase` (por defecto: `NO`).
2. **Alerta visual destacada en consola y log:**
   * `⚠️ [ALERTA DE PESO] El EPUB (22.76 MB) es mayor que el original (3.79 MB).`
3. **Protección del archivo original:**
   * Si `Permitir Aumento` está en `NO` y el EPUB resultante es mayor que el PDF original:
     * Se emite la advertencia `🛑 Traslado a ORIGINAL/ cancelado ('Permitir Aumento: NO'). Original retenido.`
     * El archivo PDF original **NO se traslada a `ORIGINAL/`**, quedando disponible en la carpeta activa para revisión o reintento con otros parámetros.
     * En la tabla de resumen final se contabiliza en la fila `Aumento bloqueado`.
   * Si está en `SÍ`, se muestra el aviso de aumento pero se realiza el traslado normal.

---

## 7. Caso de Estudio: Sabiduría Emocional (Diagnóstico y Solución)

### Diagnóstico de lo ocurrido:
1. **Archivo PDF original trunco / corrupto de origen:**
   * De las 117 páginas del PDF original, **99 páginas (el 85%)** son un cartel repetido de Google Books (`681x112` px) que dice:
     `"You have either reached a page that is unavailable for viewing or reached your viewing limit for this book."`
   * Solo existen **18 páginas reales** en todo el archivo (páginas 1 a 20 y contraportada).
2. **Deficiencia en la división de capítulos OCR:**
   * En `clean_ocr_text_stream()`, se eliminaban líneas en blanco antes de tiempo, uniendo títulos aislados como `Introducción` con el primer párrafo del texto.
   * `_split_ocr_text_into_chapters` solo buscaba `clean == clean.upper()` o `capítulo \d+`, ignorando palabras canónicas como `Introducción`, `Prólogo`, `Parte`, etc. Todo el libro se unificaba en un solo archivo `chapter_001.xhtml` ("Capítulo 1").
   * En las páginas truncas se leía 99 veces el aviso de límite de visualización en inglés.

### Soluciones implementadas (sin perjudicar los libros normales):
* **Filtro de páginas bloqueadas / vistas previas corruptas:** Detección de patrones como `unavailable for viewing` o `viewing limit`, descartando esas páginas para no ensuciar el EPUB y advirtiendo en consola.
* **Separación estricta de párrafos en `clean_ocr_text_stream()`:** Preservación de bloques entre `\n\n`, permitiendo que títulos aislados se mantengan separados del cuerpo.
* **Detector flexible de títulos OCR (`_is_ocr_chapter_title`):** Reconocimiento de `Introducción`, `Prólogo`, `Parte \w+`, `Capítulo \w+` y patrones numéricos `\d+\.\s+[A-Z]`.
* **Pruebas:** 4/4 tests de la suite ejecutados y validados con éxito.
