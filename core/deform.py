# -*- coding: utf-8 -*-
"""
core/deform.py
==============
Silnik matematyczny deformacji kumulatywnej (cumulative stretch) dla zakładki
„3. Deformacja" w Universal Pattern Generator.

ZERO importów Qt ani VTK — tylko numpy i trimesh.
Testowalny standalone bez uruchomienia GUI.

Algorytm (cumulative stretch):
  Dla każdej osi i profilu f (NUM_POINTS wartości ∈ [0, FACTOR_MAX]):
  1. t(x) = (x - lo) / (hi - lo)        — znormalizowana pozycja wierzchołka
  2. G(t) = ∫₀ᵗ f(s) ds                — całka kumulatywna (trapezoidalna)
  3. x' = lo + (hi - lo) · G(t)         — nowa współrzędna
  Gdy f ≡ 1.0 → G(t) = t → x' = x     — tożsamość (identity)

Kolejność osi: X → Y → Z (deterministyczna).
"""
from __future__ import annotations

import numpy as np
import trimesh
from trimesh.transformations import rotation_matrix, translation_matrix

# ---------------------------------------------------------------------------
# STAŁE
# ---------------------------------------------------------------------------
NUM_POINTS: int = 10          # domyślna liczba punktów kontrolnych (1–30)
NUM_SECTIONS: int = NUM_POINTS - 1   # = 9
AXES: tuple[str, ...] = ("X", "Y", "Z")

FACTOR_MIN: float = 0.0
FACTOR_MAX: float = 3.0
FACTOR_DEFAULT: float = 1.0

SAMPLES_PER_SECTION: int = 8  # gęstość próbkowania całkowania (≥8)

# indeksy osi w tablicy wierzchołków (N×3)
_AXIS_IDX: dict[str, int] = {"X": 0, "Y": 1, "Z": 2}


# ---------------------------------------------------------------------------
# FUNKCJE POMOCNICZE PROFILU
# ---------------------------------------------------------------------------

def identity_profile() -> list[float]:
    """Zwraca profil tożsamościowy: [FACTOR_DEFAULT] * NUM_POINTS."""
    return [FACTOR_DEFAULT] * NUM_POINTS


def identity_profiles() -> dict[str, list[float]]:
    """Zwraca słownik profili tożsamościowych dla wszystkich osi."""
    return {ax: identity_profile() for ax in AXES}


def _is_identity(profiles: dict[str, list[float]]) -> bool:
    """
    Zwraca True gdy wszystkie wartości wszystkich profili są równe FACTOR_DEFAULT
    z tolerancją 1e-9. Używane jako skrót tożsamości w deform_mesh.
    """
    for ax in AXES:
        prof = profiles.get(ax, identity_profile())
        for v in prof:
            if abs(float(v) - FACTOR_DEFAULT) > 1e-9:
                return False
    return True


# ---------------------------------------------------------------------------
# RDZEŃ ALGORYTMU — kumulatywne rozciąganie jednej osi
# ---------------------------------------------------------------------------

def _cumulative_stretch_axis(
    coords: np.ndarray,
    profile: list[float],
) -> np.ndarray:
    """
    Implementuje kumulatywne rozciąganie dla JEDNEJ osi.

    Parametry
    ---------
    coords  : np.ndarray kształtu (N,) — współrzędne wierzchołków wzdłuż jednej osi
    profile : list[float] długości NUM_POINTS — wartości współczynnika skali ∈ [0, 3]

    Zwraca
    ------
    np.ndarray kształtu (N,) — nowe współrzędne po deformacji

    Właściwości matematyczne
    ------------------------
    - Gdy profile ≡ 1.0 → wynik == coords (tożsamość)
    - Całkowita długość osi po deformacji = (hi - lo) * mean(profile)
    - Ciągłość: kolejność wierzchołków wzdłuż osi jest zachowana (profil ≥ 0)
    """
    coords = np.asarray(coords, dtype=float)
    lo = float(coords.min())
    hi = float(coords.max())

    # oś zdegenerowana — wszystkie wierzchołki w tej samej płaszczyźnie
    if hi - lo < 1e-12:
        return coords.copy()

    n_pts = len(profile)
    # węzły presetu równomiernie rozłożone w [0, 1]
    nodes = np.linspace(0.0, 1.0, n_pts)

    # gęsta siatka próbkowania: (NUM_SECTIONS * SAMPLES_PER_SECTION) + 1 punktów
    n_samples = NUM_SECTIONS * SAMPLES_PER_SECTION + 1
    s = np.linspace(0.0, 1.0, n_samples)
    ds = 1.0 / (n_samples - 1)

    # interpolacja profilu na gęstej siatce
    f_dense = np.interp(s, nodes, np.asarray(profile, dtype=float))

    # całka trapezoidalna: G_raw[0] = 0, G_raw[i] = sum((f[k-1]+f[k])/2 * ds)
    G_raw = np.zeros(n_samples)
    G_raw[1:] = np.cumsum((f_dense[:-1] + f_dense[1:]) * 0.5) * ds

    # normalizacja: G(1) = mean(profile) tak aby długość osi = (hi-lo)*mean(f)
    g_end = G_raw[-1]
    mean_f = float(np.mean(f_dense))
    if g_end > 1e-12:
        G_norm = G_raw * (mean_f / g_end)
    else:
        # profil zerowy — wszystkie wierzchołki do lo
        return np.full_like(coords, lo)

    # znormalizowana pozycja każdego wierzchołka t ∈ [0, 1]
    t = (coords - lo) / (hi - lo)
    t = np.clip(t, 0.0, 1.0)   # bezpieczeństwo numeryczne

    # interpolacja G_norm na pozycjach wierzchołków (wektoryzowane)
    g_t = np.interp(t, s, G_norm)

    # mapowanie z powrotem na współrzędne bezwzględne
    return lo + (hi - lo) * g_t


# ---------------------------------------------------------------------------
# GŁÓWNA FUNKCJA DEFORMACJI
# ---------------------------------------------------------------------------

def deform_mesh(
    mesh: trimesh.Trimesh,
    profiles: dict[str, list[float]],
    taper_axis: str | None = None,
) -> trimesh.Trimesh:
    """
    Deformuje siatkę kumulatywnym rozciąganiem wzdłuż osi X, Y, Z.

    Zwraca KOPIĘ siatki z zmodyfikowanymi wyłącznie współrzędnymi wierzchołków.
    Topologia (indeksy trójkątów) pozostaje niezmieniona.

    Skrót tożsamości: gdy wszystkie profile == 1.0, zwraca ORYGINALNY obiekt
    bez kopiowania (O(1)).

    Kolejność osi: X → Y → Z (deterministyczna, REQ-076).
    """
    if taper_axis in AXES:
        return taper_mesh(mesh, profiles, taper_axis)

    # skrót tożsamości — O(1), bez alokacji
    if _is_identity(profiles):
        return mesh

    result = mesh.copy()
    vertices = np.array(result.vertices, dtype=float)   # kopia (N×3)

    # kolejność osi: X(0) → Y(1) → Z(2)
    for ax in AXES:
        prof = profiles.get(ax, identity_profile())
        axis_idx = _AXIS_IDX[ax]
        vertices[:, axis_idx] = _cumulative_stretch_axis(
            vertices[:, axis_idx], prof
        )

    result.vertices = vertices
    return result


def taper_mesh(mesh: trimesh.Trimesh, profiles: dict[str, list[float]], axis: str) -> trimesh.Trimesh:
    """Zmienia promień przekrojów prostopadłych do osi bez wyginania środka bryły."""
    axis_idx = _AXIS_IDX[axis]
    profile = profiles.get(axis, identity_profile())
    result = mesh.copy()
    vertices = np.asarray(result.vertices, dtype=float).copy()
    coords = vertices[:, axis_idx]
    lo, hi = float(coords.min()), float(coords.max())
    if hi - lo < 1e-12:
        return result
    t = np.clip((coords - lo) / (hi - lo), 0.0, 1.0)
    scale = np.interp(t, np.linspace(0.0, 1.0, len(profile)), np.asarray(profile, dtype=float))
    center = np.mean(vertices, axis=0)
    for idx in range(3):
        if idx != axis_idx:
            vertices[:, idx] = center[idx] + (vertices[:, idx] - center[idx]) * scale
    result.vertices = vertices
    return result


# ---------------------------------------------------------------------------
# POLE ODKSZTAŁCEŃ (dla mapy ciepła)
# ---------------------------------------------------------------------------

def stretch_field(
    mesh: trimesh.Trimesh,
    profiles: dict[str, list[float]],
) -> np.ndarray:
    """
    Oblicza lokalny współczynnik skali per wierzchołek jako iloczyn
    interpolowanych wartości profilu dla każdej aktywnej osi.

    Zwraca np.ndarray kształtu (N_vertices,):
      > 1.0 = rozciąganie (czerwony w coolwarm)
      < 1.0 = ściskanie  (niebieski w coolwarm)
      = 1.0 = brak zmiany (biały w coolwarm)

    UWAGA: To jest interpolacja bezpośrednia (NIE całka) — pokazuje lokalny
    współczynnik skali, nie kumulatywne przesunięcie.
    """
    vertices = np.asarray(mesh.vertices, dtype=float)  # (N, 3)
    n = len(vertices)
    field = np.ones(n, dtype=float)

    nodes = np.linspace(0.0, 1.0, NUM_POINTS)

    for ax in AXES:
        prof = np.asarray(profiles.get(ax, identity_profile()), dtype=float)
        ax_idx = _AXIS_IDX[ax]
        coords = vertices[:, ax_idx]
        lo = float(coords.min())
        hi = float(coords.max())

        if hi - lo < 1e-12:
            continue   # oś zdegenerowana — nie wpływa na iloczyn

        t = np.clip((coords - lo) / (hi - lo), 0.0, 1.0)
        f_interp = np.interp(t, nodes, prof)
        field *= f_interp

    return field


# ---------------------------------------------------------------------------
# AUTO-WYRÓWNANIE (najdłuższa oś → Z, podstawa na Z=0)
# ---------------------------------------------------------------------------

def align_mesh(mesh: trimesh.Trimesh) -> trimesh.Trimesh:
    """
    Automatycznie wyrównuje siatkę:

    1. Najdłuższa oś główna (PCA wierzchołków) staje się osią Z.
    2. Druga oś główna staje się X, najkrótsza Y; jeśli istnieje dominująca
       duża płaszczyzna boczna, obrót wokół Z ustawia jej normalną wzdłuż +X.
    3. Szerszy koniec bryły (podstawa, np. dno wazonu) trafia do Z=0,
       a bryła rośnie w kierunku +Z.
    4. Środek podstawy staje się początkiem układu (X=0, Y=0).

    Zwraca KOPIĘ siatki (oryginał bez zmian). Przy zdegenerowanej geometrii
    zwraca niezmienioną kopię.
    """
    result = mesh.copy()
    vertices = np.asarray(result.vertices, dtype=float)
    if len(vertices) < 4:
        return result

    # --- 1/2. PCA: najdłuższa oś → Z ---
    centered = vertices - vertices.mean(axis=0)
    try:
        cov = centered.T @ centered
        eigvals, eigvecs = np.linalg.eigh(cov)
    except np.linalg.LinAlgError:
        return result
    order = np.argsort(eigvals)[::-1]           # malejąco: [najdłuższa, środkowa, najkrótsza]
    
    # Sprawdź rzeczywiste extenty wzdłuż każdego wektora własnego
    # (ważne dla asymetrycznych brył)
    extents_along_pca = []
    for i in order:
        proj = np.dot(vertices, eigvecs[:, i])
        extent = proj.max() - proj.min()
        extents_along_pca.append(extent)
    
    # Jeśli inny kierunek ma wyraźnie większy extent, zmień porządek  
    max_extent_idx = np.argmax(extents_along_pca)
    if max_extent_idx > 0:  # jeśli nie pierwszy
        # Zmień porządek: największy extent na pozycję 0 (będzie Z)
        new_order = np.array([order[max_extent_idx],
                             order[(max_extent_idx + 1) % 3],
                             order[(max_extent_idx + 2) % 3]])
        order = new_order
    
    basis = np.column_stack([
        eigvecs[:, order[1]],                   # nowa oś X (druga co do extents)
        eigvecs[:, order[2]],                   # nowa oś Y (trzecia co do extents)
        eigvecs[:, order[0]],                   # nowa oś Z (największy extent)
    ])
    if np.linalg.det(basis) < 0.0:
        basis[:, 1] *= -1.0                     # wymuś obrót właściwy (bez odbicia)

    rot = np.eye(4)
    rot[:3, :3] = basis.T                       # projekcja współrzędnych na nowe osie
    result.apply_transform(rot)

    # --- 3. szerszy koniec (podstawa) → Z=0 ---
    verts = np.asarray(result.vertices, dtype=float)
    z = verts[:, 2]
    z_lo, z_hi = float(z.min()), float(z.max())
    if z_hi - z_lo < 1e-12:
        return result
    n_bins = 24
    bin_idx = np.clip(((z - z_lo) / (z_hi - z_lo) * n_bins).astype(int), 0, n_bins - 1)
    r2 = verts[:, 0] ** 2 + verts[:, 1] ** 2
    spread = np.zeros(n_bins)
    counts = np.zeros(n_bins)
    np.add.at(spread, bin_idx, r2)
    np.add.at(counts, bin_idx, 1.0)
    valid = counts > 0
    mean_spread = np.zeros(n_bins)
    mean_spread[valid] = spread[valid] / counts[valid]
    # Pobierz większą część (dolną i górną 1/3 zamiast 1/8)
    edge = max(3, n_bins // 3)
    bottom_spread = float(np.mean(mean_spread[:edge]))
    top_spread = float(np.mean(mean_spread[-edge:]))
    if top_spread > bottom_spread * 1.15:  # tylko flip jeśli górna jest wyraźnie szersza (>15%)
        result.apply_transform(rotation_matrix(np.pi, [1.0, 0.0, 0.0]))

    # --- 2b. dominująca duża płaszczyzna boczna → normalna wzdłuż +X ---
    try:
        normals = np.asarray(result.face_normals, dtype=float)
        areas = np.asarray(result.area_faces, dtype=float)
    except Exception:
        normals = np.zeros((0, 3))
        areas = np.zeros(0)
    if len(normals) and float(areas.sum()) > 0.0:
        in_plane = normals[:, :2]
        in_plane_norm = np.linalg.norm(in_plane, axis=1)
        mask = in_plane_norm > 0.3              # tylko ściany mniej więcej pionowe
        if mask.any():
            angles = np.mod(np.arctan2(in_plane[mask, 1], in_plane[mask, 0]), np.pi)
            weights = areas[mask] * in_plane_norm[mask]
            n_angle_bins = 36
            angle_bins = np.clip((angles / np.pi * n_angle_bins).astype(int), 0, n_angle_bins - 1)
            hist = np.zeros(n_angle_bins)
            np.add.at(hist, angle_bins, weights)
            total = float(hist.sum())
            best = int(np.argmax(hist))
            if total > 0.0 and hist[best] / total >= 0.35:
                theta = (best + 0.5) * np.pi / n_angle_bins
                result.apply_transform(rotation_matrix(-theta, [0.0, 0.0, 1.0]))

    # --- 4. zero w środku podstawy ---
    verts = np.asarray(result.vertices, dtype=float)
    z = verts[:, 2]
    z_lo, z_hi = float(z.min()), float(z.max())
    span = max(z_hi - z_lo, 1e-12)
    base_mask = z <= z_lo + 0.1 * span
    base_pts = verts[base_mask] if base_mask.any() else verts
    base_center = base_pts[:, :2].mean(axis=0)
    result.apply_transform(translation_matrix([-base_center[0], -base_center[1], -z_lo]))
    return result


# ---------------------------------------------------------------------------
# ROZMIARY SEKCJI (pomiar „suwmiarką" dla equalizera)
# ---------------------------------------------------------------------------

def section_diameters(
    mesh: trimesh.Trimesh,
    axis: str,
    n_bins: int,
    n_angles: int = 8,
) -> list[float]:
    """
    Zwraca maksymalną szerokość przekroju (mm) prostopadłego do osi `axis`
    dla każdego z `n_bins` równych sektorów wzdłuż tej osi.

    Pomiar jak suwmiarką: przekrój rzutowany jest na płaszczyznę prostopadłą
    do osi i dla `n_angles` kierunków (co π/n_angles) liczony jest rozstęp
    rzutów wierzchołków; wynik to maksimum — najszerszy wymiar sektora.
    Sektory bez wierzchołków dostają 0.0.
    """
    n_bins = max(1, int(n_bins))
    vertices = np.asarray(mesh.vertices, dtype=float)
    if len(vertices) == 0:
        return [0.0] * n_bins
    axis_idx = _AXIS_IDX[axis]
    perp_idx = [i for i in range(3) if i != axis_idx]
    coords = vertices[:, axis_idx]
    lo, hi = float(coords.min()), float(coords.max())
    span = hi - lo
    if span < 1e-12:
        bin_idx = np.zeros(len(vertices), dtype=int)
    else:
        bin_idx = np.clip(((coords - lo) / span * n_bins).astype(int), 0, n_bins - 1)
    in_plane = vertices[:, perp_idx]
    angles = np.arange(n_angles) * (np.pi / n_angles)
    directions = np.column_stack([np.cos(angles), np.sin(angles)])  # (n_angles, 2)
    sizes = [0.0] * n_bins
    for b in range(n_bins):
        pts = in_plane[bin_idx == b]
        if len(pts) < 2:
            continue
        proj = pts @ directions.T                     # (M, n_angles)
        widths = proj.max(axis=0) - proj.min(axis=0)  # szerokość w każdym kierunku
        sizes[b] = float(widths.max())
    return sizes


# ---------------------------------------------------------------------------
# PRESETY PROFILI
# ---------------------------------------------------------------------------

def _make_bell() -> list[float]:
    """Profil gaussowski — wybrzuszony środek, szczyt ≈ 2.0."""
    x = np.linspace(-2.0, 2.0, NUM_POINTS)
    g = np.exp(-x ** 2)          # wartości ∈ (e^-4, 1.0] ≈ (0.018, 1.0]
    return [float(v * 2.0) for v in g]


def _make_inv_bell() -> list[float]:
    """Odwrócony profil gaussowski — minimum w środku."""
    bell = _make_bell()
    peak = max(bell)              # ≈ 2.0
    return [float(peak - v) for v in bell]


def _ramp(start: float, end: float) -> list[float]:
    return [float(v) for v in np.linspace(start, end, NUM_POINTS)]


#: Słownik presetów: klucz → (etykieta, funkcja_generująca)
CURVE_PRESETS: dict[str, tuple[str, object]] = {
    "flat":           ("Płaski (bez zmian)",      lambda: [FACTOR_DEFAULT] * NUM_POINTS),
    "ramp_up":        ("Rampa 0→200%",             lambda: _ramp(0.0, 2.0)),
    "ramp_down":      ("Rampa 200→0%",             lambda: _ramp(2.0, 0.0)),
    "ramp_up_half":   ("Rampa 100→200%",           lambda: _ramp(1.0, 2.0)),
    "ramp_down_half": ("Rampa 200→100%",           lambda: _ramp(2.0, 1.0)),
    "bell":           ("Dzwon (wybrzuszony środek)", _make_bell),
    "inv_bell":       ("Odwrócony dzwon",          _make_inv_bell),
}


def preset_profile(key: str) -> list[float]:
    """
    Zwraca listę NUM_POINTS float dla podanego klucza presetu.
    Rzuca KeyError jeśli klucz nie istnieje.
    """
    label, fn = CURVE_PRESETS[key]
    return [float(v) for v in fn()]
