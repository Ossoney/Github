# xteink_biblio_opds

Biblioteca **OPDS 1.2** ligera, privada y con búsqueda **OpenSearch**, pensada para lectores **Xteink (X3 / X4 / X4 Pro + CrossPoint)** y alojada gratis en **Cloudflare Pages + Functions** (sin tarjeta y sin meter los EPUBs en Git).

## Estructura

- `config.json` — Carpeta fuente (`C:\Users\PORTATIL\Videos\CI&FI to Xteink`), nombre del catálogo, paginación (25 libros/página) y ajuste de portadas.
- `build_catalog.py` — Escanea los EPUBs sin tocar los originales, normaliza autores/títulos/colecciones, genera mini-portadas JPEG ligeras y construye `dist/`.
- `functions/[[path]].js` — Cloudflare Pages Function que sirve OPDS 1.2, OpenSearch (`/opds/search?q=...`) y protege **todo** (`/opds`, `/books/*`, `/covers/*`) con **HTTP Basic Auth**.
- `local_server.py` — Servidor OPDS local en Python con las mismas rutas para probar en tu Wi-Fi antes de desplegar.

---

## 1. Generar el catálogo (`dist/`)

```powershell
python build_catalog.py
```

Cada vez que añadas o quites libros de `C:\Users\PORTATIL\Videos\CI&FI to Xteink`, vuelve a ejecutar `python build_catalog.py`.

---

## 2. Probar en local desde tu Xteink (Wi-Fi de casa)

```powershell
python local_server.py --port 8080 --user miusuario --password miclave
```

En CrossPoint (Xteink), añade la URL que muestra la consola (por ejemplo `http://192.168.1.XX:8080/opds`) con ese usuario y contraseña.

---

## 3. Desplegar en Cloudflare Pages + Functions (gratis, 24/7)

### Requisito único: Node.js (para `wrangler`)
Instala Node.js LTS desde [nodejs.org](https://nodejs.org/) (si aún no lo tienes en este PC) y abre una terminal nueva en esta carpeta.

### Paso A — Iniciar sesión y crear/desplegar el proyecto
```powershell
npx wrangler login
npx wrangler pages deploy dist --project-name xteink-biblio-opds
```

`wrangler` detectará automáticamente la carpeta `functions/` junto a `dist/` y subirá tanto la Function OPDS como los EPUBs y portadas (en futuras subidas solo sube archivos nuevos/cambiados).

### Paso B — Activar contraseña privada (HTTP Basic Auth)
1. Entra en [dash.cloudflare.com](https://dash.cloudflare.com/) → **Workers & Pages** → **`xteink-biblio-opds`**.
2. Ve a **Settings → Environment variables** (en **Production**).
3. Añade dos variables (marca **Encrypt**):
   - `OPDS_USER` = tu usuario
   - `OPDS_PASS` = tu contraseña
4. Vuelve a ejecutar `npx wrangler pages deploy dist --project-name xteink-biblio-opds` (o haz *Retry deployment*) para aplicar las variables.

### Paso C — Configurar en el Xteink (CrossPoint)
- **URL OPDS:** `https://xteink-biblio-opds.pages.dev/opds`
- **Usuario / Contraseña:** los mismos de `OPDS_USER` y `OPDS_PASS`.

Listo: tendrás navegación por **Todos (A-Z)**, **Autor (A-Z)**, **Colecciones y Sagas**, **Géneros**, **Recientes** y **Búsqueda en tiempo real** desde cualquier Wi-Fi con el PC apagado.
