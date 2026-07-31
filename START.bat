@echo off
title Universal Pattern Generator - Launcher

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

:: 3. Instalacja bibliotek (PELNY LOG I PASKI POSTEPU)
echo.
echo Sprawdzam i instaluje wymagane biblioteki...
for %%L in (PySide6 trimesh numpy pyvista pyvistaqt vtk) do (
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

:: 4. Uruchomienie aplikacji
echo.
echo ============================================================
echo Uruchamiam aplikacje...
echo ============================================================
echo.

python pipe_perforation_app.py 2>error.log

if errorlevel 1 (
    echo.
    echo [BLAD] Aplikacja zakonczyla dzialanie z bledem.
    echo Sprawdz plik error.log aby poznac szczegoly.
    pause
)
