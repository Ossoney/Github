"""
Catálogo centralizado de reglas de auditoría EPUB / ePubLibre.
Cada regla define código único, categoría, severidad, título, descripción
y si será reparable automáticamente en la futura fase de normalización.
"""

from dataclasses import dataclass
from typing import Dict, List

SEVERITY_CRITICAL = "CRITICO"
SEVERITY_HIGH = "ALTO"
SEVERITY_MEDIUM = "MEDIO"
SEVERITY_LOW = "BAJO"
SEVERITY_INFO = "INFO"

SEVERITY_ORDER: Dict[str, int] = {
    SEVERITY_CRITICAL: 0,
    SEVERITY_HIGH: 1,
    SEVERITY_MEDIUM: 2,
    SEVERITY_LOW: 3,
    SEVERITY_INFO: 4,
}

CATEGORY_NAMES: Dict[str, str] = {
    "ZIP": "Contenedor ZIP y Empaquetado",
    "OPF": "Paquete OPF, Manifiesto y Spine",
    "TOC": "Navegación e Índices (NCX/NAV)",
    "META": "Metadatos y Convenciones ePubLibre",
    "IMG": "Portadas e Imágenes",
    "TXT": "Contenido XHTML, Texto y Tipografía",
    "CSS": "Estilos CSS y Fuentes",
    "LIB": "Biblioteca, Nombres y Duplicados",
}


@dataclass(frozen=True)
class AuditRule:
    code: str
    category: str
    severity: str
    title: str
    description: str
    auto_fixable: bool = False


RULES_LIST: List[AuditRule] = [
    # --- A. CONTENEDOR ZIP ---
    AuditRule("ZIP-001", "ZIP", SEVERITY_CRITICAL, "Archivo ZIP corrupto o vacío",
              "El archivo tiene 0 bytes, está truncado o no puede abrirse como ZIP válido.", False),
    AuditRule("ZIP-002", "ZIP", SEVERITY_CRITICAL, "Formato disfrazado (falso EPUB)",
              "El archivo tiene extensión .epub pero su cabecera corresponde a otro formato (PDF, RAR, MOBI, HTML).", False),
    AuditRule("ZIP-003", "ZIP", SEVERITY_HIGH, "Archivo mimetype ausente o contenido inválido",
              "Falta 'mimetype' o su contenido no es exactamente 'application/epub+zip'.", True),
    AuditRule("ZIP-004", "ZIP", SEVERITY_MEDIUM, "Archivo mimetype mal empaquetado",
              "'mimetype' no es la primera entrada del ZIP o está comprimido (DEFLATED en vez de STORED).", True),
    AuditRule("ZIP-005", "ZIP", SEVERITY_CRITICAL, "META-INF/container.xml ausente o inválido",
              "Falta container.xml, tiene XML roto o no apunta a un archivo .opf existente.", True),
    AuditRule("ZIP-006", "ZIP", SEVERITY_CRITICAL, "Archivo protegido con DRM / cifrado",
              "META-INF/encryption.xml cifra contenido real del libro (Adobe ADEPT / FairPlay).", False),
    AuditRule("ZIP-007", "ZIP", SEVERITY_HIGH, "Rutas internas inválidas en el ZIP",
              "Contiene barras invertidas de Windows (\\), rutas absolutas o navegación relativa (../).", True),
    AuditRule("ZIP-008", "ZIP", SEVERITY_MEDIUM, "Entradas duplicadas dentro del ZIP",
              "Dos o más entradas comparten exactamente el mismo nombre interno en el ZIP.", True),
    AuditRule("ZIP-009", "ZIP", SEVERITY_LOW, "Basura de sistema operativo o editor",
              "Contiene archivos residuales (__MACOSX, .DS_Store, Thumbs.db, iTunesMetadata.plist, calibre_bookmarks).", True),
    AuditRule("ZIP-010", "ZIP", SEVERITY_HIGH, "Compresión ZIP incompatible",
              "Usa métodos de compresión distintos de STORED/DEFLATED incompatibles con lectores estándar.", True),

    # --- B. PAQUETE OPF ---
    AuditRule("OPF-001", "OPF", SEVERITY_CRITICAL, "Archivo OPF mal formado (error XML)",
              "El archivo .opf no puede parsearse como XML válido (BOM corrupto, etiquetas o entidades rotas).", True),
    AuditRule("OPF-002", "OPF", SEVERITY_MEDIUM, "Incoherencia de versión EPUB 2 vs EPUB 3",
              "Mezcla atributos/estructuras de EPUB 3 en un paquete 2.0 o falta dcterms:modified/nav en EPUB 3.", True),
    AuditRule("OPF-003", "OPF", SEVERITY_HIGH, "Ítems del manifest faltantes en el ZIP",
              "El manifest declara recursos cuyo href no existe en el ZIP (o falla por mayúsculas/minúsculas).", False),
    AuditRule("OPF-004", "OPF", SEVERITY_LOW, "Archivos huérfanos en el ZIP",
              "Hay archivos de contenido/recursos en el ZIP no declarados en <manifest>.", True),
    AuditRule("OPF-005", "OPF", SEVERITY_CRITICAL, "Spine vacío o con referencias rotas",
              "El <spine> está vacío o algún <itemref> apunta a un ID inexistente o no-XHTML.", False),
    AuditRule("OPF-006", "OPF", SEVERITY_MEDIUM, "Capítulos XHTML fuera del spine",
              "Existen documentos XHTML declarados en el manifest que nunca aparecen en el orden de lectura.", False),
    AuditRule("OPF-007", "OPF", SEVERITY_MEDIUM, "media-type (MIME) incorrecto o incoherente",
              "El media-type declarado en el manifest no coincide con la extensión o contenido real.", True),
    AuditRule("OPF-008", "OPF", SEVERITY_MEDIUM, "unique-identifier roto o ausente",
              "El atributo unique-identifier del <package> no apunta a ningún <dc:identifier id='...'>.", True),
    AuditRule("OPF-009", "OPF", SEVERITY_MEDIUM, "IDs duplicados o inválidos en manifest",
              "Hay IDs repetidos o sintácticamente inválidos en XML dentro del manifest.", True),
    AuditRule("OPF-010", "OPF", SEVERITY_LOW, "Referencias rotas en <guide>",
              "La sección <guide> apunta a documentos que no existen en el paquete.", True),
    AuditRule("OPF-011", "OPF", SEVERITY_INFO, "EPUB de maquetación fija (pre-paginated)",
              "Declara rendition:layout=pre-paginated; no debe dividirse ni reformatearse como texto fluido.", False),
    AuditRule("OPF-012", "OPF", SEVERITY_MEDIUM, "Posible orden alfabético roto en <spine>",
              "Los archivos numerados del spine parecen ordenados alfabéticamente (ej. cap1, cap10, cap2).", False),

    # --- C. NAVEGACIÓN / TOC ---
    AuditRule("TOC-001", "TOC", SEVERITY_HIGH, "Sin tabla de contenidos (NCX/NAV)",
              "El libro carece de toc.ncx (EPUB 2) o documento de navegación properties='nav' (EPUB 3).", True),
    AuditRule("TOC-002", "TOC", SEVERITY_MEDIUM, "Desajuste dtb:uid entre NCX y OPF",
              "El metadato dtb:uid del toc.ncx difiere del unique-identifier del OPF.", True),
    AuditRule("TOC-003", "TOC", SEVERITY_HIGH, "Enlaces o anclas rotas en el índice",
              "Entradas del NCX/NAV apuntan a archivos o fragmentos #id inexistentes.", True),
    AuditRule("TOC-004", "TOC", SEVERITY_LOW, "Índice vacío, mínimo o con títulos genéricos",
              "El índice tiene <=1 entrada o contiene nombres técnicos (Section0001, index_split, Sin título).", False),
    AuditRule("TOC-005", "TOC", SEVERITY_LOW, "Atributo playOrder roto o duplicado en NCX",
              "Los valores playOrder faltan, se repiten o no son secuenciales.", True),
    AuditRule("TOC-006", "TOC", SEVERITY_LOW, "Desincronización entre NCX y NAV",
              "En EPUB 3 con ambos índices, NCX y NAV difieren notablemente en entradas o destinos.", True),

    # --- D. METADATOS Y CONVENCIONES EPUBLIBRE ---
    AuditRule("META-001", "META", SEVERITY_HIGH, "Título (dc:title) ausente o basura",
              "Falta dc:title o contiene un placeholder (Unknown, Sin título, Microsoft Word, extensión de archivo).", False),
    AuditRule("META-002", "META", SEVERITY_HIGH, "Autor (dc:creator) ausente o basura",
              "Falta dc:creator o tiene valores genéricos (Desconocido, Unknown, Admin, Calibre).", False),
    AuditRule("META-003", "META", SEVERITY_MEDIUM, "Autoría colectiva sin unificar",
              "Usa variantes como 'AA. VV.', 'Varios autores', 'Antología', 'VV.AA' en vez de la forma canónica.", True),
    AuditRule("META-004", "META", SEVERITY_INFO, "Múltiples autores / coautores",
              "Contiene varios <dc:creator> o coautores concatenados (&, ;): requiere tratamiento especial al renombrar.", False),
    AuditRule("META-005", "META", SEVERITY_LOW, "Desajuste entre dc:creator y opf:file-as",
              "Falta opf:file-as o es incoherente con el autor principal declarado.", True),
    AuditRule("META-006", "META", SEVERITY_MEDIUM, "Idioma (dc:language) ausente o no estándar",
              "Falta dc:language o no sigue ISO 639 (ej. 'Español', 'und', 'xx').", True),
    AuditRule("META-007", "META", SEVERITY_HIGH, "Contradicción entre dc:language e idioma real del texto",
              "El idioma declarado en el OPF no coincide con el idioma detectado en el texto del libro.", True),
    AuditRule("META-008", "META", SEVERITY_LOW, "Saga incrustada en título sin metadato de serie",
              "El título o nombre de archivo incluye [Saga NN] pero el OPF carece de calibre:series / belongs-to-collection.", True),
    AuditRule("META-009", "META", SEVERITY_LOW, "Sinopsis (dc:description) ausente o sucia",
              "Falta dc:description, contiene HTML roto, mojibake o spam editorial.", True),
    AuditRule("META-010", "META", SEVERITY_LOW, "Géneros (dc:subject) ausentes o sin normalizar",
              "Falta dc:subject, vienen todos en una cadena separada por comas/barras o en inglés (afecta a EPUBbiblio).", True),
    AuditRule("META-011", "META", SEVERITY_LOW, "Fecha (dc:date) con formato inválido",
              "dc:date no sigue ISO-8601 o usa fecha ficticia de Calibre (0101-01-01).", True),
    AuditRule("META-012", "META", SEVERITY_LOW, "ISBN con dígito de control inválido",
              "El dc:identifier de tipo ISBN no pasa la validación de checksum ISBN-10/ISBN-13.", False),
    AuditRule("META-013", "META", SEVERITY_LOW, "Metadatos contaminados con spam/publicidad",
              "dc:publisher, dc:rights o dc:description contienen marcas de portales externos o spam.", True),
    AuditRule("META-014", "META", SEVERITY_MEDIUM, "Desajuste entre nombre de archivo y metadatos OPF",
              "El autor o título del nombre de archivo en disco contradice lo declarado en el OPF.", False),
    AuditRule("META-015", "META", SEVERITY_LOW, "Título o autor en TODO MAYÚSCULAS o minúsculas",
              "dc:title o dc:creator está escrito íntegramente en mayúsculas o minúsculas.", True),

    # --- E. PORTADAS E IMÁGENES ---
    AuditRule("IMG-001", "IMG", SEVERITY_MEDIUM, "Portada ausente o mal declarada en OPF",
              "No se identifica portada válida en OPF (<meta name='cover'> / cover-image) o apunta a un recurso roto.", True),
    AuditRule("IMG-002", "IMG", SEVERITY_LOW, "Posible portada duplicada al inicio",
              "La imagen de portada aparece repetida en las dos primeras páginas del spine.", True),
    AuditRule("IMG-003", "IMG", SEVERITY_MEDIUM, "Portada de baja resolución, vacía o sólida",
              "La portada mide menos del ancho mínimo configurado o es una imagen lisa (blanca/negra/transparente).", False),
    AuditRule("IMG-004", "IMG", SEVERITY_MEDIUM, "SVG de portada con viewBox o xlink incorrecto",
              "El wrapper SVG de cubierta tiene viewBox distinto a las dimensiones reales de la imagen o falta xmlns:xlink.", True),
    AuditRule("IMG-005", "IMG", SEVERITY_HIGH, "Imagen en espacio de color CMYK",
              "Una o más imágenes usan CMYK en lugar de sRGB/grises (causa cuadros negros o cuelgues en e-readers).", True),
    AuditRule("IMG-006", "IMG", SEVERITY_HIGH, "Imagen corrupta o ilegible",
              "Una o más imágenes del libro no pueden decodificarse correctamente.", False),
    AuditRule("IMG-007", "IMG", SEVERITY_MEDIUM, "Imagen con extensión engañosa",
              "El formato real de la imagen (magic bytes) no coincide con su extensión (ej. PNG/WebP guardado como .jpg).", True),
    AuditRule("IMG-008", "IMG", SEVERITY_LOW, "Imágenes sobredimensionadas o sólidas/vacías",
              "Contiene imágenes >2000px o >1.5MB optimizables, o imágenes interiores lisas en blanco/negro.", True),
    AuditRule("IMG-009", "IMG", SEVERITY_HIGH, "Referencias a imágenes rotas o externas",
              "Etiquetas <img>/<image> apuntan a archivos inexistentes en el ZIP o a URLs remotas http(s)://.", False),
    AuditRule("IMG-010", "IMG", SEVERITY_LOW, "Portada con relación de aspecto anómala",
              "La portada es apaisada (ancho > alto) o desproporcionada respecto al estándar editorial.", False),

    # --- F. CONTENIDO XHTML, TEXTO Y TIPOGRAFÍA ---
    AuditRule("TXT-001", "TXT", SEVERITY_HIGH, "Documento XHTML mal formado",
              "Uno o más capítulos contienen errores de sintaxis XML (etiquetas sin cerrar, & sin escapar, etc.).", True),
    AuditRule("TXT-002", "TXT", SEVERITY_MEDIUM, "Entidades HTML4 nombradas sin DTD en EPUB 3",
              "Usa &nbsp;, &mdash;, &laquo;, etc. en EPUB 3 sin DTD declarada (falla en parsers XML estrictos).", True),
    AuditRule("TXT-003", "TXT", SEVERITY_HIGH, "Mojibake, codificación corrupta o caracteres de reemplazo",
              "Detectada doble codificación UTF-8 (Ã³, Â¿, â€”), carácter U+FFFD, BOM interno o caracteres de control ilegales.", True),
    AuditRule("TXT-004", "TXT", SEVERITY_MEDIUM, "Capítulos XHTML gigantes (>300 KB)",
              "Uno o más archivos XHTML superan el límite seguro para e-readers (riesgo de cuelgue en Xteink/ADE).", True),
    AuditRule("TXT-005", "TXT", SEVERITY_LOW, "Páginas vacías o solo imagen sólida",
              "Documentos en el spine sin texto visible ni imágenes útiles.", True),
    AuditRule("TXT-006", "TXT", SEVERITY_MEDIUM, "Posibles artefactos de conversión PDF/OCR",
              "Indicios de palabras partidas con guion, párrafos cortados por salto de línea o texto sin tildes en español.", False),
    AuditRule("TXT-007", "TXT", SEVERITY_HIGH, "Libro truncado, vacío o muestra promocional",
              "El volumen total de texto es anomalamente bajo (<300 palabras) o contiene avisos de vista previa/muestra.", False),
    AuditRule("TXT-008", "TXT", SEVERITY_MEDIUM, "Enlaces internos o notas al pie rotas",
              "Enlaces <a href> internos que apuntan a archivos o fragmentos #id inexistentes.", False),
    AuditRule("TXT-009", "TXT", SEVERITY_HIGH, "Contenido activo o recursos remotos prohibidos",
              "Contiene <script>, <iframe>, <object> o recursos externos http(s):// en src/@import.", True),
    AuditRule("TXT-010", "TXT", SEVERITY_LOW, "Plantilla ePubLibre incompleta o spam inyectado",
              "Detectados placeholders sin rellenar o textos promocionales de webs de descarga ajenas.", True),
    AuditRule("TXT-011", "TXT", SEVERITY_MEDIUM, "Capítulos duplicados dentro del mismo EPUB",
              "Dos o más documentos del spine contienen exactamente el mismo texto.", True),
    AuditRule("TXT-012", "TXT", SEVERITY_INFO, "EPUB solo de imágenes (cómic o PDF escaneado)",
              "Contiene muchas imágenes y texto mínimo; candidato a ComicReducer o OCR en lugar de texto fluido.", False),
    AuditRule("TXT-013", "TXT", SEVERITY_LOW, "Párrafos muro de texto o diálogos con guion corto",
              "Párrafos >6.000 caracteres sin saltos o diálogos iniciados con '-' en vez de raya '—'.", False),

    # --- G. ESTILOS CSS Y FUENTES ---
    AuditRule("CSS-001", "CSS", SEVERITY_MEDIUM, "Hoja CSS referenciada inexistente",
              "Un XHTML enlaza a un archivo .css que no existe en el ZIP (o falla por mayúsculas/minúsculas).", True),
    AuditRule("CSS-002", "CSS", SEVERITY_LOW, "CSS problemático para lectura / Modo Oscuro",
              "Usa color/background fijos, tamaños en px/pt o position:fixed/absolute que degradan e-readers.", True),
    AuditRule("CSS-003", "CSS", SEVERITY_INFO, "Bloat de estilos Calibre/Word",
              "Acumulación excesiva de clases calibreXX / MsoNormal o estilos inline repetitivos.", True),
    AuditRule("CSS-004", "CSS", SEVERITY_MEDIUM, "Fuente declarada en @font-face inexistente",
              "El CSS referencia un archivo de fuente que no está presente en el ZIP.", True),
    AuditRule("CSS-005", "CSS", SEVERITY_LOW, "Fuentes embebidas sin usar (huérfanas)",
              "Hay archivos .ttf/.otf/.woff en el ZIP no referenciados desde ninguna hoja CSS.", True),
    AuditRule("CSS-006", "CSS", SEVERITY_HIGH, "Ofuscación de fuentes incoherente",
              "META-INF/encryption.xml declara fuentes ofuscadas que faltan o el OPF carece de unique-identifier válido.", False),

    # --- H. BIBLIOTECA, NOMBRES Y DUPLICADOS ---
    AuditRule("LIB-001", "LIB", SEVERITY_LOW, "Nombre de archivo fuera del estándar",
              "No sigue el patrón canónico 'Apellido, Nombre - Título.epub' o 'VV.AA. - Título.epub'.", True),
    AuditRule("LIB-002", "LIB", SEVERITY_MEDIUM, "Nombre de archivo invertido (Título - Autor)",
              "El orden en el nombre de archivo parece estar invertido respecto al estándar Autor - Título.", True),
    AuditRule("LIB-003", "LIB", SEVERITY_LOW, "Defectos tipográficos en nombre de archivo",
              "Signos huérfanos en Windows ('¿' sin '?', '¡' sin '!'), etiquetas duplicadas o dobles espacios.", True),
    AuditRule("LIB-004", "LIB", SEVERITY_INFO, "Nombre de archivo sin tildes/ñ (ASCII) frente a OPF",
              "Nombre estilo ePubLibre sin diacríticos ('espanola', 'annos') mientras el OPF sí tiene tildes/ñ.", True),
    AuditRule("LIB-005", "LIB", SEVERITY_HIGH, "Ruta de archivo demasiado larga para Windows",
              "La ruta completa supera 255 caracteres (riesgo de errores de copia/renombrado en Windows).", True),
    AuditRule("LIB-006", "LIB", SEVERITY_INFO, "Etiqueta de idioma extranjero en nombre de archivo",
              "Contiene etiqueta de idioma como [EN], [FR], [CA], [GL], etc.", True),
    AuditRule("LIB-007", "LIB", SEVERITY_MEDIUM, "Duplicado binario exacto (SHA-256)",
              "Dos o más archivos en la biblioteca son idénticos byte a byte.", True),
    AuditRule("LIB-008", "LIB", SEVERITY_MEDIUM, "Duplicado de obra o múltiples revisiones ePubLibre",
              "Mismo ID ePubLibre [NNNNN] con distintas revisiones (r1.0 vs r1.4) o misma obra duplicada/invertida.", True),
    AuditRule("LIB-009", "LIB", SEVERITY_MEDIUM, "Duplicado por huella de contenido real (texto)",
              "Dos libros tienen el mismo texto interior aunque difieran en nombre de archivo y metadatos OPF.", False),
    AuditRule("LIB-010", "LIB", SEVERITY_LOW, "Variante de autor o etiqueta editorial basura",
              "El autor aparece con varias grafías/tildes/iniciales en el catálogo o el nombre incluye etiquetas basura como (Spanish Edition) o [FondoCulturaEconómica].", True),
]

RULES_BY_CODE: Dict[str, AuditRule] = {r.code: r for r in RULES_LIST}
