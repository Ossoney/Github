# xteink_biblio_opds

Biblioteca **OPDS 1.2** privada para **Xteink (X3 / X4 / X4 Pro + CrossPoint)** alojada en **Cloudflare Pages + Functions**.

Replica **exactamente la estructura de carpetas** de `C:\Users\PORTATIL\Videos\CI&FI to Xteink`, sin añadir categorías ni divisiones artificiales, conservando además la búsqueda OpenSearch y la protección mediante HTTP Basic Auth.

## Actualizar y desplegar cuando cambies la biblioteca

Haz doble clic en **`actualizar_y_desplegar.bat`** (o ejecuta desde PowerShell):

```powershell
python build_catalog.py
wrangler pages deploy dist --project-name xteink-biblio-opds --branch main --commit-dirty=true
```

Cloudflare solo sube los archivos nuevos o modificados.

## Acceso en tu Xteink (CrossPoint)

- **URL OPDS:** `https://xteink-biblio-opds.pages.dev/opds`
- **Protección:** HTTP Basic Auth (`OPDS_USER` y `OPDS_PASS` en Cloudflare Pages).

## Probar en local (Wi-Fi de casa)

```powershell
python local_server.py --port 8080 --user ossoney --password 1234
```
