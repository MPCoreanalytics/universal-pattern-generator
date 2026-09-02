# Universal Pattern Generator – 3D Interactive Edition

Narzędzie do generowania perforacji na **rurach** (Tab 1 – Pipe Mode) oraz na **dowolnych bryłach 3D** (Tab 2 – Any Model Perforation) — wazony, lampy, naczynia, modele ze skanera 3D i inne kształty obrotowe lub asymetryczne.

Stemple (otwory) rozmieszczone są wzdłuż **spirali parametrycznej** nawijanej bezpośrednio na powierzchnię bryły. Program posiada zintegrowane środowisko 3D oparte na PyVista.

Repozytorium: https://github.com/MPCoreanalytics/universal-pattern-generator

---

## Możliwości

### Wspólne dla obu trybów
- Zintegrowany widok 3D (PyVista/VTK) — panel sterowania po lewej, viewport po prawej
- Operacja Boolean (wycięcie lub dodanie stempli) oparta na `manifold3d`
- Zapis i wczytywanie projektu do pliku JSON
- Eksport wyniku do STL / OBJ
- Wireframe on/off, przezroczystość, centrowanie kamery
- Dark mode UI

### Tab 1 – Pipe Perforation
- Parametryczna rura (średnica zewnętrzna, grubość ścianki, długość)
- Dwa niezależne stemple (osobna pozycja, wspólny szyk)
- Szyk spiralny: skok, liczba rzędów, liczba stempli na rząd, przesunięcie kątowe między rzędami
- Pozycjonowanie stempla myszką (widget 3D) lub liczbowo (mm / stopnie)

### Tab 2 – Any Model Perforation
- Wczytanie dowolnej bryły STL / OBJ / PLY / STEP
- **Spirala parametryczna dopasowana do zmiennej średnicy** — próbkowanie proporcjonalne do długości łuku spirali, nie tylko do wysokości Z. Dzięki temu odstępy między stemplami są równomierne zarówno na grubej podstawie jak i na wąskiej szyjce
- Rzutowanie punktów spirali na powierzchnię bryły (raycasting z osi obiektu → normalna z trafionego trójkąta, fallback: `nearest.on_surface`)
- **Orientacja stempla zachowuje pion** względem globalnej osi Z — stempel nie "kręci się" gdy normalna zmienia kierunek wzdłuż spirali
- Opcja odwrócenia normalnej (górą / dołem do powierzchni) bez podwójnego negowania
- Uśrednianie kierunku normalnej w zadanym promieniu (mm) — łagodzi orientację na nierównych powierzchniach
- Skalowanie stempla w zależności od lokalnego promienia bryły (min/max)
- Zasięg wzorca: dół/góra (mm) lub wysokość — liczony od faktycznej podstawy bryły
- Auto-wyrównanie osi przez oriented bounding box (`trimesh.bounds.oriented_bounds`) — działa nawet dla modeli zapisanych "pod skosem"
- Ręczna korekta szyku: lista stempli z możliwością usunięcia pojedynczych pozycji
- Boolean w wątku roboczym — UI pozostaje responsywne podczas obliczeń

### Logowanie
- Logi zapisywane do pliku `app.log` (rotacja: max 2 MB, 3 kopie zapasowe, UTF-8)
- Poziom DEBUG do pliku, WARNING i wyżej na stderr
- Każde wywołanie `log()` w UI jest równolegle zapisywane do pliku
- Błędy Boolean, wczytywania siatek i segmentacji zapisywane z pełnym traceback

---

## Struktura plików

```
main.py                          # Punkt wejścia, okno główne, wspólny plotter/log
pipe_mode.py                     # Tab 1: silnik rury + panel UI
universal_pattern_generator.py   # Tab 2: silnik dowolnej bryły + panel UI
shared_core.py                   # Wspólny silnik Boolean, komponenty UI, stałe
app_logger.py                    # Centralne logowanie (RotatingFileHandler)
START.bat                        # Launcher: sprawdza Python, instaluje zależności, uruchamia
examples/                        # Przykładowe modele do testów
  LAMPA.stl                      # Model lampy (bryła testowa Tab 2)
  Stempel.stl                    # Przykładowy stempel
  stempel wulkan andrzeja.json   # Przykładowe ustawienia stempla
tests/                           # Testy jednostkowe (pytest)
```

---

## Wymagania

- **Python 3.8+**

Biblioteki instalowane automatycznie przez `START.bat`:

| Pakiet | Rola |
|---|---|
| `PySide6` | GUI |
| `pyvista`, `pyvistaqt`, `vtk` | Widok 3D |
| `trimesh` | Geometria, Boolean |
| `numpy` | Obliczenia |
| `manifold3d` | Silnik Boolean (`engine='manifold'`) |
| `rtree`, `scipy` | Rzutowanie punktów na powierzchnię |

Pakiety opcjonalne:

| Pakiet | Efekt bez niego |
|---|---|
| `cadquery` | Brak obsługi STEP/STP |
| `fast_simplification` | Wolniejsze upraszczanie dużych siatek (fallback PyVista) |
| `embreex` | Wolniejszy ray-casting (fallback trimesh) |

---

## Instalacja i uruchomienie

1. Umieść pliki projektu w jednym folderze.
2. Uruchom `START.bat` — sprawdzi Python, doinstaluje brakujące pakiety i uruchomi aplikację.
3. Alternatywnie: `python main.py`

### Kroki pracy (Tab 2)

1. **Bryła** — wczytaj model STL/OBJ/PLY/STEP; opcjonalnie użyj "🧭 Znajdź oś Z" dla modeli ze skanu
2. **Szyk** — ustaw skok spirali, liczbę rzędów, stempli na rząd; kliknij "Podgląd Ścieżki"
3. **Stempel** — wczytaj stempel, ustaw go na górze/środku/dole ścieżki, popraw ręcznie i zapisz pozycję bazową
4. **Boolean** — "Generuj Finalny Podgląd Stempli", a następnie "🔨 WYKONAJ OPERACJĘ BOOLEAN"
5. **Eksport** — "📤 Eksportuj Wynik (STL / OBJ)"

---

## Pliki robocze (nie wersjonowane)

| Plik | Zawartość |
|---|---|
| `app.log` | Log bieżącej sesji (rotacja automatyczna) |
| `error.log` | Stderr aplikacji przechwytywany przez START.bat |

---

## Testy

```bash
pytest tests/
```
