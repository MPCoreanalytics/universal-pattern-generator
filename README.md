# Universal Pattern Generator (dawniej Virtual Pipe Perforation) – 3D Interactive Edition

Narzędzie do generowania **perforowanych rur** (Pipe Mode) z otworami rozmieszczonymi wzdłuż **spirali** (helisy), rozbudowywane o tryb uniwersalnego wzoru na dowolnej bryle (Surface / Lamp Mode) — zobacz [PLAN_ROZBUDOWY.md](PLAN_ROZBUDOWY.md).  
Program posiada zintegrowane środowisko 3D oparte na PyVista, które umożliwia wizualizację na żywo oraz interakcję z modelem bezpośrednio za pomocą myszki.

---

## 🎯 Możliwości

* **Zintegrowany widok 3D:** Czytelny panel sterowania po lewej stronie ekranu i płynny obszar renderowania 3D po prawej.
* **Aktywny Przewodnik:** Aplikacja posiada intuicyjny, górny pasek przeprowadzający użytkownika krok po kroku przez wszystkie etapy budowy.
* **Wybieranie punktu myszką:** Opcja "Aktywuj ręcznie" pozwala operować stemplami w przestrzeni, wspomagana szybkim przyciskiem zapisu "💾 Zapisz pozycje".
* **Podgląd "duchów" (Ghosts):** Półprzezroczyste modele stempli odświeżają się dynamicznie w czasie rzeczywistym.
* **Operacje Boolean:** Oparte na silniku Blender (uruchamianym w tle, headless).
* **Obsługa wielu formatów:** STL, OBJ, PLY oraz STEP (przy zainstalowanym pakiecie `cadquery`).

---

## 📦 Wymagania systemowe

- **Python:** wersja 3.8 lub nowsza
- **Blender:** zainstalowany osobno (silnik operacji Boolean) – pobierz z https://www.blender.org/download/. Wystarczy domyślna lokalizacja instalacji (`C:\Program Files\Blender Foundation\Blender`) lub dodanie folderu z `blender.exe` do zmiennej PATH.
- **Biblioteki automatycznie instalowane przez skrypt:**
  - `PySide6` – interfejs użytkownika (GUI)
  - `pyvista`, `pyvistaqt`, `vtk` – silnik 3D, interakcja z widokiem
  - `trimesh` – geometria i analiza
  - `numpy` – obliczenia macierzowe i wektory

---

## 🚀 Instalacja i uruchomienie

1. Umieść pliki `pipe_perforation_app.py` oraz `START.bat` w jednym folderze.
2. Uruchom `START.bat` podwójnym kliknięciem. Skrypt automatycznie upewni się, że masz wszystkie wymagane środowiska (pobieranie PyVista i VTK może zająć dłuższą chwilę przy pierwszym rozruchu). Blendera skrypt tylko sprawdzi – nie zainstaluje go automatycznie.