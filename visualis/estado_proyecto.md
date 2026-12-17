# Estado del Proyecto: Finanzas Visuales

## Descripción General y Política de Documentación

> **⚠️ IMPORTANTE:** El estado y la evolución de este proyecto se mantienen estrictamente a través de tres documentos centrales. *Cualquier cambio, nueva funcionalidad o proceso de despliegue debe actualizar obligatoriamente estos tres archivos:*
>
> 1. `caracteristicas.md` (Para funcionalidades y alcance)
> 2. `guia_acceso.md` (Para procesos de instalación y acceso)
> 3. `estado_proyecto.md` (Este documento, para el estado actual, UX y Changelog)

El proyecto **Finanzas Visuales** (v1.4.43) es una aplicación web de contabilidad personal diseñada bajo una arquitectura **"Local-First"**. Esto significa que los datos se almacenan directamente en el dispositivo del usuario utilizando IndexedDB, descartando el uso de bases de datos externas para garantizar la máxima privacidad y velocidad.

## Tecnologías Principales

- **Framework Ocupado:** Next.js 14 (App Router) con React 18
- **Estilos:** Tailwind CSS
- **Gestión de Estado:** Zustand (para el store local)
- **Base de Datos Local (IndexedDB):** Dexie.js (y `dexie-react-hooks`)
- **Iconografía:** Lucide React
- **Animaciones:** Framer Motion
- **Manejo de Fechas:** `date-fns`
- **Importación/Exportación:** `xlsx` (para manejo de Excel)
- **PWA:** Sí, utiliza `@ducanh2912/next-pwa` para instalarse como una aplicación progresiva.

## Estado Actual y Funcionalidades

- **Dashboard Principal:** Resumen global, ciclo mensual personalizable (día de inicio 1–31), visualización histórica (6m, 12m, 24m e infinito) y filtrado de contexto.
- **Transacciones Integrales:** Registro con notas, etiquetas (`#`), estado de ánimo, transacciones divididas y calculadora integrada.
- **Gestor de Wallets/Proyectos:** Soporte multi-cuenta y traspasos entre cuentas propias.
- **Seguridad y Privacidad:** Almacenamiento exclusivamente local, modo privacidad y copias de seguridad (JSON/Excel).
- **Hábitos:** Rastreador de rutinas con metas semanales, efectos visuales y recordatorios inteligentes.
- **Personalización Visual:** 10 temas artísticos (incluyendo **Futurismo Dinámico**, **Fauvismo Salvaje**, **Bauhaus Constructivista**, **Brutalismo Ácido**, **Cyberpunk Neón**, **Ukiyo-e**, **Mondrian**, **Pop Art** y **Vino Selecto**) y perfiles personalizados.
- **Diagnóstico y Logging:** Sistema local de registro de errores y eventos en `visualis.log` en la carpeta raíz del programa.

## 🗓️ Sesión 2026-12-17 — Estado al Cierre

### ✅ Completado Hoy
- **Píldora de Acceso Rápido a Presupuestos (`BudgetJumpPill`) (v1.4.43)**:
  - Creado componente `components/dashboard/BudgetJumpPill.jsx` sincronizado con el periodo personalizado y filtro de cuenta.
  - Integrado en `app/page.jsx` con indicador de cumplimiento (`%` + semáforo + restante/excedido) y scroll suave directo hacia `#budgets-section`.
- **Ciclo Mensual Personalizado / Día de Inicio del Periodo (v1.4.42)**:
  - Implementado motor de cálculo de ciclos financieros en `lib/period.js` (días 1–31, ajuste automático en meses cortos, etiquetado por el mes donde caen la mayoría de los días).
  - Persistido `monthStartDay` en IndexedDB (`db.settings`) y gestionado desde `hooks/useStore.js` con navegación segura vía `date-fns` y carga inicial en `app/ClientLayout.jsx`.
  - Actualizados todos los componentes del dashboard (`MonthSelector`, `MonthSummary`, `TransactionList`, `BudgetList`, `EmotionSummary`, `WalletSummary`) para respetar el periodo personalizado, mostrar el rango `25 nov – 24 dic` y calcular medias diarias sobre los días reales del ciclo.
  - Añadida tarjeta interactiva `BillingCycleSettings` en **Configuración > Perfil** con accesos rápidos (1, 15, 25, 28), selector 1–31, preferencia de formato del título (`Nombre del mes` vs `Rango de fechas`) y vista previa en vivo.
  - Mejorado `BudgetList.jsx`: muestra siempre las categorías con presupuesto configurado desde `0 €` gastados, ordena por porcentaje consumido y añade indicador explícito de importe restante (`Restan X €`) o excedido (`Excedido en X €`) junto a traducción de categorías.
  - Añadidas traducciones en los 5 idiomas (`es`, `en`, `gl`, `eu`, `ca`, 307 claves sincronizadas) y actualizados `VersionHelp.jsx`, `WhatsNewModal.jsx`, `caracteristicas.md`, `CHANGELOG.md` y `estado_proyecto.md`.

## 🗓️ Sesión 2026-10-15 — Estado al Cierre

### ✅ Completado Hoy
- **Sistema de Logging de Eventos y Errores en Disco (`visualis.log`) (v1.4.39)**:
  - Creado endpoint interno `/api/log` en Next.js para persistencia segura de eventos en disco mediante `fs.appendFileSync`.
  - Creado módulo `lib/logger.js` para emisión de logs con niveles (`INFO`, `WARN`, `ERROR`), timestamps ISO y metadatos.
  - Integrada captura global de excepciones (`window.onerror` y `unhandledrejection`) en `app/ClientLayout.jsx`.
  - Configurado `.gitignore` para ignorar `visualis.log` y patrones `*.log`.
  - Creado archivo inicial `visualis.log` en `C:\Users\OscarSson\Videos\GitHub\visualis\`.

## 🗓️ Sesión 2026-10-11 — Estado al Cierre

### ✅ Completado Hoy
- **Nuevas Apariencias Artísticas de Vanguardia: Futurismo Dinámico y Fauvismo Salvaje (v1.4.38)**:
  - **Sustitución de "Noche Estrellada" (`sky`) por "Futurismo Dinámico" (`futurism`)**:
    - Inspirado en la estética de la velocidad, maquinaria y fuerza de Boccioni.
    - Fondo grafito acerado (`#0b0e14`) con trama técnica de vectores dinámicos a 135°.
    - Botones principales en **Cobalto Cinético** (`#0066ff`) con destellos a cian, bordes luminiscentes, ingresos en **Cyan Láser** (`#00f0ff`) y gastos en **Rojo Supersónico** (`#ff3b30`).
  - **Sustitución de "Eclipse Dorado" (`gold`) por "Fauvismo Salvaje" (`fauvism`)**:
    - Inspirado en la fiera exaltación del color puro (Matisse, Derain).
    - Fondo ciruela volcánica (`#12040d`) con tarjetas en violeta oscuro de 14px enmarcadas en **Amarillo Cadmio Solar** puro (`#ffb703`).
    - Sombras desplazadas en **Azul Ultramar Francés** (`#2040d0`), contrastes saturados y máxima energía visual.
  - **Migración y Compatibilidad**: Redirección automática de los temas sustituidos (`sky` -> `futurism`, `gold` -> `fauvism`) y nuevo tema predeterminado del sistema.
  - **Traducciones**: Actualizados los 5 idiomas (`es`, `en`, `gl`, `eu`, `ca`).

- **Nuevas Apariencias Artísticas de Alto Impacto: Bauhaus y Brutalismo Ácido (v1.4.37)**:
  - **Sustitución de "Cielo Ártico" por "Bauhaus Constructivista" (`bauhaus`)**:
    - Inspirado en la vanguardia arquitectónica y constructivista de 1920 (Kandinsky, Walter Gropius, Bauhaus Dessau).
    - Fondo en blanco yeso crudo (`#f4f1ea`) con cuadrícula técnica milimétrica, tarjetas con bordes negros de 2.5px (`#111111`) y esquinas rectas puras con sombras sólidas desplazadas (`5px 5px 0px #111111`).
    - Botones de acción en rojo cinabrio (`#d62828`), acentos en azul cobalto (`#003049`) y amarillo primario, ingresos en verde geométrico estricto y tipografía de cartel constructivista.
  - **Sustitución de "Horizonte Ámbar" por "Brutalismo Ácido" (`brutalist`)**:
    - Inspirado en el brutalismo web contemporáneo y la estética underground industrial/acid techno.
    - Fondo en negro carbón absoluto (`#080808`), tarjetas en carbón mate (`#101010`) con bordes en verde fósforo brillante **Toxic Volt** (`#ccff00`) y sombras sólidas sin difuminar (`5px 5px 0px #ccff00`).
    - Botones en amarillo-verde neón brillante con texto negro rotundo, ingresos en verde menta fosforescente (`#00ff66`), gastos en magenta neón punzante (`#ff0055`) y máxima visibilidad de números.
  - **Compatibilidad y migración automática**: Se añadieron selectores duales en `app/globals.css` y fallbacks automáticos en `ClientLayout.jsx`, `ThemeManager.jsx` y `SystemSettings.jsx` para que usuarios previos de `light-sky` y `light-warm` migren sin fricción a `bauhaus` y `brutalist`.
  - **Internacionalización completa**: Incorporados los nombres de los temas en los 5 idiomas (`es`, `en`, `gl`, `eu`, `ca`) en `lib/i18n.js`.
- **Archivos modificados**:
  - `lib/themes.js`
  - `app/globals.css`
  - `lib/i18n.js`
  - `app/ClientLayout.jsx`
  - `components/settings/SystemSettings.jsx`
  - `components/settings/ThemeManager.jsx`
  - `components/ui/WhatsNewModal.jsx`
  - `package.json` (bump a 1.4.37)
  - `lib/version.js`
  - `caracteristicas.md`
  - `CHANGELOG.md`
  - `estado_proyecto.md`

## 🗓️ Sesión 2026-10-01 (Parte 2) — Estado al Cierre

### ✅ Completado Hoy
- **Sustitución de Tendencia por Gasto/Ingreso Diario Medio (v1.4.36)**:
  - Se reemplazó la tarjeta críptica de "Tendencia (+X%)" en el panel de métricas históricas por el cálculo diario tangible: **Gasto diario** (ej. `-34,25 € / día`), **Ingreso diario** (ej. `+72,10 € / día`) o **Balance diario** (según el tipo consultado).
  - Cálculo ponderado por los días naturales reales de cada mes analizado en la serie (`monthsData`).
- **Restauración y Sincronización Total del Sistema i18n (271 claves)**:
  - **Diagnóstico**: Al seleccionar Gallego (`gl`), la barra lateral de configuración, los menús y títulos volvían a mostrarse en castellano porque los diccionarios de idiomas autonómicos carecían de más de 230 claves estructurales y caían en el fallback español.
  - **Resolución**: Se completaron y sincronizaron al 100% las 271 claves de traducción en los 5 idiomas soportados: **Galego**, **Català**, **Euskara**, **English** y **Español**.
  - Ahora la navegación lateral de configuración, los formularios, los encabezados de gráficos, las descripciones de ayuda y los diálogos se muestran rigurosamente en el idioma elegido.
- **Archivos modificados**:
  - `lib/i18n.js`
  - `components/dashboard/MonthSummary.jsx`
  - `components/settings/VersionHelp.jsx`
  - `package.json` (bump a 1.4.36)
  - `lib/version.js`
  - `caracteristicas.md`
  - `CHANGELOG.md`
  - `estado_proyecto.md`

## 🗓️ Sesión 2026-10-01 (Parte 1) — Estado al Cierre

### ✅ Completado Hoy
- **Escalas Claras, Eje Y y Visualización Interactiva en Gráficos Históricos (v1.4.35)**:
  - **Eje Vertical Y en Euros**: Se implementó una escala de valores a la izquierda del lienzo SVG (`0 €`, valores medios y techo de escala máxima con redondeo inteligente). En el gráfico de Balance Neto (`isNet`), la escala es simétrica y bidireccional mostrando importes positivos arriba, línea de equilibrio neutra en cero y valores negativos abajo.
  - **Cabecera Contextual**: Se añadió un encabezado con icono temático, título descriptivo (*Evolución mensual de Ingresos*, *Gastos* o *Balance Neto*) y subtítulo que clarifica la unidad de medida y escala en euros.
  - **Interacción Dinámica (Hover y Touch)**: Al pasar el ratón o tocar cualquier columna mensual, se resalta la línea vertical guía, el punto correspondiente y se despliega en tiempo real en la cabecera una tarjeta con el mes consultado y su importe exacto formateado (con soporte para modo privacidad).
  - **Insignia Permanente de Récord Mensual**: Distintivo flotante (`Máx: X.XXX €`) posicionado directamente sobre la columna con el valor pico del periodo analizado, permitiendo ubicar el mes de mayor impacto a golpe de vista.
  - **Canvas Ampliado**: Se incrementó la altura útil del gráfico (`H=175`) y se añadieron márgenes laterales generosos (`padLeft=60`, `padRight=20`) para evitar solapamientos y asegurar óptima legibilidad en pantallas táctiles y de escritorio.
- **Ventana de Novedades y Configuración**:
  - Actualizado `components/ui/WhatsNewModal.jsx` para destacar la nueva evolución gráfica y escalas mensuales.
  - Bumps de versión a `1.4.35` en `package.json`, `lib/version.js`, `caracteristicas.md`, `CHANGELOG.md` y `estado_proyecto.md`.

## 🗓️ Sesión 2026-09-24 — Estado al Cierre

### ✅ Completado Hoy
- **Nuevas Apariencias Artísticas de Alto Contraste: Cyberpunk Neón y Ukiyo-e (v1.4.34)**:
  - **Sustitución de "Bosque Profundo" por "Cyberpunk Neón" (`cyberpunk`)**:
    - Estética synthwave/outrun de alto impacto. Fondo negro abisal/violeta noche (`#0c0616`), tarjetas con borde cian eléctrico (`#00f5ff`) y resplandor neón difuso.
    - Botones con gradiente láser de cian a magenta neón (`#ff007f`) con sombra fluorescente. Entradas con foco brillante y valores de ingresos/gastos en cian menta (`#00ffcc`) y magenta láser de alto contraste.
  - **Sustitución de "Oasis Esmeralda" por "Ukiyo-e (Gran Ola)" (`ukiyo-e`)**:
    - Estética de xilografía y grabado japonés (Hokusai). Fondo en papel de arroz y marfil washi cálido (`#fdfbf7`), bordes en azul índigo prusiano (`#1d3557`), textos en tinta Sumi-e de máxima legibilidad y sombras desplazadas bermellón Torii (`#e63946`).
    - Botones índigo profundo con sombra roja, ingresos en verde matcha bambú (`#1b6b47`) y gastos en carmesí Torii (`#c1121f`).
  - **Compatibilidad y migración automática**: Se añadieron selectores duales en `app/globals.css` y fallbacks en `ClientLayout.jsx`, `ThemeManager.jsx` y `SystemSettings.jsx` para que las preferencias previas de usuarios (`forest`, `light-mint`) migren automáticamente a los nuevos temas artísticos sin inconsistencias.
  - **Traducciones completas**: Soporte en los 5 diccionarios en `lib/i18n.js` (Español, Inglés, Gallego, Euskera y Catalán).
- **Corrección Integral y Activación del Tema "Eclipse Dorado" (`gold`)**:
  - **Diagnóstico**: Se revisó por qué seleccionar la apariencia "gold" no producía cambios en la interfaz. Se halló que aunque `lib/themes.js` contenía el selector con `{ id: 'gold', color: '#f59e0b' }` y el DOM recibía el atributo `data-theme="gold"`, `app/globals.css` no tenía definida ninguna regla `[data-theme='gold']`, por lo que el navegador continuaba aplicando las variables de `:root`.
  - **Paleta implementada en `app/globals.css`**: Se configuraron las variables del sistema en tonos carbón y ámbar oscuro (`--bg-800: 38 28 12`, `--bg-900: 24 16 6`, `--bg-950: 14 9 2`) y acentos dorados primarios (`--primary-300: 252 211 77`, `--primary-400: 251 191 36`, `--primary-500: 245 158 11`, `--primary-600: 217 119 6`).
  - **Internacionalización**: Se incorporaron las traducciones correspondientes para la clave `gold` en `theme_names` de todos los idiomas soportados en `lib/i18n.js` (Español, Inglés, Gallego, Euskera y Catalán).
- **Optimización de Empaquetado y Rendimiento en Next.js (`optimizePackageImports`)**:
  - Habilitada la directiva nativa `experimental.optimizePackageImports` en `next.config.js` para `lucide-react` y `date-fns`.
  - Esta optimización transforma los imports de librerías con cientos de módulos independientes para que el compilador de Next.js sólo empaquete los iconos y funciones concretas utilizadas, aligerando el peso total de los bundles en el cliente y acelerando el tiempo de carga inicial y navegación.
- **Archivos modificados**:
  - `app/globals.css`
  - `lib/i18n.js`
  - `package.json` (bump a 1.4.33)
  - `caracteristicas.md`
  - `estado_proyecto.md`

---

## 🗓️ Sesión 2026-09-23 — Estado al Cierre

### ✅ Completado Hoy
- **Soporte para Selección de Subcategorías en Transacciones Recurrentes**:
  - En **Configuración > Recurrentes** (`RecurringManager.jsx`), se incorporó un selector dinámico en dos niveles (Categoría Principal y Subcategoría opcional).
  - Al seleccionar una categoría padre (ej. *Suministros* o *Automóvil*), el segundo desplegable se activa automáticamente con sus subcategorías (*Luz*, *Agua*, *Combustible*, etc.).
  - En la lista de transacciones recurrentes, ahora se muestra la jerarquía completa (`Categoría Padre > Subcategoría`) tanto en la descripción como en los metadatos.
  - Al editar una recurrente existente vinculada a una subcategoría, el formulario precarga automáticamente ambos selectores de forma coherente.
- **Internacionalización (i18n)**:
  - Añadidas las claves `select_subcategory` y su soporte en traducciones multilingües.
- **Archivos modificados**:
  - `components/settings/RecurringManager.jsx`
  - `lib/i18n.js`
  - `package.json` (bump a 1.4.31)
  - `caracteristicas.md` y `estado_proyecto.md`

---

## 🗓️ Sesión 2026-09-16 — Estado al Cierre

### ✅ Completado Hoy
- **Asignación Integral de Iconos a Categorías (Automóvil, Electricidad, Deporte, Alquiler, Viajes, etc.)**:
  - Actualizado y ampliado el motor de inferencia semántica `guessIcon` en `lib/category-utils.js` con mapeos directos y prioritarios para:
    - **Electricidad / Luz / Suministros**: `Zap` / `Flame` / `Droplets` / `Wifi`
    - **Automóvil / Coche / Gasolina**: `Car` / `Fuel` / `ParkingSquare` / `Wrench`
    - **Deporte / Gimnasio / Fitness**: `Dumbbell` / `Trophy`
    - **Alquiler / Hipoteca / Vivienda**: `Home` / `Sun` (vacacional)
    - **Viajes / Hoteles / Vuelos**: `Plane` / `Bed` / `Compass`
  - **Catálogo de Reserva Extendido**: Ampliado el componente selector `IconSelector.jsx` con decenas de iconos organizados temáticamente para que el usuario siempre tenga opciones de reserva atractivas al crear nuevas categorías.
  - **Sugerencia Automática en Formulario**: Al crear una categoría en `CategoryManager.jsx`, al teclear el nombre el sistema sugiere automáticamente el icono pertinente si no ha sido seleccionado manualmente.
  - **Migración DB v15**: Dexie actualiza en el cliente cualquier categoría preexistente sin icono o con iconos genéricos (`Circle`/`Folder`) asignándole el icono apropiado.
- **Toggle de activación/visibilidad por etiqueta (#Tags)**:
  - En **Configuración > Etiquetas** (`TagManager.jsx`), botón de visibilidad (`Eye` / `EyeOff`) idéntico a cuentas.
  - Las etiquetas desactivadas/ocultas se visualizan atenuadas con texto tachado en configuración y no se muestran como sugerencias rápidas en el modal de transacciones.
- **Base de Datos Dexie (v14 y v15)**:
  - Migración v14 para `hidden: false` en tags.
  - Migración v15 para actualización automática de iconos de categorías.
- **Archivos modificados**:
  - `lib/category-utils.js` (motor de mapeo e inferencia de iconos ampliado)
  - `components/ui/IconSelector.jsx` (catálogo expandido de iconos de reserva)
  - `components/settings/CategoryManager.jsx` (auto-guess mejorado y catálogo ampliado)
  - `lib/db.js` (migración versión 15)
  - `package.json` (bump a 1.4.30)
  - `caracteristicas.md` y `estado_proyecto.md`

---

## 🗓️ Sesión 2026-08-15 — Estado al Cierre

### ✅ Completado Hoy
- **Calendario — pastillas de resumen mensual con cifras completas**: Las tres pastillas de arriba (Ingresos, Balance, Gastos) en `CalendarGrid` ahora usan el componente `<Money>` en lugar de `compactAmount()`. Muestran el número completo (ej: `€1.250`, `€12.300`) respetando el símbolo de divisa y el modo privacidad. El balance compacto dentro de cada celda del calendario sigue usando el formato corto (`+€1,2m`).
- **Archivos modificados**:
  - `components/calendar/CalendarGrid.jsx` (import Money + sustitución en 3 puntos del JSX)
- **Git push** exitoso a `origin/main` — commit `c29109c`.

### 🔀 Estado Git Actual
- Rama activa: `main`
- Último commit: `c29109c` — *fix(calendar): show full amounts in monthly summary pills*
- Árbol de trabajo limpio (cambios subidos a `origin/main`).

### ⏭️ Pendiente para Próxima Sesión
- Verificar deployment en Vercel (auto-deploy desde GitHub).
  - Si no se auto-desplegó: ejecutar `npx vercel login` y luego `npx vercel --prod` en terminal.
- Revisar `sugerencias.md` por si hay ideas nuevas acumuladas.

---

## 🗓️ Sesión 2026-08-07 — Estado al Cierre

### ✅ Completado Hoy
- **Fix Drag & Drop cuentas**: El reordenamiento de cuentas en `AccountManager` estaba roto porque `Reorder.Group` de framer-motion necesita estado local controlado. Se implementó un `items` local que se sincroniza con DB al soltar (`onDragEnd`), logrando fluidez real.
- **Toggle de visibilidad por cuenta**: Nuevo botón ojo (👁/🚫) junto a cada cuenta en Configuración > Cuentas. Las cuentas ocultas aparecen semitransparentes en la lista y desaparecen del dashboard, del resumen de balances y del selector de cuentas en formularios.
- **DB versión 12**: Añadido índice `hidden` a la tabla `wallets`. La migración inicializa `hidden: false` en cuentas existentes.
- **i18n**: Añadidas claves `show_account` / `hide_account` en ES y EN.
- **Archivos modificados**:
  - `components/settings/AccountManager.jsx` (drag fix + visibility toggle)
  - `lib/db.js` (version 12)
  - `lib/i18n.js` (traducciones)
  - `components/dashboard/WalletList.jsx` (filtra hidden)
  - `components/dashboard/WalletSummary.jsx` (filtra hidden del total)
  - `components/dashboard/TransactionForm.jsx` (filtra hidden del selector)
- **Git push** exitoso a `origin/main` — commit `6fcf019`.

### 🔀 Estado Git Activo (cierre sesión 2026-08-07)
- Rama activa: `main`
- Último commit: `6fcf019` — *feat: fix account drag reorder + add visibility toggle per account*
- Árbol de trabajo limpio.

---

## Modificaciones Recientes (v1.4.27)

### 1. Fix: Gráfico de Evolución Semanal de Hábitos
El bar chart de "Evolución por Semanas" en `HabitStatsModal` tenía un problema de layout: usaba `flex items-end` con `height: X%` en hijos flex, lo que no funciona porque el flex container no tiene altura explícita. Se rediseñó con:
- Contenedor con `position: relative; height: 96px` (altura fija en píxeles).
- Barras en capa `absolute inset-0 flex items-end` — crecen correctamente desde el bottom.
- Línea de meta en capa `absolute` con `bottom: X%` sobre la altura real.
- Labels de fecha en fila separada, alineados por `flex-1`.

### 2. i18n: Claves nuevas
Añadidas `goal`, `goal_met`, `goal_not_met` en diccionarios ES y EN. Eliminado texto hardcodeado en español en el componente.

---

## Modificaciones Recientes (v1.4.26)

### 1. Lectura y Accesibilidad UX
Se ha incrementado el tamaño de la fuente (`text-xs` a `text-sm`) en el selector de categorías, carteras y modo desglose del formulario de transacciones, haciendo la lectura mucho más cómoda durante el uso continuado de la app.

### 2. Corrección del Tema Pop Art
Se solucionó un problema de "cajas negras" en el tema **Pop Art** reajustando por completo `globals.css`. Los fondos ahora mapean correctamente a tonos vibrantes (blanco, cian, amarillo) y se fuerza un color de viñeta negra u oscura en previsualizadores (placeholders) asegurando contraste.

### 3. Restauración del Núcleo i18n
Se ha reconstruido el sistema de internacionalización tras una corrupción de archivos, corrigiendo errores de sintaxis y typos en el diccionario español (ej. "Botón Nuclear", "Importación").

### 2. Nuevas Apariencias Artísticas

- **Pop Art**: Estética vibrante con colores saturados y estilo cómic.

### 3. Optimización de Mensajes de Inicio

- El componente `WhatsNewModal` ha sido actualizado para informar dinámicamente sobre la versión 1.4.25, permitiendo el estreno inmediato del tema Mondrian.

### 4. Mantenimiento General

- Corrección de la duplicidad de iconos en categorías importadas.
- Ajuste de desplazamiento (scroll) en la vista de hábitos para dispositivos móviles.
- Sincronización de cierres de brackets en el motor de carga de traducciones.

## Historial de Versiones (Changelog Recopilado)

### [1.4.26] - 2026-04-06 - Mejoras Visuales (UX)
- **Mejora**: Aumento del tamaño de fuente en categorización y wallets dentro del formulario de transacción para mejorar legibilidad.
- **Fix**: Reparación de los colores base (`bg-slate-800`, `900`, `950`) en el tema **Pop Art** para eliminar cajas oscuras que ocultaban el texto.

### [1.4.25] - 2026-03-23 - Estilo Artístico y Estabilidad

- **Añadido**: Tema **Pop Art** con su correspondiente paleta de colores y traducciones.
- **Añadido**: Mensaje de bienvenida de versión 1.4.25 destacando el neoplasticismo y estilos geométricos.
- **Mejora**: Restauración completa de `lib/i18n.js` y corrección de errores tipográficos en español.
- **Mejora**: Ajuste de scroll en móvil para el Habit Tracker.
- **Mejora**: Asignación automática de iconos a categorías sin imagen tras importación.

### [1.4.10] - Recordatorios y Traspasos

- **Añadido**: Sistema de **Recordatorios de Hábitos** con notificaciones PWA.
- **Añadido**: Funcionalidad de **Traspasos entre cuentas** propia.

### [1.3.05] - Mondrian y UI Premium

- **Añadido**: Tema *Estilo Mondrian* y nuevo módulo de **Seguimiento de Hábitos** con efectos de confeti.
- **Añadido**: Componente de aviso de actualizaciones (`WhatsNewModal`).
- **Mejora**: Rediseño del panel de ayuda interna.
