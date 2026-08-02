# Universal Pattern Generator (dawniej Virtual Pipe Perforation) – 3D Interactive Edition

Narzędzie do generowania **perforowanych rur** (Pipe Mode) z otworami rozmieszczonymi wzdłuż **spirali** (helisy), rozbudowywane o tryb uniwersalnego wzoru na dowolnej bryle (Any Model Perforation) — zobacz [PLAN_ROZBUDOWY.md](PLAN_ROZBUDOWY.md).  
Program posiada zintegrowane środowisko 3D oparte na PyVista, które umożliwia wizualizację na żywo oraz interakcję z modelem bezpośrednio za pomocą myszki.

---

## 🎯 Możliwości

* **Zintegrowany widok 3D:** Czytelny panel sterowania po lewej stronie ekranu i płynny obszar renderowania 3D po prawej, wspólny dla obu zakładek.
* **Tab 1 – Pipe Mode (Perforacja Rury):** parametryczna rura (średnica, grubość ścianki, długość), stemple rozmieszczone wzdłuż spirali (szyk spiralny: skok, liczba rzędów, liczba stempli na rząd, przesunięcie kątowe), operacja Boolean i eksport wyniku, zapis/odczyt projektu.
* **Tab 2 – Any Model Perforation (Perforacja Dowolnej Bryły):** wczytanie dowolnej bryły (STL/OBJ/PLY/STEP) i stempla, wygenerowanie tego samego typu szyku spiralnego co w Tab 1 i rzutowanie go na rzeczywistą powierzchnię bryły. Domyślna metoda rzutowania to **promień z osi obiektu na zewnątrz** (jak nawijanie taśmy na rdzeń o zmiennej średnicy / działko laserowe obracające się wokół osi) — dla każdego punktu idealnej spirali wyznaczany jest promień od głównej osi w tym samym kącie/wysokości, a pierwsze trafienie w siatkę daje realny punkt + normalną w tym miejscu. Dzięki temu wzór poprawnie podąża za lokalną średnicą bryły (np. szyjka vs. brzuch butelki), zamiast "przeskakiwać" do najbliższego punktu w przestrzeni 3D. Gdy promień nie trafi w siatkę, używany jest fallback najbliższego punktu (`mesh.nearest.on_surface`).
* **Auto-wyrównanie osi bryły (Tab 2, przycisk "🧭 Znajdź oś Z"):** automatycznie ustawia najdłuższy wymiar bryły jako oś Z i przesuwa geometryczny środek obiektu do (0,0,0). Wykorzystuje prawdziwy **oriented bounding box** (`trimesh.bounds.oriented_bounds`, minimalna objętość), więc działa poprawnie nawet gdy model jest wyeksportowany "pod skosem" (typowe dla surowych skanów) — samo patrzenie na oś-równoległy bounding box tego by nie naprawiło.
* **Wygładzanie wzoru dla siatek ze skanu (Tab 2):** dla dużych/zaszumionych siatek ze skanera 3D (dziury, szum, drobne piki) generowanie wzoru używa dedykowanej, uproszczonej (do ~150k trójkątów), naprawionej (`repair_mesh_for_boolean`) i wygładzonej filtrem Taubina kopii siatki wyłącznie do rzutowania promieni — bez kurczenia kształtu. Dodatkowo ścieżka szyku jest uśredniana (moving average) i "przyklejana" z powrotem do powierzchni, dając gładką linię ("jak taśma naklejona na wazon") zamiast poszarpanej ścieżki kopiującej każdy defekt skanu.
* **Wydajność dla dużych siatek (Tab 2):** wczytywanie, podgląd i generowanie wzoru są zoptymalizowane pod siatki rzędu milionów trójkątów (typowe dla skanów 3D) — kosztowna naprawa/dekompozycja nie blokuje już wczytywania, a rzutowanie promieni zawsze działa na cache'owanej, ograniczonej co do rozmiaru kopii siatki zamiast na pełnej, surowej siatce (co wcześniej potrafiło zawiesić program na "Nie odpowiada").
* **Skorupa robocza vs. oryginał (Tab 2):** szyk, projekcja i podgląd korzystają z uproszczonej zewnętrznej skorupy modelu, natomiast finalny Boolean wypala stemple na oryginalnej bryle; dzięki temu szybkie obliczenia nie zjadają jakości końcowego wycięcia.
* **Dalsze optymalizacje wydajności podglądu i operacji Boolean (Tab 2):** podgląd ścieżki/szyku rysuje teraz każdy element sceny jednym połączonym obiektem i jednym odświeżeniem widoku zamiast osobnego renderu na każdy punkt (setki/tysiące punktów potrafiły wcześniej wygenerować tyle samo pełnych przerysowań sceny); pozycja ręcznej korekty stempla jest liczona raz i współdzielona dla wszystkich punktów szyku zamiast od nowa rzutowana na powierzchnię dla każdego stempla z osobna; sprawdzanie minimalnego odstępu między otworami używa drzewa KD zamiast porównywania każdej pary punktów (rząd wielkości szybciej dla dużych wzorów); operacja Boolean grupuje stemple w partie (jedno `union` + jedno `difference` na partię zamiast osobnej operacji na każdy stempel) i wykonuje się w tle (wątek roboczy), więc interfejs pozostaje responsywny podczas długich obliczeń zamiast pokazywać "Nie odpowiada".
* **Sprawdzone na realnym skanie 3D:** Tab 2 jest rozwijany i testowany na dużej butelce wina ze skanu (~495 MB STL) oraz na lekkim, płaskim stemplu; ten przypadek jest traktowany jako główny regresyjny use case dla wydajności i jakości ścieżki szyku.
* **Uśrednianie normalnej (Tab 2):** regulowany promień uśredniania kierunku stempla na podstawie sąsiednich trójkątów siatki – łagodzi orientację stempla na nierównych/pofałdowanych powierzchniach.
* **Zasięg wzorca (Tab 2):** sterowanie zakresem rozmieszczenia wzdłuż wybranej osi (dolna/górna granica lub wysokość), liczone zawsze od faktycznej podstawy bryły wzdłuż tej osi (niezależnie, czy zero układu współrzędnych to podstawa, czy środek obiektu po auto-wyrównaniu). Pole "Wysokość wzorca" domyślnie ustawia się na rzeczywisty wymiar wczytanej bryły wzdłuż wybranej osi (aktualizowane automatycznie po wczytaniu bryły, auto-wyrównaniu osi lub zmianie osi głównej) — można je ręcznie zmienić, jeśli wzorzec ma pokrywać tylko fragment bryły.
* **Auto-centrowanie bryły (Tab 2):** opcjonalne wyśrodkowanie wczytanej bryły i wypoziomowanie jej podstawy do Z=0 dla przewidywalnego pozycjonowania.
* **Podgląd "duchów" (Ghosts):** półprzezroczyste kopie stempli w miejscach docelowych, odświeżane dynamicznie po zmianie parametrów.
* **Wireframe on/off:** jeden przełącznik "Pokaż krawędzie siatki" steruje siatką krawędzi spójnie dla bryły źródłowej, podglądu stempli oraz wyniku operacji Boolean (w obu zakładkach).
* **Operacje Boolean:** oparte na `trimesh.boolean.difference(engine='manifold')` (pakiet `manifold3d`), z odpornością na błędy pojedynczych stempli (nieudany stempel jest pomijany, a wynik z poprzednich stempli nie jest tracony).
* **Obsługa wielu formatów:** STL, OBJ, PLY natywnie przez `trimesh`; STEP przy zainstalowanym opcjonalnym pakiecie `cadquery`.
* **Skalowanie stempla (Tab 2):** opcjonalne skalowanie stempla w zależności od promienia punktu względem osi.
* **Układ sekcji Tab 2 (aktualny):** 1. Bryła, 2. Szyk i Ścieżka, 3. Stempel i Ustawienie Bazowe (w tym parametry skalowania), 4. Operacje i Eksport, 5. Projekt i Sesja.

---

## 📦 Wymagania systemowe

- **Python:** wersja 3.8 lub nowsza
- **Biblioteki automatycznie instalowane przez `START.bat`:**
  - `PySide6` – interfejs użytkownika (GUI)
  - `pyvista`, `pyvistaqt`, `vtk` – silnik 3D, interakcja z widokiem
  - `trimesh` – geometria, analiza i operacje Boolean
  - `rtree`, `scipy` – wymagane przez `trimesh` do rzutowania punktów na powierzchnię bryły (Tab 2 Any Model Perforation); bez tych pakietów rzut na powierzchnię cicho zwraca brak punktów
  - `manifold3d` – silnik operacji Boolean używany przez `trimesh` (`engine='manifold'`) w obu trybach (Pipe i Surface); bez niego operacje boolean cicho pomijają każdy stempel
  - `numpy` – obliczenia macierzowe i wektory
  - `cadquery` (opcjonalnie) – umożliwia wczytywanie plików STEP/STP; bez niego obsługa STEP jest ograniczona
  - `fast_simplification` (opcjonalnie) – znacznie przyspiesza uproszczenie (dekompozycję) dużych siatek ze skanu w Tab 2; bez niego używany jest wolniejszy fallback oparty o PyVista (`decimate_pro`), nadal poprawny, tylko wolniejszy przy siatkach rzędu milionów trójkątów
  - `embreex` (opcjonalnie, zalecane) – przyspiesza ray-casting (`mesh.ray`) używany podczas rzutowania punktów szyku na powierzchnię w Tab 2; bez niego trimesh działa na wolniejszym fallbacku

---

## 🚀 Instalacja i uruchomienie

1. Umieść pliki projektu (`main.py`, `pipe_mode.py`, `universal_pattern_generator.py`, `shared_core.py`, `START.bat`) w jednym folderze.
2. Uruchom `START.bat` podwójnym kliknięciem. Skrypt automatycznie sprawdzi i doinstaluje wszystkie wymagane biblioteki (pobieranie PyVista i VTK może zająć dłuższą chwilę przy pierwszym rozruchu).