# Plan rozbudowy: Universal Pattern Generator

> Ten dokument opisuje architekturę docelową, podział na pliki oraz fazy wdrożenia
> rozbudowy obecnej aplikacji o **Tab 2 – Surface / Lamp Perforation** (uniwersalny
> generator wzoru perforacji na dowolnej wczytanej bryle). Aplikacja zmienia nazwę
> na **Universal Pattern Generator**, pozostając jednym programem (jedno okno,
> jedno uruchomienie), rozbitym na kilka plików źródłowych dla czytelności.

## Status

Repozytorium GitHub: https://github.com/MPCoreanalytics/universal-pattern-generator

| Faza | Opis | Status |
|---|---|---|
| 1 | Wydzielenie `shared_core.py` (silnik boolean + wspólne UI) | ✅ Zrobione |
| 2 | `pipe_mode.py` + `main.py`, jedna zakładka (Tab 1) | ✅ Zrobione |
| 3 | Szkielet `universal_pattern_generator.py` (panel Tab 2, bez logiki) | ⬜ Do zrobienia |
| 4 | Silnik: rzut na powierzchnię + normalne + orientacja (test na walcu) | ⬜ Do zrobienia |
| 5 | Test na asymetrycznej bryle (wazon/lampa), dostrojenie wydajności | ⬜ Do zrobienia |
| 6 | Skalowanie, ostrzeżenie o minimalnym odstępie, JSON projektu + tryb | ⬜ Do zrobienia |
| 7 | Eksport STL/OBJ, testy końcowe obu trybów razem | ⬜ Do zrobienia |

Zmiana nazwy aplikacji na "Universal Pattern Generator" wykonana od razu (tytuł okna,
README, launcher), niezależnie od numeru fazy.

---

## 1. Architektura ogólna

- Jedna aplikacja, jedno okno (`MainWindow`), jeden `python main.py`.
- **Tab 1 – Pipe Perforation**: dzisiejszy lewy panel (Rura / Stemple / Szyk Spiralny /
  Operacje i Eksport / Projekt i Sesja) — bez zmian funkcjonalnych.
- **Tab 2 – Surface / Lamp Perforation**: nowy zestaw sekcji-akordeonów w tym samym
  stylu wizualnym, do generowania wzoru na dowolnej bryle obrotowej/asymetrycznej.
- `self.plotter` (widok 3D) i log są **wspólne** dla obu zakładek — jeden viewport,
  przełącza się tylko panel po lewej stronie. Dane z nieaktywnej zakładki zostają
  w pamięci (nie trzeba wczytywać ponownie po przełączeniu zakładki).
- JSON projektu: dochodzi pole trybu (`"mode": "pipe" | "surface"`) + osobny blok
  danych per tryb, tak aby jeden plik projektu mógł docelowo przechowywać dane obu
  trybów jednocześnie.

## 2. Struktura plików (docelowa)

- **`shared_core.py`** — paleta kolorów (dark mode), `CollapsibleSection`,
  `CustomDoubleSpinBox` / `CustomSpinBox`, `ComputeWorker` (wątek obliczeniowy),
  `StampSlot` (generyczny slot stempla), cały silnik boolean mesh-agnostyczny
  (`repair_mesh_for_boolean`, `get_stamp_extents`, `segment_pipe`,
  `assign_stamps_to_segments`, `process_segment(s)`, `combine_segments`,
  `perforate_pipe_with_stamp`) i stałe bezpieczeństwa (`MAX_TOTAL_STAMPS_WARN/HARD`
  itd.). Ten kod już dziś nie wie nic o "rurze" — wydzielenie tylko czyni jawnym,
  że jest wspólny dla obu trybów, niczego nie psuje.
- **`pipe_mode.py`** — to co specyficzne dla rury: `generate_hole_positions`,
  `hole_transform`, `compute_all_transforms`, `build_pipe`, panel Tab 1
  (`PipeModeTab`).
- **`universal_pattern_generator.py`** — nowy silnik (rzutowanie na najbliższą
  powierzchnię, normalne, orientacja, skalowanie) + panel Tab 2 (`SurfaceModeTab`).
- **`main.py`** — `MainWindow`: wspólny `plotter` / log / JSON projektu,
  `QTabWidget` spinający oba tryby, punkt wejścia aplikacji.

Dlaczego tak: łatwiej rozwijać i testować Tab 2 bez ryzyka zepsucia działającego
Pipe Mode, a pliki zostają w rozsądnym rozmiarze. "Jedna aplikacja" nadal jest
prawdą — jedno okno, jeden punkt wejścia, po prostu kilka plików źródłowych
zamiast jednego pliku ~2200 linii.

Plik `pipe_perforation_app.py` zostaje na razie jako punkt wejścia w Fazie 1
(import z `shared_core.py`), a w Fazie 2 jego zawartość zostanie rozdzielona do
`pipe_mode.py` + `main.py`, po czym stanie się przestarzały (zastąpiony przez
`main.py`).

## 3. Tab 2 — sekcje i parametry (specyfikacja V1)

**1. Bryła**
- Wczytaj mesh (STL/OBJ/STEP) — ten sam `trimesh.load` + `repair_mesh_for_boolean`.
- Kierunek osi głównej: X / Y / Z (domyślnie Z) — determinuje, co dalej oznacza "z"
  we wszystkich wzorach.
- Auto-centrowanie na osi (X,Y→0) + opcja "ustaw podstawę bryły na 0".
- Krawędzie / przezroczystość / wyśrodkuj kamerę — 1:1 jak dziś.

**2. Stempel**
- Identyczna sekcja jak dziś: plik + widget myszką + halo/osie — bez zmian w UI.
- Jeden slot na start (V1). Rozszerzenie do 2+ slotów później — dopisanie
  (StampSlot jest już generyczną klasą), nie przepisywanie.

**3. Umieszczenie na powierzchni**
- **Jedna, uniwersalna metoda**: każdy punkt spirali generowanej wokół osi jest
  rzutowany na najbliższy punkt siatki (`mesh.nearest.on_surface` w trimesh).
  Stamtąd bierzemy normalną (z trójkąta, na który trafił rzut) i realną odległość
  punktu od osi. Żadna symetria obrotowa nie jest zakładana — działa też na
  krzywych/asymetrycznych bryłach. Brak dropdownu "Projection Method".
- Wyrównanie do normalnej: ON/OFF (OFF = stempel trzyma stałą orientację globalną).
- Offset wzdłuż normalnej (mm) — dodatni odsuwa stempel od powierzchni, ujemny
  zagłębia.

**4. Gęstość rozmieszczenia**
- Bez wyboru trybu — jedna metoda jak w Pipe Mode (skok spirali przelicza się
  wprost na kąt): skok spirali, liczba rzędów, stemple na rząd, kąt między rzędami,
  offset Z między rzędami, margines górny, liczba segmentów Z — te same parametry
  co dziś w sekcji "Szyk Spiralny", przeniesione bez zmian (`segment_pipe()` już
  dziś tnie na sekcje dowolny mesh, nie tylko rurę).
- Minimalny odstęp między stemplami (mm) — nowość: osobny checkbox bezpieczeństwa,
  działa niezależnie od reszty. Nie automatyczny filtr, tylko ostrzeżenie
  (analogicznie do dzisiejszego "Duży szyk – potwierdź"). Liczymy, informujemy,
  użytkownik decyduje.

**5. Skalowanie stempla**
- Włącz skalowanie (checkbox), Min Scale, Max Scale (mnożnik, np. 0.5–1.5).
- Mapowanie liniowe względem realnego zakresu promienia bryły (auto-wykryty
  r_min/r_max na podstawie rzutowanych punktów), z możliwością ręcznego
  nadpisania zakresu.

**6. Boolean i Eksport**
- UNION/DIFFERENCE, "Wykonaj operację Boolean" — jak dziś.
- Eksport: **STL + OBJ** (bez STEP, bez PLY w V1 — trywialne dodanie później).

**7. Projekt i Sesja** — wspólne z Tab 1.

## 4. Jak to działa pod maską (algorytm Tab 2)

1–2. Spirala (t, φ) generowana wokół wybranej osi głównej, na umownym "walcu
   roboczym" (promień auto-liczony z bounding boxa bryły — tylko punkt startowy
   do rzutowania, nie profil). Reużywa logikę z `generate_hole_positions`,
   oderwaną od stałego promienia rury.

3. Rzut na najbliższą powierzchnię (`mesh.nearest.on_surface`) — prostsze i
   odporniejsze niż raycasting (nie ma problemu z brakiem trafienia / wieloma
   trafieniami przy wklęsłych kształtach). Wolniejsze niż czysto analityczny
   Pipe Mode; trimesh ma pod spodem strukturę przyspieszającą takie zapytania —
   realny test wydajności w Fazie 5. Przy dużych szykach prawdopodobnie potrzebny
   będzie podobny system limitów jak dziś (`MAX_TOTAL_STAMPS_WARN/HARD`).

4. Normalna z trójkąta, na który trafił rzut.

5. Orientacja stempla wg lokalnej normalnej w punkcie zaczepienia — **sedno różnicy
   względem Pipe Mode**. Dzisiejszy `hole_transform` obraca `base_transform` sztywno
   wokół globalnego Z, bo normalna rury zawsze jest pozioma i nie zależy od Z. Dla
   lampy normalna przechyla się razem z profilem, więc ten trik nie zadziała.
   Zamiast tego: przy ustawianiu zaczepu (ten sam widget myszką co dziś) liczymy
   orientację stempla **względem lokalnej normalnej w punkcie zaczepienia**, nie
   względem globalnej osi — i tę samą relację odtwarzamy w każdym kolejnym punkcie
   spirali, względem jego własnej normalnej.

6. Skalowanie: "lokalny promień" = realna odległość rzutowanego punktu od osi
   (nie profil) — działa też dla asymetrycznych kształtów.

7. Macierz stempli — duże reużycie: `segment_pipe()`, `process_segments_parallel`,
   wątkowanie i batching bez zmian (`shared_core.py`). Jedyna nowość: skoro skala
   jest zmienna per-stempel, transformy nie mogą być już samą listą macierzy 4×4 —
   muszą nieść też skalę (lista par `(transform, scale)`).

8. Boolean Cut — bez zmian, ten sam `engine='manifold'` z `shared_core.py`.

## 5. Fazy budowy (plan wdrożenia)

1. **Wydzielenie `shared_core.py`** z obecnego pliku — zero zmian w zachowaniu,
   czysty refaktor. Test: Pipe Mode działa identycznie jak dziś.
2. **`pipe_mode.py` + `main.py`** z jedną zakładką (Tab 1), bez Tab 2 — sprawdzamy,
   że rozbicie na pliki niczego nie zepsuło.
3. **Szkielet `universal_pattern_generator.py`**: cały panel Tab 2 (sekcje z
   punktu 3 powyżej), na razie bez logiki — podłączony do `main.py` jako pusta
   zakładka.
4. **Silnik**: rzutowanie na najbliższą powierzchnię + normalne + orientacja
   stempla — test na prostym walcu (powinien dać wynik jak Pipe Mode, sanity
   check zanim przejdziemy dalej).
5. **Test na prawdziwej asymetrycznej bryle** (wazon/lampa) — tu najpewniej wyjdą
   przypadki brzegowe i kwestie wydajności do doszlifowania.
6. **Skalowanie, ostrzeżenie o minimalnym odstępie, JSON projektu rozszerzony
   o tryb.**
7. **Eksport STL/OBJ, końcowe testy obu trybów razem.**

---

## Faza 1 — szczegóły wykonania

Zakres: wydzielić z `pipe_perforation_app.py` do nowego `shared_core.py`
wszystko, co jest mesh-agnostyczne / niezwiązane wyłącznie z geometrią rury:

- stałe: `BOOL_SECTIONS`, `PREVIEW_SECTIONS`, `MAX_WORKERS`, `SEGMENT_OVERLAP`,
  `MAX_PIPE_LENGTH_MM`, `MAX_STAMPS_PER_ROW`, `MAX_TOTAL_STAMPS_WARN`,
  `MAX_TOTAL_STAMPS_HARD`,
- paleta kolorów dark mode (`DARK_*`),
- `CustomDoubleSpinBox`, `CustomSpinBox`,
- `CollapsibleSection`,
- `ComputeWorker`,
- `repair_mesh_for_boolean`, `get_stamp_extents`,
- `segment_pipe`, `assign_stamps_to_segments`, `_adaptive_batch_size`,
  `process_segment`, `process_segments_parallel`, `combine_segments`,
  `perforate_pipe_with_stamp`.

`pipe_perforation_app.py` importuje to wszystko z `shared_core.py` zamiast
definiować lokalnie. `StampSlot`, `generate_hole_positions`, `hole_transform`,
`compute_all_transforms`, `build_pipe` oraz `MainWindow` zostają na razie w
`pipe_perforation_app.py` bez zmian (przeniesienie do `pipe_mode.py`/`main.py`
to Faza 2). Zachowanie aplikacji ma być identyczne jak przed refaktorem.

Dodatkowo w Fazie 1: zmiana tytułu okna na "Universal Pattern Generator"
(niezależna od podziału plików, wykonana teraz na życzenie użytkownika).

**Test akceptacyjny Fazy 1**: aplikacja uruchamia się (`python pipe_perforation_app.py`),
generowanie rury, wczytywanie stempli, pozycjonowanie myszką, podgląd szyku
spiralnego, operacja boolean i eksport działają tak samo jak przed refaktorem.

## Faza 2 — szczegóły wykonania

Zakres: rozbicie `pipe_perforation_app.py` na `pipe_mode.py` (logika i panel Tab 1)
+ `main.py` (okno główne, wspólny plotter/log, punkt wejścia).

- **`pipe_mode.py`**: zawiera `generate_hole_positions`, `hole_transform`,
  `compute_all_transforms`, `build_pipe` (silnik specyficzny dla rury) oraz klasę
  `PipeModeTab(QWidget)` (dawny `MainWindow(QMainWindow)`). `PipeModeTab` nie
  tworzy już własnego okna ani `plotter`/`log_txt` — przyjmuje je z zewnątrz
  (`__init__(self, plotter, log_fn, parent=None)`), a `self.log()` deleguje do
  `log_fn`. `setup_ui()` buduje tylko scroll area z lewym panelem (5 sekcji),
  bez splittera/prawej kolumny.
- **`main.py`**: nowy, cienki `MainWindow(QMainWindow)` — tworzy `QSplitter`,
  wspólny `self.plotter = QtInteractor()` i `self.log_txt`, lewa strona to
  `QTabWidget` (`self.mode_tabs`) z Tab 1 = `PipeModeTab(self.plotter, self.log)`
  i Tab 2 = pusty placeholder ("wkrótce"). Zawiera `if __name__ == "__main__":`
  i ustawienie `QT_API`/`sys.setswitchinterval` (przeniesione tu z dawnego pliku
  wejściowego).
- `pipe_perforation_app.py` usunięty (zastąpiony przez `main.py` — historia w
  git). `START.bat` zaktualizowany na `python main.py`.

**Test akceptacyjny Fazy 2**: `python main.py` uruchamia się bez błędów, Tab 1
działa identycznie jak dawny pojedynczy plik (generowanie rury, stemple, szyk
spiralny, boolean, eksport, zapis/wczytanie projektu).
