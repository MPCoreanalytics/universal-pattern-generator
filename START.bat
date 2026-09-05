@echo off
setlocal EnableExtensions EnableDelayedExpansion
title Universal Pattern Generator - Launcher

:: Przejdz do katalogu, w ktorym znajduje sie ten plik .bat
cd /d "%~dp0"

set "CACHE=.start_cache.txt"
set "FORCE_CHECK=0"
if /i "%~1"=="--reinstall" set "FORCE_CHECK=1"

echo ============================================================
echo   Universal Pattern Generator - 3D Interactive
echo   by Miroslaw Palucki
echo ============================================================
echo.

:: 1. Szybkie sprawdzenie Pythona (obowiazkowe, tanie)
python --version >nul 2>&1
if errorlevel 1 (
    echo [BLAD] Python nie jest zainstalowany lub nie jest w PATH.
    echo.
    echo Sposob naprawy:
    echo   1. Pobierz Python z https://www.python.org/downloads/
    echo   2. Podczas instalacji ZAZNACZ "Add Python to PATH"
    echo   3. Po instalacji uruchom ponownie ten skrypt.
    echo.
    pause
    exit /b 1
)

:: 2. Odczyt cache: jesli wszystkie biblioteki byly OK, pomin sprawdzanie
if "%FORCE_CHECK%"=="1" goto :check_libs
if not exist "%CACHE%" goto :check_libs
set "CACHED_PY="
for /f "usebackq delims=" %%i in ("%CACHE%") do set "CACHED_PY=%%i"
set "CUR_PY="
for /f "tokens=2" %%i in ('python --version 2^>^&1') do set "CUR_PY=%%i"
if "%CUR_PY%"=="%CACHED_PY%" goto :launch
echo [INFO] Zmienila sie wersja Pythona (%CACHED_PY% -^> %CUR_PY%) - sprawdzam biblioteki...

:check_libs
:: Jedno polecenie Pythona sprawdza WSZYSTKIE biblioteki naraz (szybkie)
python -c "import PySide6,trimesh,numpy,pyvista,pyvistaqt,vtk,rtree,scipy,manifold3d,cadquery,fast_simplification" >nul 2>&1
if errorlevel 1 (
    echo.
    echo [INFO] Brakujace biblioteki - pelna weryfikacja i instalacja...
    echo.
    for %%L in (PySide6 trimesh numpy pyvista pyvistaqt vtk rtree scipy manifold3d cadquery fast_simplification) do (
        python -c "import %%L" >nul 2>&1
        if errorlevel 1 (
            echo     Instaluje %%L ...
            python -m pip install %%L --upgrade
            if errorlevel 1 (
                echo     [OSTRZEZENIE] Nie udalo sie zainstalowac %%L
            ) else (
                echo     [OK] %%L zainstalowany
            )
        )
    )
    :: Zapisz cache tylko gdy wszystko sie udalo
    python -c "import PySide6,trimesh,numpy,pyvista,pyvistaqt,vtk,rtree,scipy,manifold3d,cadquery,fast_simplification" >nul 2>&1
    if not errorlevel 1 (
        for /f "tokens=2" %%i in ('python --version 2^>^&1') do > "%CACHE%" echo %%i
        echo [OK] Wszystkie biblioteki gotowe - przy nastepnym starcie pomine sprawdzanie.
    )
) else (
    :: Zapisz cache (mogloby nie istniec mimo, ze biblioteki sa)
    if not exist "%CACHE%" (
        for /f "tokens=2" %%i in ('python --version 2^>^&1') do > "%CACHE%" echo %%i
    )
)

:: 3. Tryb zasilania: Najwyzsza wydajnosc (tylko gdy nieaktywny)
powercfg /getactivescheme | findstr /i "e9a42b02" >nul 2>&1
if errorlevel 1 (
    set "ULTIMATE_GUID="
    for /f "tokens=4" %%G in ('powercfg /list ^| findstr /i "Najwyzsza wydajnosc"') do set "ULTIMATE_GUID=%%G"
    if defined ULTIMATE_GUID (
        powercfg /setactive !ULTIMATE_GUID! >nul 2>&1
        if errorlevel 1 (
            echo [INFO] Nie udalo sie ustawic planu "Najwyzsza wydajnosc" automatycznie.
        )
    )
)

:launch
echo.
echo Uruchamiam aplikacje...
echo.

python main.py 2>error.log

if errorlevel 1 (
    echo.
    echo [BLAD] Aplikacja zakonczyla dzialanie z bledem.
    echo Sprawdz plik error.log aby poznac szczegoly.
    echo.
    echo Jesli blad dotyczy brakujacej biblioteki, uruchom:  START.bat --reinstall
    pause
)
