@echo off
cd /d "%~dp0"
set "PATH=%LOCALAPPDATA%\Programs\nodejs;%PATH%"

echo ============================================================
echo   1/2 - Generando catalogo OPDS desde CI^&FI to Xteink...
echo ============================================================
python build_catalog.py
if errorlevel 1 (
    echo [ERROR] Fallo build_catalog.py
    pause
    exit /b 1
)

echo.
echo ============================================================
echo   2/2 - Desplegando en Cloudflare Pages...
echo ============================================================
call wrangler pages deploy dist --project-name xteink-biblio-opds --branch main --commit-dirty=true
if errorlevel 1 (
    echo [ERROR] Fallo el despliegue en Cloudflare Pages
    pause
    exit /b 1
)

echo.
echo Listo! Tu biblioteca OPDS esta actualizada en https://xteink-biblio-opds.pages.dev/opds
pause
