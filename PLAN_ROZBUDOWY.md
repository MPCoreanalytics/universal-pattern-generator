# Plan rozbudowy: Universal Pattern Generator

Dokument opisuje architekturę, podział na pliki oraz historię faz wdrożenia.

Repozytorium: https://github.com/MPCoreanalytics/universal-pattern-generator

---

## Status faz

| Faza | Opis | Status |
|---|---|---|
| 1 | Wydzielenie `shared_core.py` (silnik Boolean + wspólne UI) | ✅ |
| 2 | `pipe_mode.py` + `main.py`, jedna zakładka (Tab 1) | ✅ |
| 3 | Szkielet `universal_pattern_generator.py` (panel Tab 2) | ✅ |
| 4 | Silnik: rzut na powierzchnię + normalne + orientacja | ✅ |
| 5 | Test na asymetrycznej bryle, dostrojenie wydajności | ✅ |
| 6 | Skalowanie, ostrzeżenie o minimalnym odstępie, JSON projektu | ✅ |
| 7 | Eksport STL/OBJ, testy końcowe obu trybów | ✅ |
| 8 | Zasięg wzorca, uśrednianie normalnej, auto-centrowanie, audyt zależności, wireframe | ✅ |
| 9 | Auto-wyrównanie osi (oriented bounding box), rzutowanie promieniowe z osi, wygładzanie ścieżki dla skanów | ✅ |
| 10 | Odciążenie UI Tab 2: Boolean w workerze, konsolidacja ścieżki obliczeń | ✅ |
| 11 | Parametryczna spirala dopasowana do lokalnej średnicy (percentyl wierzchołków + `_project_points_to_surface`) | ✅ |
| 12 | Naprawka szyku: `total_steps` proporcjonalne do długości łuku spirali — równomierne próbkowanie przy zmiennej średnicy | ✅ |
| 13 | Naprawka orientacji stempla: pełny układ współrzędnych zachowujący globalną oś Z — stempel nie kręci się wokół własnej osi | ✅ |
| 14 | Naprawka odwrócenia normalnej: usunięcie podwójnego negowania (`already_inverted` flag) | ✅ |
| 15 | Usunięcie martwego kodu: 3 zduplikowane implementacje `_generate_parametric_spiral_rows` | ✅ |
| 16 | System logowania: `app_logger.py`, RotatingFileHandler, podłączony do wszystkich modułów | ✅ |
| 17 | Folder `examples/` z przykładowymi modelami (LAMPA.stl, Stempel.stl, JSON ustawień) | ✅ |
| 18 | Tab 3 – Deformacja brył (`deform_mode.py` + panel UI) | ✅ |
| 19 | Naprawa replikacji stempla na powierzchni: anchor odniesienia liczony z rzutu pozycji stempla na powierzchnię (`_derive_stamp_ref_anchor`) zamiast z punktu startowego ścieżki — stemple zostają na powierzchni niezależnie od ręcznego przesunięcia stempla | ✅ |

---

## Architektura

### Podział plików

```
main.py
  └── MainWindow (QMainWindow)
        ├── self.plotter  (QtInteractor, wspólny widok 3D)
        ├── self.log_txt  (QTextEdit, wspólna konsola)
        ├── Tab 1: PipeModeTab         ← pipe_mode.py
        └── Tab 2: SurfaceModeTab      ← universal_pattern_generator.py

shared_core.py
  ├── Paleta kolorów dark mode
  ├── Widgety UI (CollapsibleSection, CustomDoubleSpinBox, CustomSpinBox)
  ├── ComputeWorker (QThread wrapper)
  ├── StampSlot
  └── Silnik Boolean mesh-agnostyczny:
        repair_mesh_for_boolean, get_stamp_extents,
        segment_pipe, assign_stamps_to_segments,
        process_segment, process_segments_parallel,
        combine_segments, perforate_pipe_with_stamp

app_logger.py
  └── get_logger(name) → logging.Logger
        ├── RotatingFileHandler → app.log (DEBUG+, 2 MB, 3 backupów)
        └── StreamHandler → stderr (WARNING+)
```

### Zasada: wspólny plotter

`self.plotter` (PyVista `QtInteractor`) i `self.log_txt` są tworzone w `MainWindow` i przekazywane do obu zakładek przez konstruktor (`plotter=`, `log_fn=`). Żadna zakładka nie tworzy własnego viewportu.

### Zasada: Boolean mesh-agnostyczny

`shared_core.perforate_pipe_with_stamp` nie wie nic o rurze ani bryle. Przyjmuje dowolny `trimesh.Trimesh` jako bryłę bazową i listę macierzy transformacji. Tab 1 i Tab 2 korzystają z tej samej funkcji.

### Replikacja stempla wzdłuż szyku (Tab 2)

Model: **wybijanie liter na dzbanku** — każdy stempel prostopadle do lokalnej powierzchni + manualna korekta użytkownika.

1. `confirm_working_stamp_position` zapisuje pozę manualną i wyznacza `_derive_stamp_ref_anchor`: rzut środka stempla na powierzchnię + normalna trafionego trójkąta → referencyjny układ współrzędnych (zapisywany też w JSON projektu jako `stamp_ref_anchor`).
2. `_compute_manual_pose_delta` liczy `delta = inv(ref_anchor) @ manual_pose` — czysto lokalna korekta (wgłębienie + skręt).
3. `_build_stamp_copy` dla każdego punktu szyku buduje `target_anchor` (punkt + lokalna normalna, globalny pion zachowany) i aplikuje `target_anchor @ delta`.

Wcześniejszy błąd: delta była liczona względem anchoru z punktu startowego ścieżki (`place_working_stamp`), więc po przesunięciu stempla w inne miejsce bryły delta zawierała duże przesunięcie, które przy replikacji obracało stemple poza powierzchnię / do środka bryły.

---

## Algorytm Tab 2 — spirala parametryczna

### Generowanie spirali (`_generate_parametric_spiral_rows`)

1. Wyznacz zakres osi głównej bryły (domyślnie Z) z bounds siatki.
2. Oblicz `total_steps` proporcjonalnie do **długości łuku spirali**:
   ```
   avg_radius   = percentyl 70. promieni wierzchołków
   arc_len      = sqrt((2π · avg_radius · rotations)² + height²)
   total_steps  = clamp(arc_len, 600, 8000)   # ~1 krok/mm łuku
   ```
   Dzięki temu gęstość próbkowania jest stała na powierzchni niezależnie od zmiany średnicy (np. szyjka vs. podstawa).
3. Dla każdego punktu `z_val` w linspace:
   - Wyznacz lokalny promień (`percentyl 85.` wierzchołków w paśmie ±band wokół `z_val`)
   - Oblicz `theta = angle_offset + 2π · (z_val - z_min) / pitch`
   - Punkt na spirali: `(cos(θ)·r, sin(θ)·r, z_val)`
4. Rzut całego rzędu na powierzchnię: `_project_points_to_surface`

### Orientacja stempla (`_build_alignment_transform`)

Buduje pełny ortogonalny układ współrzędnych, zamiast minimalnej rotacji `cross([0,0,1], normal)`:

```
new_z = normal                         # oś stempla = normalna powierzchni
up    = global [0,0,1]                 # (lub [0,1,0] gdy normal ≈ Z)
new_y = normalize(up - dot(up,z)·z)   # projekcja "góry" na płaszczyznę ⊥ normal
new_x = cross(new_y, new_z)           # domknięcie układu prawoskrętnego
```

Efekt: stempel zawsze "stoi prosto" względem globalnej osi Z niezależnie od kierunku normalnej w danym punkcie spirali.

### Odwrócenie normalnej

`chk_invert_normal` jest aplikowane **dokładnie raz**, w `_build_anchor_transform`, przed przekazaniem normalnej do `_build_alignment_transform`. Flaga `already_inverted=True` zapobiega ponownemu negowaniu wewnątrz `_build_alignment_transform`.

---

## Znane ograniczenia / planowane ulepszenia

- **Multi-stamp Tab 2**: obecnie jeden stempel na cały szyk; planowane — osobna pozycja bazowa per rząd lub per segment
- **Asymetryczne bryły bez osi obrotu**: spirala zakłada istnienie wyróżnionej osi symetrii; dla brył w pełni nieregularnych (np. rzeźby) wymagałaby innej parametryzacji ścieżki
- **Interaktywna korekta ścieżki**: planowane — drag punktów spirali w viewporcie
- **Podgląd przekroju Boolean przed wykonaniem**: planowane jako opcja w sekcji 4

---

## Testy

```
tests/
  test_surface_helpers.py      # testy funkcji pomocniczych (shared_core)
  test_surface_real_assets.py  # testy na przykładowych modelach z examples/
  test_surface_spacing.py      # testy równomierności próbkowania spirali
```

Uruchomienie: `pytest tests/`
