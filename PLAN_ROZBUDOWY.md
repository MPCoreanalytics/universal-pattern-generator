# Plan rozbudowy: Universal Pattern Generator

> Ten dokument opisuje architekturę docelową, podział na pliki oraz fazy wdrożenia
> rozbudowy obecnej aplikacji o **Tab 2 – Any Model Perforation** (uniwersalny
> generator wzoru perforacji na dowolnej wczytanej bryle). Aplikacja zmienia nazwę
> na **Universal Pattern Generator**, pozostając jednym programem (jedno okno,
> jedno uruchomienie), rozbitym na kilka plików źródłowych dla czytelności.

## Status

Repozytorium GitHub: https://github.com/MPCoreanalytics/universal-pattern-generator

| Faza | Opis | Status |
|---|---|---|
| 1 | Wydzielenie `shared_core.py` (silnik boolean + wspólne UI) | ✅ Zrobione |
| 2 | `pipe_mode.py` + `main.py`, jedna zakładka (Tab 1) | ✅ Zrobione |
| 3 | Szkielet `universal_pattern_generator.py` (panel Tab 2, bez logiki) | ✅ Zrobione |
| 4 | Silnik: rzut na powierzchnię + normalne + orientacja (test na walcu) | ✅ Zrobione |
| 5 | Test na asymetrycznej bryle (wazon/lampa), dostrojenie wydajności | ✅ Zrobione (interaktywnie na prawdziwym skanie 3D butelki wina, ~9.9 mln trójkątów, poza automatycznymi testami jednostkowymi) |
| 6 | Skalowanie, ostrzeżenie o minimalnym odstępie, JSON projektu + tryb | ✅ Zrobione |
| 7 | Eksport STL/OBJ, testy końcowe obu trybw razem | ✅ Zrobione |
| 8 | Zasięg wzorca (dół/góra/wysokość), uśrednianie normalnej w promieniu, auto-centrowanie bryły, audyt błędów (3 brakujące zależności + 2 błędy API trimesh naprawione), spójny przełącznik wireframe, reorganizacja sekcji Tab 2 do aktualnego układu kroków | ✅ Zrobione |
| 9 | Obsługa surowych/dużych siatek ze skanu 3D w Tab 2: auto-wyrównanie osi przez prawdziwy oriented bounding box (działa nawet dla modeli "pod skosem"), rzutowanie promieniowe z osi obiektu zamiast samego `nearest.on_surface` (poprawnie podąża za lokalną średnicą, np. szyjka vs. brzuch butelki), zasięg wzorca liczony od faktycznej podstawy bryły (nie od globalnego zera), dedykowana cache'owana + naprawiona + wygładzona (Taubin) siatka do rzutowania promieni (unika zawieszenia UI na siatkach rzędu milionów trójkątów), uśrednianie ścieżki szyku (moving average + re-snap do powierzchni), poprawka zawieszenia przy wczytywaniu/pozycjonowaniu stempla (używał pełnej surowej siatki zamiast wersji projekcyjnej) | ✅ Zrobione |
| 10 | Odciążenie UI Tab 2: projekcja i przygotowanie Boolean w workerze, cleanup aktorów osi, dalsza konsolidacja ścieżki obliczeń szyku | 🚧 W trakcie |
| 11 | Projekcja Tab 2 z bezpiecznej odległości na zewnątrz do środka (pierwsze trafienie na zewnętrznej powłoce), dalsze skrócenie ścieżki ray casting na surowych skanach | 🚧 W trakcie |
| 12 | Regresja na realnym skanie butelki i płaskim stemplu z Desktop: gładki podgląd szyku, cache projekcji, weryfikacja pełnego pipeline Tab 2 na dużych plikach | 🚧 W trakcie |
| 13 | Ładowanie dużych skanów bez eager build osobnej siatki path przy starcie; projekcyjny cache budowany dopiero przy faktycznym podglądzie szyku | 🚧 W trakcie |
| 14 | Skorupa robocza Tab 2 dla szyku/projekcji/podglądu + oryginalna bryła tylko do finalnego Boolean; rozdzielenie warstwy obliczeniowej i warstwy wycinania | 🚧 W trakcie |

Zmiana nazwy aplikacji na "Universal Pattern Generator" wykonana od razu (tytuł okna,
README, launcher), niezależnie od numeru fazy.

---

## 1. Architektura ogólna

- Jedna aplikacja, jedno okno (`MainWindow`), jeden `python main.py`.
- **Tab 1 – Pipe Perforation**: dzisiejszy lewy panel (Rura / Stemple / Szyk Spiralny /
  Operacje i Eksport / Projekt i Sesja) — bez zmian funkcjonalnych.
- **Tab 2 – Any Model Perforation**: nowy zestaw sekcji-akordeonów w tym samym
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

## 3. Tab 2 — sekcje i parametry (stan aktualny, zaktualizowany po Fazie 8)

Sekcje Tab 2 zostały przeorganizowane, by liczba i logika kroków odpowiadały stylowi
Tab 1 (obiekt → stempel → szyk → [opcjonalne skalowanie] → operacje → projekt),
zamiast pierwotnych 7 sekcji z V1:

**1. Bryła**
- Wczytaj mesh (STL/OBJ/PLY/STEP) — ten sam `trimesh.load` + `repair_mesh_for_boolean`.
- Kierunek osi głównej: X / Y / Z (domyślnie Z) — determinuje, co dalej oznacza "z"
  we wszystkich wzorach.
- **🧭 Znajdź oś Z** (przycisk): automatyczne wyrównanie — najdłuższy wymiar bryły
  ustawiany jako oś Z, środek geometryczny obiektu przesuwany do (0,0,0). Używa
  prawdziwego oriented bounding box (`trimesh.bounds.oriented_bounds`), więc
  działa poprawnie nawet gdy surowy skan jest zapisany "pod skosem" względem
  osi pliku — sam osiowo-równoległy bounding box by tego nie wykrył.
- Auto-centrowanie (`prepare_mesh_for_surface_work`): wyśrodkowanie na X/Y i ustawienie
  podstawy bryły na Z=0 (domyślny tryb bez użycia "Znajdź oś").
- Krawędzie (wireframe) / przezroczystość / wyśrodkuj kamerę / podpowiedź nawigacji
  myszką — 1:1 jak w Tab 1 (sekcja "1. Rura").

**2. Szyk na Powierzchni**
- Parametry wzorca: promień bazowy, zakres (dół/góra/wysokość), skok, liczba rzędów,
  stemple na rząd, kąt między rzędami, ostrzeżenie minimalnego odstępu.
- Podgląd ścieżki szyku jako linie rzutowane na powierzchnię.

**3. Stempel i Ustawienie Bazowe**
- Wczytaj plik stempla, wyrównanie do lokalnej normalnej (ON/OFF).
- **Uśrednianie kierunku normalnej** (promień w mm) — przeniesione tu z dawnej sekcji
  "Umieszczenie na powierzchni", bo to ustawienie orientacji stempla, nie szyku.
- **Zagłębienie / odsunięcie od powierzchni (mm)** — dawny "offset względem normalnej",
  też przeniesiony tu z tego samego powodu.
- **Skalowanie stempla**: włącz/wyłącz oraz skala min/max (przeniesione z dawnej,
  osobnej sekcji skalowania).
- Jeden slot na start (V1). Rozszerzenie do 2+ slotów później.

**2. Szyk na Powierzchni (szczegóły algorytmu i jakości)**
- **Domyślna metoda: rzut promieniowy z osi obiektu.** Każdy punkt idealnej
  spirali generowanej wokół osi jest rzutowany na wspólny kąt/wysokość na
  osi, a następnie wysyłany jest promień na zewnątrz (`mesh.ray.intersects_location`,
  najbliższe trafienie) — dokładnie jak działko laserowe obracające się wokół
  osi i przesuwające się góra-dół, tworzące punkt lokalnie prostopadły do
  powierzchni. Dzięki temu wzór poprawnie podąża za LOKALNĄ średnicą bryły
  (np. szyjka vs. brzuch butelki), zamiast "przeskakiwać" do najbliższego
  punktu w przestrzeni 3D niezależnie od zamierzonej wysokości. Gdy promień
  nie trafi w siatkę (dziura, oś poza bryłą w danym miejscu), używany jest
  fallback najbliższego punktu (`mesh.nearest.on_surface`).
- Normalna bierze się z trójkąta trafionego promieniem (lub, w fallbacku,
  z trójkąta najbliższego punktu).
- Promień bazowy szyku (mm) — promień pomocniczego "walca roboczego" do generowania
  siatki punktów przed rzutem na powierzchnię (wpływa tylko na kąt/wysokość
  idealnego punktu, nie na wynik rzutu promieniowego).
- Zasięg wzorca wzdłuż osi: początek/koniec (dół/góra) lub wysokość, gdy dół=góra=0
  (`resolve_pattern_span`) — zawsze liczony od FAKTYCZNEJ podstawy bryły wzdłuż
  wybranej osi, niezależnie czy zero układu współrzędnych to podstawa (tryb
  bez auto-wyrównania) czy środek obiektu (po "Znajdź oś").
- Skok spirali, liczba rzędów, stemple na rząd, kąt między rzędami — te same parametry
  co w Tab 1 ("3. Szyk Spiralny").
- Ostrzeżenie o minimalnym odstępie (checkbox + wartość mm) — nie automatyczny filtr,
  tylko ostrzeżenie z potwierdzeniem (jak "Duży szyk – potwierdź").
- **Wyglądzanie dla siatek ze skanu**: rzutowanie promieni działa na dedykowanej,
  cache'owanej kopii siatki (ograniczonej do ~150k trójkątów, niezależnie od
  rozmiaru oryginalnej siatki), która jest najpierw naprawiana
  (`repair_mesh_for_boolean` — łatanie dziur, naprawa normalnych) a potem
  wygładzana filtrem Taubina (usuwa szum skanu bez kurczenia kształtu).
  Dodatkowo każdy rząd ścieżki jest uśredniany (moving average) i "przyklejany"
  z powrotem do wygładzonej powierzchni, dając gładką linię zamiast
  poszarpanej ścieżki kopiującej każdy lokalny defekt siatki.

**4. Operacje i Eksport**
- "Generuj Podgląd Szyku", "🔨 WYKONAJ OPERACJĘ BOOLEAN", "Eksportuj Wynik (STL / OBJ)"
  — nazwy ujednolicone z Tab 1.
- Przełącznik wireframe ("Pokaż krawędzie siatki") działa spójnie: bryła źródłowa,
  podgląd stempli ("duchy") i wynik operacji Boolean używają tego samego ustawienia
  (`_refresh_mesh_preview` przerysowuje całą scenę na podstawie aktualnego stanu).

**5. Projekt i Sesja** — wspólne z Tab 1 ("Zapisz/Wczytaj Projekt (JSON)").

## 4. Jak to działa pod maską (algorytm Tab 2)

1–2. Spirala (t, φ) generowana wokół wybranej osi głównej, na umownym "walcu
   roboczym" (promień auto-liczony z bounding boxa bryły — tylko punkt startowy
   do rzutowania, nie profil). Reużywa logikę z `generate_hole_positions`,
   oderwaną od stałego promienia rury.

3. Rzut na powierzchnię — **domyślnie promieniowy z osi obiektu**
   (`mesh.ray.intersects_location`, najbliższe trafienie wzdłuż promienia),
   z fallbackiem do najbliższego punktu (`mesh.nearest.on_surface`) gdy promień
   nie trafi w siatkę. Rzut promieniowy poprawnie podąża za lokalną średnicą
   bryły (kluczowe dla kształtów typu butelka/wazon z dużą różnicą średnicy
   wzdłuż osi), czego sam `nearest.on_surface` nie gwarantował — potrafił
   "przeskoczyć" do fizycznie najbliższego punktu w przestrzeni 3D, który mógł
   być na zupełnie innej wysokości niż zamierzony punkt wzorca. Dla wydajności
   na dużych siatkach ze skanu (miliony trójkątów) rzutowanie zawsze działa
   na dedykowanej, cache'owanej, uproszczonej (~150k trójkątów), naprawionej
   i wygładzonej (filtr Taubina) kopii siatki — rzutowanie promieni na pełnej
   surowej siatce byłoby zbyt wolne i zawieszało UI.

4. Normalna z trójkąta, na który trafił promień (lub, w fallbacku, z trójkąta
   najbliższego punktu).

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
