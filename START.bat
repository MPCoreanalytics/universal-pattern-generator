@echo off
setlocal EnableExtensions EnableDelayedExpansion
title Universal Pattern Generator - Launcher

:: Uwaga: aktywacja trybu najwyzszej wydajnosci wymaga praw administratora
:: tylko wtedy, gdy plan trzeba bedzie dopiero utworzyc. Jesli plan juz istnieje,
:: wystarczy zwykle przelaczenie na niego.

:: Przejdz do katalogu, w ktorym znajduje sie ten plik .bat
cd /d "%~dp0"

echo ============================================================
echo   Universal Pattern Generator - 3D Interactive
echo   by Miroslaw Palucki
echo ============================================================
echo.

:: 1. Sprawdzenie Pythona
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

for /f "tokens=2" %%i in ('python --version 2^>^&1') do set PYTHON_VER=%%i
echo [OK] Python %PYTHON_VER% znaleziony.

:: 2. Sprawdzenie pip
python -m pip --version >nul 2>&1
if errorlevel 1 (
    echo [BLAD] pip nie jest dostepny.
    echo Sprobuj: python -m ensurepip --upgrade
    pause
    exit /b 1
)
echo [OK] pip jest dostepny.

:: 3. Tryb zasilania: Najwyzsza wydajnosc
echo.
echo Sprawdzam plan zasilania "Najwyzsza wydajnosc"...
set "ULTIMATE_GUID="
for /f "tokens=4" %%G in ('powercfg /list ^| findstr /i "Najwyzsza wydajnosc"') do set "ULTIMATE_GUID=%%G"
if defined ULTIMATE_GUID (
    echo [OK] Znalazlem plan: !ULTIMATE_GUID!
    powercfg /setactive !ULTIMATE_GUID! >nul 2>&1
    if errorlevel 1 (
        echo [INFO] Nie udalo sie ustawic planu automatycznie. Uruchom ten .bat jako administrator lub ustaw plan recznie.
    ) else (
        echo [OK] Plan "Najwyzsza wydajnosc" zostal ustawiony.
    )
) else (
    echo [INFO] Plan nie jest jeszcze dostepny. Probuje utworzyc kopie Ultimate Performance...
    powercfg /duplicatescheme e9a42b02-d5df-448d-aa00-03f14749eb61 >nul 2>&1
    for /f "tokens=4" %%G in ('powercfg /list ^| findstr /i "Najwyzsza wydajnosc"') do set "ULTIMATE_GUID=%%G"
    if defined ULTIMATE_GUID (
        powercfg /setactive !ULTIMATE_GUID! >nul 2>&1
        if errorlevel 1 (
            echo [INFO] Plan zostal utworzony, ale nie udalo sie go aktywowac automatycznie.
        ) else (
            echo [OK] Plan "Najwyzsza wydajnosc" zostal utworzony i aktywowany.
        )
    ) else (
        echo [INFO] Nie udalo sie utworzyc planu automatycznie. Mozesz zrobic to recznie w powercfg.cpl.
    )
)

:: 4. Instalacja bibliotek (PELNY LOG I PASKI POSTEPU)
echo.
echo Sprawdzam i instaluje wymagane biblioteki...
for %%L in (PySide6 trimesh numpy pyvista pyvistaqt vtk rtree scipy manifold3d) do (
    python -c "import %%L" >nul 2>&1
    if errorlevel 1 (
        echo.
        echo ==========================================
        echo     Instaluje %%L ...
        echo ==========================================
        :: Zmiana na python -m pip w celu ominiecia Device Guard
        python -m pip install %%L --upgrade
        if errorlevel 1 (
            echo     [OSTRZEZENIE] Nie udalo sie zainstalowac %%L
            echo     Sprobuj recznie: python -m pip install %%L
        ) else (
            echo     [OK] %%L zainstalowany
        )
    ) else (
        echo     [OK] %%L juz jest
    )
)

:: Opcjonalnie: cadquery
echo.
echo Sprawdzam biblioteke opcjonalna: cadquery (do obslugi STEP)...
python -c "import cadquery" >nul 2>&1
if errorlevel 1 (
    echo.
    echo ==========================================
    echo     [OPCJA] Instaluje cadquery...
    echo ==========================================
    :: Zmiana na python -m pip w celu ominiecia Device Guard
    python -m pip install cadquery --upgrade
    if errorlevel 1 (
        echo     [INFO] cadquery nie jest wymagany - obsluga STEP bedzie ograniczona.
    ) else (
        echo     [OK] cadquery zainstalowany
    )
) else (
    echo     [OK] cadquery juz jest
)

:: Opcjonalnie: fast_simplification (przyspiesza uproszczenie duzych siatek ze skanu w Tab 2)
echo.
echo Sprawdzam biblioteke opcjonalna: fast_simplification (szybsze upraszczanie duzych siatek)...
python -c "import fast_simplification" >nul 2>&1
if errorlevel 1 (
    echo.
    echo ==========================================
    echo     [OPCJA] Instaluje fast_simplification...
    echo ==========================================
    python -m pip install fast_simplification --upgrade
    if errorlevel 1 (
        echo     [INFO] fast_simplification nie jest wymagany - uzyty zostanie wolniejszy fallback PyVista.
    ) else (
        echo     [OK] fast_simplification zainstalowany
    )
) else (
    echo     [OK] fast_simplification juz jest
)

:: 5. Uruchomienie aplikacji
echo.
echo ============================================================
echo Uruchamiam aplikacje...
echo ============================================================
echo.

python main.py 2>error.log

if errorlevel 1 (
    echo.
    echo [BLAD] Aplikacja zakonczyla dzialanie z bledem.
    echo Sprawdz plik error.log aby poznac szczegoly.
    pause
)
