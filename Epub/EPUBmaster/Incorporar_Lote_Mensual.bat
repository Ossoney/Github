@echo off
chcp 65001 >nul
title EPUB Master Suite - Incorporar Lote Mensual

REM ====================================================================
REM  CONFIGURACION DE RUTAS (edita estas dos lineas si cambian)
REM ====================================================================
set "SOURCE_DIR=C:\Users\PORTATIL\Videos\Nuevos_Epubs"
set "TARGET_DIR=C:\Users\PORTATIL\Videos\Epublibre"
set "SCRIPT_DIR=%~dp0"

if not exist "%SOURCE_DIR%" (
    mkdir "%SOURCE_DIR%"
    echo.
    echo [INFO] Se ha creado la carpeta de entrada:
    echo        %SOURCE_DIR%
    echo.
    echo Copia ahi los nuevos archivos EPUB del mes y vuelve a ejecutar este lanzador.
    echo.
    pause
    exit /b 0
)

echo.
echo ====================================================================
echo   EPUB MASTER SUITE - INCORPORACION AUTOMATICA DE LOTE NUEVO
echo ====================================================================
echo   Origen  (nuevos)    : %SOURCE_DIR%
echo   Destino (biblioteca): %TARGET_DIR%
echo ====================================================================
echo.

python -u "%SCRIPT_DIR%EPUBMaster.py" --action import --source "%SOURCE_DIR%" --folder "%TARGET_DIR%" --no-backup

echo.
echo Proceso finalizado. Pulsa cualquier tecla para cerrar...
pause >nul
