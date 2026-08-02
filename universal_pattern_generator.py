#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
universal_pattern_generator.py - Tab 2: Perforacja Powierzchni / Lamp
============================================
Panel zakładki Tab 2 (dowolna bryła zamiast tylko rury). Zawiera:
- wczytywanie dowolnej bryły i stempla z pliku (STL/OBJ/STEP/PLY),
- generowanie siatki punktów rozmieszczenia (szyk spiralny, jak w Tab 1) i rzut
  tych punktów na najbliższą powierzchnię bryły (`mesh.nearest.on_surface`),
- orientację stempla względem lokalnej normalnej powierzchni, z opcjonalnym
  uśrednianiem normalnej w zadanym promieniu (łagodniejsze ustawienie na
  nierównych powierzchniach),
- sterowanie zasięgiem wzorca wzdłuż osi (dół/góra/wysokość),
- opcjonalne skalowanie stempla w zależności od promienia,
- operację Boolean (odejmowanie stempli od bryły) z obsługą błędów per-stempel,
- eksport wyniku oraz zapis/odczyt projektu do pliku JSON.
"""
import json
import importlib.util
import math
import os
import numpy as np
import trimesh
import pyvista as pv
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QFormLayout, QScrollArea, QLabel,
    QPushButton, QComboBox, QCheckBox, QFileDialog, QMessageBox, QApplication, QFrame, QProgressBar
)
from PySide6.QtCore import Qt

from shared_core import (
    DARK_BG, DARK_PANEL, DARK_BORDER, DARK_TEXT, DARK_TEXT_DIM,
    DARK_ACCENT_RED, DARK_ACCENT_GREEN, DARK_ACCENT_BLUE, DARK_ACCENT_PURPLE,
    DARK_ACCENT_ORANGE, DARK_ACCENT_CYAN, DARK_ACCENT_YELLOW,
    DARK_INPUT_BG,
    CustomDoubleSpinBox, CustomSpinBox, CollapsibleSection, repair_mesh_for_boolean,
    ComputeWorker,
)
from pipe_mode import generate_hole_positions

# Sentinel u\u017cywany przez `_build_stamp_copy` do odr\u00f3\u017cnienia "nie podano delty, policz
# sam" od jawnego `None` (brak korekty r\u0119cznej) - nie mo\u017cna do tego u\u017cy\u0107 zwyk\u0142ego
# stringa, bo por\u00f3wnanie tablicy numpy z napisem zwraca tablic\u0119 bool, a nie skalar,
# co psuje `if manual_delta == ...` (ValueError: ambiguous truth value).
_AUTO_DELTA = object()


def compute_scale_for_radius(radius, radius_min, radius_max, scale_min, scale_max):
    """Map a radial distance to a scale factor between two bounds."""
    if radius_max <= radius_min:
        return scale_min
    if radius <= radius_min:
        return scale_min
    if radius >= radius_max:
        return scale_max
    ratio = (radius - radius_min) / (radius_max - radius_min)
    return scale_min + (scale_max - scale_min) * ratio


def check_min_spacing(placements, min_spacing):
    """Return True and the minimum offending distance when placements are too close.

    Uses a KD-tree nearest-neighbour query (O(n log n)) instead of the previous
    all-pairs Python double loop (O(n^2)), which used to take many seconds (or
    longer) for large patterns with hundreds/thousands of placements.
    """
    if min_spacing <= 0 or len(placements) < 2:
        return False, None
    points = np.array([item[0] for item in placements], dtype=float)
    if len(points) < 2:
        return False, None
    try:
        from scipy.spatial import cKDTree
        tree = cKDTree(points)
        dists, _ = tree.query(points, k=2)
        min_seen = float(np.min(dists[:, 1]))
    except Exception:
        # Awaryjny fallback (wolniejszy, ale zawsze dziala) - ta sama logika co poprzednio.
        min_seen = None
        for i in range(len(points)):
            for j in range(i + 1, len(points)):
                dist = float(np.linalg.norm(points[i] - points[j]))
                if min_seen is None or dist < min_seen:
                    min_seen = dist
    if min_seen is None:
        return False, None
    violates = min_seen < min_spacing
    return violates, (min_seen if violates else None)


def _boolean_batch_size(mesh):
    """Adaptive batch size for grouping stamps before a boolean difference,
    mirroring the approach already used successfully in shared_core.py for
    Tab 1 (fewer, larger boolean calls instead of one call per stamp)."""
    try:
        n_faces = len(mesh.faces)
    except Exception:
        return 40
    if n_faces < 100_000:
        return 80
    elif n_faces < 500_000:
        return 40
    else:
        return 15


def apply_stamps_batched(base_mesh, stamp_copies, progress_callback=None):
    """Odejmij (boolean difference) listę już przygotowanych, przetransformowanych
    kopii stempla od bryły bazowej, w partiach (batch) zamiast pojedynczo.

    Stemple w każdej partii są najpierw łączone jednym `boolean.union`, a
    dopiero potem partia jest odejmowana od wyniku jednym `boolean.difference`
    - dzięki temu liczba kosztownych wywołań silnika boolean i napraw siatki
    (`repair_mesh_for_boolean`) spada nawet kilkudziesięciokrotnie w porównaniu
    do przetwarzania stempla po stemplu. Gdy cała partia się nie powiedzie,
    stemple z niej są przetwarzane pojedynczo (jak poprzednio), więc pojedynczy
    zły stempel nadal nie przerywa całej operacji.

    Zwraca (wynikowa_bryla, liczba_zastosowanych, lista_bledow).
    """
    result = repair_mesh_for_boolean(base_mesh.copy())
    total = len(stamp_copies)
    applied = 0
    errors = []
    if total == 0:
        return result, applied, errors
    batch_size = max(1, _boolean_batch_size(result))
    processed = 0
    for start in range(0, total, batch_size):
        batch = stamp_copies[start:start + batch_size]
        batch_ok = False
        if len(batch) > 1:
            try:
                combined_batch = trimesh.boolean.union(batch, engine='manifold', check_volume=False)
            except Exception:
                combined_batch = None
            batch_to_apply = [combined_batch] if (combined_batch is not None and len(combined_batch.vertices) > 0) else batch
        else:
            batch_to_apply = batch
        try:
            candidate = trimesh.boolean.difference([result] + batch_to_apply, engine='manifold', check_volume=False)
            if candidate is None or len(candidate.vertices) == 0:
                raise ValueError("Boolean result is empty")
            result = repair_mesh_for_boolean(candidate)
            applied += len(batch)
            batch_ok = True
        except Exception:
            batch_ok = False
        if not batch_ok:
            for local_idx, stamp_copy in enumerate(batch):
                try:
                    candidate = trimesh.boolean.difference([result, stamp_copy], engine='manifold', check_volume=False)
                    if candidate is None or len(candidate.vertices) == 0:
                        raise ValueError("Boolean result is empty")
                    result = repair_mesh_for_boolean(candidate)
                    applied += 1
                except Exception as exc_single:
                    errors.append(f"Stempel #{start + local_idx + 1}: {exc_single}")
        processed += len(batch)
        if progress_callback:
            progress_callback(processed, total)
    return result, applied, errors


def resolve_pattern_span(bottom_value, top_value, fallback_height):
    """Resolve a span using explicit bottom/top values or a height fallback."""
    bottom = float(bottom_value or 0.0)
    top = float(top_value or 0.0)
    if top > bottom:
        return bottom, top, top - bottom
    if fallback_height is None:
        fallback_height = 0.0
    height = float(fallback_height)
    if height < 0.0:
        height = 0.0
    return 0.0, height, height


def smooth_path_points(points, window=5):
    """Apply a simple moving-average smoothing pass to a path row."""
    points_arr = np.asarray(points, dtype=float)
    if points_arr.ndim == 1:
        points_arr = points_arr.reshape(1, -1)
    if len(points_arr) == 0:
        return points_arr
    if window <= 1 or len(points_arr) < 3:
        return points_arr
    radius = max(1, window // 2)
    smoothed = np.empty_like(points_arr)
    for idx in range(len(points_arr)):
        lo = max(0, idx - radius)
        hi = min(len(points_arr), idx + radius + 1)
        smoothed[idx] = points_arr[lo:hi].mean(axis=0)
    return smoothed


def extract_external_surface_mesh(mesh, strict=True):
    """Keep only components that belong to the outer shell envelope.

    This is used for path/preview projection only. Internal floating geometry
    (scan artifacts, duplicate inner walls) is discarded to speed up ray/nearest
    queries and reduce jagged path artifacts caused by hitting inner surfaces.
    """
    if mesh is None:
        return None
    try:
        components = mesh.split(only_watertight=False)
    except Exception:
        return mesh
    if not components or len(components) <= 1:
        return mesh

    try:
        global_bounds = np.asarray(mesh.bounds, dtype=float)
    except Exception:
        global_bounds = None
    if global_bounds is None or global_bounds.shape != (2, 3):
        # Fallback: keep the largest connected component by area.
        try:
            return max(components, key=lambda c: float(getattr(c, "area", 0.0)))
        except Exception:
            return mesh

    global_min = global_bounds[0]
    global_max = global_bounds[1]
    global_extent = np.maximum(global_max - global_min, 1e-9)
    touch_tol = np.maximum(1e-6, global_extent * 0.02)

    outer_components = []
    outer_area = 0.0
    total_area = 0.0
    for comp in components:
        try:
            total_area += float(getattr(comp, "area", 0.0) or 0.0)
        except Exception:
            pass
        try:
            cb = np.asarray(comp.bounds, dtype=float)
            cmin = cb[0]
            cmax = cb[1]
            touches_outer_envelope = bool(
                np.any(np.abs(cmin - global_min) <= touch_tol)
                or np.any(np.abs(cmax - global_max) <= touch_tol)
            )
        except Exception:
            touches_outer_envelope = False
        if touches_outer_envelope:
            outer_components.append(comp)
            try:
                outer_area += float(getattr(comp, "area", 0.0) or 0.0)
            except Exception:
                pass

    # In strict mode we keep the original mesh when the heuristic looks too
    # aggressive. For Tab 2's working shell we can disable this guard and force
    # the outer envelope, even if the source scan is fragmented.
    if strict and total_area > 0.0 and outer_area / total_area < 0.95:
        return mesh

    if not outer_components:
        # Fallback: keep one most likely outer component.
        # Prefer largest bbox volume, then area.
        def _score(comp):
            try:
                b = np.asarray(comp.bounds, dtype=float)
                e = np.maximum(b[1] - b[0], 0.0)
                bbox_vol = float(e[0] * e[1] * e[2])
            except Exception:
                bbox_vol = 0.0
            area = float(getattr(comp, "area", 0.0) or 0.0)
            return (bbox_vol, area)

        try:
            outer_components = [max(components, key=_score)]
        except Exception:
            return mesh

    if len(outer_components) == 1:
        return outer_components[0]
    try:
        return trimesh.util.concatenate(outer_components)
    except Exception:
        return outer_components[0]


def estimate_local_surface_normals(mesh, points, neighborhood_radius):
    """Estimate a smoothed normal per point from nearby faces in the mesh."""
    if mesh is None or points is None or len(points) == 0:
        return np.zeros((0, 3), dtype=float)
    points_arr = np.asarray(points, dtype=float)
    if points_arr.ndim == 1:
        points_arr = points_arr.reshape(1, -1)
    if len(points_arr) == 0:
        return np.zeros((0, 3), dtype=float)

    default_normal = np.array([0.0, 0.0, 1.0], dtype=float)
    normals = np.tile(default_normal, (len(points_arr), 1))
    radius = float(neighborhood_radius or 0.0)

    # One batched nearest query instead of one query per point.
    try:
        nearest_result = mesh.nearest.on_surface(points_arr)
    except Exception:
        return normals

    face_hits = None
    if isinstance(nearest_result, tuple) and len(nearest_result) >= 3:
        face_hits = nearest_result[2]
    if face_hits is None:
        return normals

    try:
        face_hits = np.asarray(face_hits, dtype=int).reshape(-1)
    except Exception:
        return normals
    if len(face_hits) != len(points_arr):
        face_hits = np.resize(face_hits, len(points_arr))

    try:
        face_normals_all = np.asarray(mesh.face_normals, dtype=float)
    except Exception:
        return normals
    if len(face_normals_all) == 0:
        return normals

    valid = (face_hits >= 0) & (face_hits < len(face_normals_all))
    if not np.any(valid):
        return normals

    hit_normals = face_normals_all[face_hits[valid]]
    if hit_normals.ndim == 1:
        hit_normals = hit_normals.reshape(1, -1)
    hit_norms = np.linalg.norm(hit_normals, axis=1, keepdims=True)
    hit_normals = hit_normals / np.where(hit_norms > 1e-9, hit_norms, 1.0)
    normals[valid] = hit_normals

    if radius <= 0.0:
        return normals

    # Radius-based smoothing around triangle centroids using KD-tree.
    try:
        centroids = np.asarray(mesh.triangles_center, dtype=float)
    except Exception:
        return normals
    if len(centroids) == 0:
        return normals

    try:
        from scipy.spatial import cKDTree
        tree = cKDTree(centroids)
        query_centers = centroids[face_hits[valid]]
        neighbor_idx_lists = tree.query_ball_point(query_centers, r=radius)
    except Exception:
        return normals

    valid_positions = np.where(valid)[0]
    cache = {}
    for out_pos, hit_face_idx, neighbors in zip(valid_positions, face_hits[valid], neighbor_idx_lists):
        key = int(hit_face_idx)
        if key in cache:
            normals[out_pos] = cache[key]
            continue
        if neighbors is None or len(neighbors) == 0:
            avg = normals[out_pos]
        else:
            local_normals = face_normals_all[np.asarray(neighbors, dtype=int)]
            if local_normals.ndim == 1:
                local_normals = local_normals.reshape(1, -1)
            avg = np.mean(local_normals, axis=0)
            avg_norm = np.linalg.norm(avg)
            avg = avg / avg_norm if avg_norm > 1e-9 else default_normal
        cache[key] = avg
        normals[out_pos] = avg

    return normals


def detect_ray_backend(mesh):
    """Return best-effort information about the active trimesh ray backend."""
    info = {
        "backend": "unknown",
        "accelerated": False,
        "has_embreex": importlib.util.find_spec("embreex") is not None,
        "has_pyembree": importlib.util.find_spec("pyembree") is not None,
    }
    if mesh is None:
        return info
    try:
        intersector = mesh.ray
        cls = type(intersector)
        backend = f"{cls.__module__}.{cls.__name__}"
        info["backend"] = backend
        lowered = backend.lower()
        info["accelerated"] = any(token in lowered for token in ("embree", "pyembree", "embreex"))
    except Exception:
        pass
    return info


def prepare_mesh_for_surface_work(mesh, auto_align=False, center_on_bbox_center=False):
    """Center the mesh at origin and optionally align the longest extent to Z around the object center."""
    if mesh is None:
        return None
    prepared = mesh.copy()
    if auto_align:
        prepared = align_mesh_to_longest_extent(prepared)
    bounds = prepared.bounds
    centroid = np.array([
        (bounds[0][0] + bounds[1][0]) / 2.0,
        (bounds[0][1] + bounds[1][1]) / 2.0,
        (bounds[0][2] + bounds[1][2]) / 2.0,
    ], dtype=float)
    prepared.apply_translation(-centroid)
    if not center_on_bbox_center:
        bounds = prepared.bounds
        min_z = float(bounds[0][2])
        prepared.apply_translation([0.0, 0.0, -min_z])
    return prepared


def align_mesh_to_longest_extent(mesh):
    """Rotate the mesh so the longest extent becomes the local Z axis and keep axes orthogonal.

    Uses the true oriented (minimum-volume) bounding box first, since the object's
    real long axis is often NOT aligned with the file's X/Y/Z axes (e.g. a bottle
    modeled at an angle). Working only from the axis-aligned bounding box would
    just relabel the existing world axes without ever correcting that rotation.
    """
    if mesh is None:
        return None
    aligned = mesh.copy()
    try:
        to_origin, obb_extents = trimesh.bounds.oriented_bounds(aligned)
    except Exception:
        to_origin, obb_extents = None, None
    if (
        to_origin is not None
        and obb_extents is not None
        and len(obb_extents) == 3
        and np.isfinite(obb_extents).all()
        and np.isfinite(to_origin).all()
    ):
        aligned.apply_transform(to_origin)
        extents = np.asarray(obb_extents, dtype=float)
    else:
        extents = np.asarray(aligned.bounds[1] - aligned.bounds[0], dtype=float)
    if len(extents) != 3 or not np.isfinite(extents).all():
        return aligned
    axis_order = np.argsort(extents)[::-1]
    longest_axis = int(axis_order[0])
    second_axis = int(axis_order[1])
    third_axis = int(axis_order[2])

    old_basis = [np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0])]
    new_basis = [old_basis[second_axis], old_basis[third_axis], old_basis[longest_axis]]
    rotation_matrix = np.column_stack(new_basis).T
    rotation_matrix = np.asarray(rotation_matrix, dtype=float)
    if np.linalg.det(rotation_matrix) < 0.0:
        new_basis[1] = -new_basis[1]
        rotation_matrix = np.column_stack(new_basis).T

    transform = np.eye(4)
    transform[:3, :3] = rotation_matrix
    aligned.apply_transform(transform)
    return aligned


class SurfaceModeTab(QWidget):
    """Tab 2: Any Model Perforation z pierwszym działającym podglądem."""

    def __init__(self, plotter, log_fn, parent=None):
        super().__init__(parent)
        self.plotter = plotter
        self.log_fn = log_fn
        self.mesh = None
        self.stamp_mesh = None
        self.preview_points = []
        self.preview_normals = []
        self.result_mesh = None
        self._preview_actor_names = []
        self._last_placements = []
        self._last_path_rows = []
        self._status_text_actor_name = "surface_status_overlay"
        self._last_project_path = None
        self._is_busy = False
        self._display_mesh = None
        self._path_preview_mesh = None
        self._projection_mesh = None
        self._projection_mesh_fast = None
        self._syncing_ui = False
        self._working_stamp_base_transform = None
        self._working_stamp_actor = None
        self._working_stamp_widget = None
        self._working_stamp_halo_actor = None
        self._working_stamp_axes_actors = []
        self._working_stamp_live_name = "surface_working_stamp_live"
        self._working_stamp_halo_name = "surface_working_stamp_halo"
        self._working_stamp_axes_names = [
            "surface_working_stamp_axis_x",
            "surface_working_stamp_axis_y",
            "surface_working_stamp_axis_z",
        ]
        self._selected_path_row_ids = []
        self.stamp_position_confirmed = False
        self._working_stamp_anchor_place = "top"
        self.project_path = None
        self.mesh_path = None
        self.stamp_path = None
        self._source_mesh = None
        self._axis_actor_names = []
        self._active_worker = None
        self._pending_boolean_total = 0
        self._preview_mesh_generation_id = 0
        self._preview_busy_count = 0
        self._preview_build_workers = []
        self._mesh_load_worker = None
        self._axis_align_worker = None
        self._path_preview_worker = None
        self._surface_preview_worker = None
        self._path_preview_request_id = 0
        self._axis_align_request_id = 0
        self.setup_ui()

    def setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet(f"""
            QScrollArea {{
                background-color: {DARK_PANEL};
                border: none;
            }}
            QScrollBar:vertical {{
                background: {DARK_PANEL};
                width: 8px;
            }}
        """)

        left_panel = QWidget()
        left_panel.setStyleSheet(f"background-color: {DARK_PANEL};")
        l_layout = QVBoxLayout(left_panel)
        l_layout.setContentsMargins(10, 10, 10, 10)
        l_layout.setSpacing(10)

        intro = QLabel(
            "<b>Perforacja Powierzchni (dowolna bryła)</b><br>"
            "<span style='color:{0};font-size:11px;'>"
            "Wczytaj bryłę i stempel, ustaw szyk rozmieszczenia i wygeneruj otwory"
            " rozłożone na powierzchni bryły.</span>"
        )
        intro.setStyleSheet(f"color: {DARK_TEXT}; padding-bottom: 6px;")
        intro.setWordWrap(True)
        l_layout.addWidget(intro)

        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(8)
        self.progress_bar.setStyleSheet("""
            QProgressBar {
                border: none;
                border-radius: 4px;
                background-color: #1f2a38;
            }
            QProgressBar::chunk {
                background-color: #4fc3f7;
                border-radius: 4px;
            }
        """)
        l_layout.addWidget(self.progress_bar)

        self.notification_banner = QFrame()
        self.notification_banner.setObjectName("surface_notification_banner")
        self.notification_banner.setStyleSheet("""
            #surface_notification_banner {
                background-color: #243447;
                border: 1px solid #4a637a;
                border-radius: 8px;
                padding: 2px;
            }
        """)
        banner_layout = QVBoxLayout(self.notification_banner)
        banner_layout.setContentsMargins(10, 8, 10, 8)
        banner_layout.setSpacing(2)
        self.notification_title = QLabel("")
        self.notification_title.setStyleSheet("font-weight: bold; color: #f8f9fa;")
        self.notification_title.setWordWrap(True)
        self.notification_body = QLabel("")
        self.notification_body.setStyleSheet("color: #dce6ef; font-size: 11px;")
        self.notification_body.setWordWrap(True)
        banner_layout.addWidget(self.notification_title)
        banner_layout.addWidget(self.notification_body)
        self.notification_banner.setVisible(False)
        l_layout.addWidget(self.notification_banner)

        self.sec_mesh = CollapsibleSection("1. Bryła", color=DARK_ACCENT_RED)
        f_mesh = QFormLayout()
        f_mesh.setSpacing(6)
        self.btn_load_mesh = QPushButton("📦 Wczytaj bryłę (STL / OBJ / STEP)")
        self.btn_load_mesh.setStyleSheet(self._button_style(DARK_ACCENT_RED))
        self.btn_load_mesh.clicked.connect(self.load_mesh)
        f_mesh.addRow(self.btn_load_mesh)
        self.lbl_mesh_path = QLabel("<i>Brak wczytanej bryły</i>")
        self.lbl_mesh_path.setStyleSheet(f"color: {DARK_TEXT_DIM}; font-size: 10px;")
        self.lbl_mesh_path.setWordWrap(True)
        f_mesh.addRow("Plik:", self.lbl_mesh_path)
        self.combo_axis = QComboBox()
        self.combo_axis.addItems(["X", "Y", "Z"])
        self.combo_axis.setCurrentText("Z")
        self.combo_axis.setStyleSheet(self._combo_style())
        self.combo_axis.currentTextChanged.connect(self._on_axis_selection_changed)
        f_mesh.addRow("Oś główna:", self.combo_axis)
        self.chk_center = QCheckBox("Auto-centruj")
        self.chk_center.setChecked(True)
        self.chk_center.setStyleSheet(f"color: {DARK_TEXT};")
        f_mesh.addRow(self.chk_center)
        self.chk_edges = QCheckBox("Pokaż krawędzie siatki (edges)")
        self.chk_edges.setChecked(True)
        self.chk_edges.setStyleSheet(f"color: {DARK_TEXT};")
        self.chk_edges.stateChanged.connect(lambda _=None: self._refresh_mesh_preview())
        f_mesh.addRow(self.chk_edges)
        self.spin_mesh_opacity = CustomDoubleSpinBox()
        self.spin_mesh_opacity.setRange(0.0, 1.0)
        self.spin_mesh_opacity.setValue(0.33)
        self.spin_mesh_opacity.setSingleStep(0.05)
        self.spin_mesh_opacity.valueChanged.connect(self._refresh_mesh_preview)
        f_mesh.addRow("Przezroczystość bryły:", self.spin_mesh_opacity)
        self.btn_auto_align_axis = QPushButton("🧭 Znajdź oś Z")
        self.btn_auto_align_axis.setStyleSheet(self._button_style(DARK_ACCENT_BLUE))
        self.btn_auto_align_axis.clicked.connect(self.auto_align_mesh_axis)
        self.btn_center_camera = QPushButton("🎯 Wyśrodkuj kamerę")
        self.btn_center_camera.setStyleSheet(self._button_style(DARK_ACCENT_PURPLE))
        self.btn_center_camera.clicked.connect(self.center_camera_button)
        mesh_action_buttons_row = QWidget()
        mesh_action_buttons_layout = QHBoxLayout(mesh_action_buttons_row)
        mesh_action_buttons_layout.setContentsMargins(0, 0, 0, 0)
        mesh_action_buttons_layout.setSpacing(6)
        mesh_action_buttons_layout.addWidget(self.btn_auto_align_axis)
        mesh_action_buttons_layout.addWidget(self.btn_center_camera)
        f_mesh.addRow(mesh_action_buttons_row)
        nav_lbl = QLabel(
            f"<span style='color:{DARK_TEXT_DIM};font-size:10px;'>"
            "LPM = obrot (orbit) - Shift+LPM = przesuwanie (pan) - kolko = zoom - Ctrl+LPM = spin"
            "</span>"
        )
        nav_lbl.setWordWrap(True)
        f_mesh.addRow(nav_lbl)
        self.sec_mesh.add_layout(f_mesh)
        l_layout.addWidget(self.sec_mesh)

        self.sec_stamp = CollapsibleSection("3. Stempel i Ustawienie Bazowe", color=DARK_ACCENT_PURPLE)
        f_stamp = QFormLayout()
        f_stamp.setSpacing(6)
        self.btn_load_stamp = QPushButton("🔩 Wczytaj stempel (STL / OBJ / STEP)")
        self.btn_load_stamp.setStyleSheet(self._button_style(DARK_ACCENT_PURPLE))
        self.btn_load_stamp.clicked.connect(self.load_stamp)
        f_stamp.addRow(self.btn_load_stamp)
        self.lbl_stamp_path = QLabel("<i>Brak wczytanego stempla</i>")
        self.lbl_stamp_path.setStyleSheet(f"color: {DARK_TEXT_DIM}; font-size: 10px;")
        self.lbl_stamp_path.setWordWrap(True)
        f_stamp.addRow("Plik:", self.lbl_stamp_path)
        self.chk_align_normal = QCheckBox("Wyrównanie do normalnej powierzchni")
        self.chk_align_normal.setChecked(True)
        self.chk_align_normal.setStyleSheet(f"color: {DARK_TEXT};")
        f_stamp.addRow(self.chk_align_normal)
        self.spin_normal_smoothing = CustomDoubleSpinBox()
        self.spin_normal_smoothing.setRange(0.0, 1000.0)
        self.spin_normal_smoothing.setValue(0.0)
        self.spin_normal_smoothing.setSingleStep(0.5)
        f_stamp.addRow("Uśrednianie kierunku - promień obszaru (mm):", self.spin_normal_smoothing)
        self.spin_path_smoothing = CustomDoubleSpinBox()
        self.spin_path_smoothing.setRange(1.0, 31.0)
        self.spin_path_smoothing.setValue(7.0)
        self.spin_path_smoothing.setSingleStep(1.0)
        f_stamp.addRow("Wygładzenie ścieżek (okno punktów):", self.spin_path_smoothing)
        self.spin_normal_offset = CustomDoubleSpinBox()
        self.spin_normal_offset.setRange(-100.0, 100.0)
        self.spin_normal_offset.setValue(0.0)
        self.spin_normal_offset.setSingleStep(0.5)
        f_stamp.addRow("Zagłębienie / odsunięcie od powierzchni (mm):", self.spin_normal_offset)
        self.btn_activate_stamp_widget = QPushButton("✋ Aktywuj ręcznie")
        self.btn_activate_stamp_widget.setStyleSheet(self._button_style(DARK_ACCENT_GREEN))
        self.btn_activate_stamp_widget.clicked.connect(self.start_working_stamp_widget)
        f_stamp.addRow(self.btn_activate_stamp_widget)
        self.btn_save_stamp_position = QPushButton("💾 Zapisz pozycję stempla")
        self.btn_save_stamp_position.setStyleSheet(self._button_style(DARK_ACCENT_BLUE))
        self.btn_save_stamp_position.clicked.connect(self.confirm_working_stamp_position)
        f_stamp.addRow(self.btn_save_stamp_position)
        self.spin_stamp_x = CustomDoubleSpinBox()
        self.spin_stamp_x.setRange(-100000.0, 100000.0)
        self.spin_stamp_x.setValue(0.0)
        self.spin_stamp_x.setSingleStep(1.0)
        self.spin_stamp_x.valueChanged.connect(self._on_working_stamp_pose_changed)
        f_stamp.addRow("Pozycja X (mm):", self.spin_stamp_x)
        self.spin_stamp_y = CustomDoubleSpinBox()
        self.spin_stamp_y.setRange(-100000.0, 100000.0)
        self.spin_stamp_y.setValue(0.0)
        self.spin_stamp_y.setSingleStep(1.0)
        self.spin_stamp_y.valueChanged.connect(self._on_working_stamp_pose_changed)
        f_stamp.addRow("Pozycja Y (mm):", self.spin_stamp_y)
        self.spin_stamp_z = CustomDoubleSpinBox()
        self.spin_stamp_z.setRange(-100000.0, 100000.0)
        self.spin_stamp_z.setValue(0.0)
        self.spin_stamp_z.setSingleStep(1.0)
        self.spin_stamp_z.valueChanged.connect(self._on_working_stamp_pose_changed)
        f_stamp.addRow("Pozycja Z (mm):", self.spin_stamp_z)
        self.spin_stamp_rx = CustomDoubleSpinBox()
        self.spin_stamp_rx.setRange(-360.0, 360.0)
        self.spin_stamp_rx.setValue(0.0)
        self.spin_stamp_rx.setSingleStep(1.0)
        self.spin_stamp_rx.valueChanged.connect(self._on_working_stamp_pose_changed)
        f_stamp.addRow("Obrót RX (st):", self.spin_stamp_rx)
        self.spin_stamp_ry = CustomDoubleSpinBox()
        self.spin_stamp_ry.setRange(-360.0, 360.0)
        self.spin_stamp_ry.setValue(0.0)
        self.spin_stamp_ry.setSingleStep(1.0)
        self.spin_stamp_ry.valueChanged.connect(self._on_working_stamp_pose_changed)
        f_stamp.addRow("Obrót RY (st):", self.spin_stamp_ry)
        self.spin_stamp_rz = CustomDoubleSpinBox()
        self.spin_stamp_rz.setRange(-360.0, 360.0)
        self.spin_stamp_rz.setValue(0.0)
        self.spin_stamp_rz.setSingleStep(1.0)
        self.spin_stamp_rz.valueChanged.connect(self._on_working_stamp_pose_changed)
        f_stamp.addRow("Obrót RZ (st):", self.spin_stamp_rz)
        self.btn_place_stamp_top = QPushButton("⬆️ Góra")
        self.btn_place_stamp_top.setStyleSheet(self._button_style(DARK_ACCENT_GREEN))
        self.btn_place_stamp_top.clicked.connect(lambda: self.place_working_stamp("top"))
        self.btn_place_stamp_bottom = QPushButton("⬇️ Dół")
        self.btn_place_stamp_bottom.setStyleSheet(self._button_style(DARK_ACCENT_ORANGE))
        self.btn_place_stamp_bottom.clicked.connect(lambda: self.place_working_stamp("bottom"))
        self.btn_reset_stamp_pose = QPushButton("↺ Reset")
        self.btn_reset_stamp_pose.setStyleSheet(self._button_style(DARK_ACCENT_RED))
        self.btn_reset_stamp_pose.clicked.connect(self.reset_working_stamp_pose)
        stamp_anchor_buttons_row = QWidget()
        stamp_anchor_buttons_layout = QHBoxLayout(stamp_anchor_buttons_row)
        stamp_anchor_buttons_layout.setContentsMargins(0, 0, 0, 0)
        stamp_anchor_buttons_layout.setSpacing(6)
        stamp_anchor_buttons_layout.addWidget(self.btn_place_stamp_top)
        stamp_anchor_buttons_layout.addWidget(self.btn_place_stamp_bottom)
        stamp_anchor_buttons_layout.addWidget(self.btn_reset_stamp_pose)
        f_stamp.addRow(stamp_anchor_buttons_row)
        self.btn_save_stamp_settings = QPushButton("💾 Zapisz ustawienie stempla (JSON)")
        self.btn_save_stamp_settings.setStyleSheet(self._button_style(DARK_ACCENT_BLUE))
        self.btn_save_stamp_settings.clicked.connect(self.save_stamp_settings_json)
        f_stamp.addRow(self.btn_save_stamp_settings)
        self.btn_load_stamp_settings = QPushButton("📂 Wczytaj ustawienie stempla (JSON)")
        self.btn_load_stamp_settings.setStyleSheet(self._button_style(DARK_ACCENT_ORANGE))
        self.btn_load_stamp_settings.clicked.connect(self.load_stamp_settings_json)
        f_stamp.addRow(self.btn_load_stamp_settings)
        self.chk_scale = QCheckBox("Włącz skalowanie wg promienia")
        self.chk_scale.setChecked(False)
        self.chk_scale.setStyleSheet(f"color: {DARK_TEXT};")
        f_stamp.addRow(self.chk_scale)
        self.spin_scale_min = CustomDoubleSpinBox()
        self.spin_scale_min.setRange(0.1, 5.0)
        self.spin_scale_min.setValue(0.5)
        f_stamp.addRow("Skala minimalna:", self.spin_scale_min)
        self.spin_scale_max = CustomDoubleSpinBox()
        self.spin_scale_max.setRange(0.1, 5.0)
        self.spin_scale_max.setValue(1.5)
        f_stamp.addRow("Skala maksymalna:", self.spin_scale_max)
        stamp_hint = QLabel(
            f"<span style='color:{DARK_TEXT_DIM};font-size:9px;'>"
            "Po wygenerowaniu ścieżki wybierz rząd, ustaw stempel na górze/dole, popraw ręcznie i zapisz pozycję."
            "</span>"
        )
        stamp_hint.setWordWrap(True)
        f_stamp.addRow(stamp_hint)
        self.sec_stamp.add_layout(f_stamp)

        self.sec_pattern = CollapsibleSection("2. Szyk i Ścieżka na Powierzchni", color=DARK_ACCENT_GREEN)
        f_pattern = QFormLayout()
        f_pattern.setSpacing(6)
        self.spin_work_radius = CustomDoubleSpinBox()
        self.spin_work_radius.setRange(1.0, 10000.0)
        self.spin_work_radius.setValue(500.0)
        f_pattern.addRow("Promień bazowy szyku (mm):", self.spin_work_radius)
        self.spin_pattern_bottom = CustomDoubleSpinBox()
        self.spin_pattern_bottom.setRange(-10000.0, 10000.0)
        self.spin_pattern_bottom.setValue(0.0)
        self.spin_pattern_bottom.setSingleStep(1.0)
        f_pattern.addRow("Początek wzorca - dół (mm):", self.spin_pattern_bottom)
        self.spin_pattern_top = CustomDoubleSpinBox()
        self.spin_pattern_top.setRange(-10000.0, 10000.0)
        self.spin_pattern_top.setValue(0.0)
        self.spin_pattern_top.setSingleStep(1.0)
        f_pattern.addRow("Koniec wzorca - góra (mm):", self.spin_pattern_top)
        self.spin_pattern_height = CustomDoubleSpinBox()
        self.spin_pattern_height.setRange(0.0, 10000.0)
        self.spin_pattern_height.setValue(100.0)
        self.spin_pattern_height.setSingleStep(1.0)
        f_pattern.addRow("Wysokość wzorca (gdy dół/góra = 0, mm):", self.spin_pattern_height)
        self.spin_path_preview_density = CustomDoubleSpinBox()
        self.spin_path_preview_density.setRange(1.0, 100.0)
        self.spin_path_preview_density.setValue(10.0)
        self.spin_path_preview_density.setSingleStep(1.0)
        f_pattern.addRow("Gęstość podglądu ścieżki (%):", self.spin_path_preview_density)
        self.spin_pitch = CustomDoubleSpinBox()
        self.spin_pitch.setRange(0.1, 1000.0)
        self.spin_pitch.setValue(800.0)
        f_pattern.addRow("Skok spirali (mm):", self.spin_pitch)
        self.spin_rows = CustomSpinBox()
        self.spin_rows.setRange(1, 50)
        self.spin_rows.setValue(3)
        f_pattern.addRow("Liczba rzędów:", self.spin_rows)
        self.spin_count = CustomSpinBox()
        self.spin_count.setRange(1, 1000)
        self.spin_count.setValue(45)
        f_pattern.addRow("Stemple na rząd:", self.spin_count)
        self.spin_row_angle_offset = CustomDoubleSpinBox()
        self.spin_row_angle_offset.setRange(-360.0, 360.0)
        self.spin_row_angle_offset.setValue(45.0)
        f_pattern.addRow("Kąt między rzędami:", self.spin_row_angle_offset)
        self.chk_min_spacing = QCheckBox("Ostrzeżenie o minimalnym odstępie")
        self.chk_min_spacing.setChecked(True)
        self.chk_min_spacing.setStyleSheet(f"color: {DARK_TEXT};")
        f_pattern.addRow(self.chk_min_spacing)
        self.spin_min_spacing = CustomDoubleSpinBox()
        self.spin_min_spacing.setRange(0.1, 1000.0)
        self.spin_min_spacing.setValue(5.0)
        self.spin_min_spacing.setSingleStep(0.5)
        f_pattern.addRow("Min. odstęp (mm):", self.spin_min_spacing)
        self.combo_path_row = QComboBox()
        self.combo_path_row.setStyleSheet(self._combo_style())
        self.combo_path_row.currentIndexChanged.connect(lambda _=None: self.update_status())
        f_pattern.addRow("Rząd ścieżki do ustawienia stempla:", self.combo_path_row)
        self.btn_preview_path = QPushButton("🧵 Podgląd Ścieżki Szyku (Linia)")
        self.btn_preview_path.setStyleSheet(self._button_style(DARK_ACCENT_GREEN))
        self.btn_preview_path.clicked.connect(self.preview_surface_path)
        f_pattern.addRow(self.btn_preview_path)
        self.sec_pattern.add_layout(f_pattern)
        l_layout.addWidget(self.sec_pattern)
        l_layout.addWidget(self.sec_stamp)

        self.sec_actions = CollapsibleSection("4. Operacje i Eksport", color=DARK_ACCENT_CYAN)
        f_actions = QFormLayout()
        f_actions.setSpacing(6)
        self.btn_preview = QPushButton("👁️ Generuj Finalny Podgląd Stempli")
        self.btn_preview.setStyleSheet(self._button_style(DARK_ACCENT_GREEN))
        self.btn_preview.clicked.connect(self.preview_surface)
        f_actions.addRow(self.btn_preview)
        self.btn_boolean = QPushButton("🔨 WYKONAJ OPERACJĘ BOOLEAN")
        self.btn_boolean.setStyleSheet(self._button_style(DARK_ACCENT_GREEN))
        self.btn_boolean.clicked.connect(self.perform_boolean)
        f_actions.addRow(self.btn_boolean)
        self.btn_export = QPushButton("📤 Eksportuj Wynik (STL / OBJ)")
        self.btn_export.setStyleSheet(self._button_style(DARK_ACCENT_CYAN))
        self.btn_export.clicked.connect(self.export_result)
        f_actions.addRow(self.btn_export)
        self.sec_actions.add_layout(f_actions)
        l_layout.addWidget(self.sec_actions)

        self.sec_manage = CollapsibleSection("5. Projekt i Sesja", color=DARK_ACCENT_YELLOW)
        f_manage = QFormLayout()
        f_manage.setSpacing(6)
        self.btn_save = QPushButton("💾 Zapisz Projekt (JSON)")
        self.btn_save.setStyleSheet(self._button_style(DARK_ACCENT_YELLOW))
        self.btn_save.clicked.connect(self.save_project)
        f_manage.addRow(self.btn_save)
        self.btn_load = QPushButton("📂 Wczytaj Projekt (JSON)")
        self.btn_load.setStyleSheet(self._button_style(DARK_ACCENT_BLUE))
        self.btn_load.clicked.connect(self.load_project)
        f_manage.addRow(self.btn_load)
        self.lbl_project_path = QLabel("<i>Brak zapisanego projektu</i>")
        self.lbl_project_path.setStyleSheet(f"color: {DARK_TEXT_DIM}; font-size: 10px;")
        self.lbl_project_path.setWordWrap(True)
        f_manage.addRow(self.lbl_project_path)
        self.btn_new_session = QPushButton("♻️ Nowa Sesja (Reset)")
        self.btn_new_session.setStyleSheet(self._button_style(DARK_ACCENT_YELLOW))
        self.btn_new_session.clicked.connect(self.new_session)
        f_manage.addRow(self.btn_new_session)
        session_hint = QLabel(
            f"<span style='color:{DARK_TEXT_DIM};font-size:9px;'>"
            "Usuwa wczytaną bryłę i stempel, czyści podgląd/wynik i przywraca parametry domyślne."
            "</span>"
        )
        session_hint.setWordWrap(True)
        f_manage.addRow(session_hint)
        self.sec_manage.add_layout(f_manage)
        l_layout.addWidget(self.sec_manage)

        self.sections = [
            self.sec_mesh, self.sec_pattern, self.sec_stamp,
            self.sec_actions, self.sec_manage,
        ]
        for sec in self.sections:
            sec.toggled_signal.connect(self._on_section_toggled)

        scroll.setWidget(left_panel)
        layout.addWidget(scroll)
        self.open_section(self.sec_mesh)
        self.update_status()

    def _on_section_toggled(self, section, is_open):
        if is_open:
            for sec in self.sections:
                if sec is not section:
                    sec.set_collapsed(True)
        self.update_status()

    def open_section(self, section_to_open):
        for sec in self.sections:
            sec.set_collapsed(sec is not section_to_open)
        self.update_status()

    def log(self, text):
        if self.log_fn is not None:
            self.log_fn(text)

    def _log_ray_backend_status(self):
        info = detect_ray_backend(self.mesh)
        backend = info.get("backend", "unknown")
        if info.get("accelerated"):
            self.log(f"[Tab 2] Ray backend: {backend} (akcelerowany Embree/Embreex).")
            return
        if info.get("has_embreex") or info.get("has_pyembree"):
            self.log(
                f"[Tab 2] Ray backend: {backend} (brak aktywnej akceleracji mimo zainstalowanego pakietu embree)."
            )
            return
        self.log(
            f"[Tab 2] Ray backend: {backend} (wolniejszy fallback). "
            "Aby przyspieszyć rzutowanie, zainstaluj 'embreex' w aktywnym środowisku Python."
        )

    def _set_top_notification(self, title, body, tone="info"):
        colors = {
            "info": ("#243447", "#dce6ef", "#4a637a"),
            "success": ("#1f4e3d", "#eaf8f2", "#2f6b4d"),
            "warning": ("#5f4010", "#fff4d6", "#8a6a1c"),
            "error": ("#5c1d1d", "#ffe1e1", "#8b2e2e"),
        }
        bg, fg, border = colors.get(tone, colors["info"])
        self.notification_banner.setStyleSheet(f"""
            #surface_notification_banner {{
                background-color: {bg};
                border: 1px solid {border};
                border-radius: 8px;
                padding: 2px;
            }}
            #surface_notification_banner QLabel {{
                color: {fg};
            }}
        """)
        self.notification_title.setText(title)
        self.notification_body.setText(body)

    def _update_status_overlay(self, text, color=None, font_size=12):
        if self.plotter is None:
            return
        if color is None:
            color = DARK_ACCENT_RED
        try:
            self.plotter.remove_actor(self._status_text_actor_name, render=False)
        except Exception:
            pass
        if not text:
            return
        try:
            win_w, win_h = self.plotter.window_size
        except Exception:
            win_w, win_h = 1200, 800
        win_w = max(int(win_w or 1200), 200)
        win_h = max(int(win_h or 800), 150)
        est_char_w_px = font_size * 0.55
        est_text_w_px = est_char_w_px * max(len(text), 1)
        max_allowed_w_px = win_w * 0.90
        eff_font_size = font_size
        if est_text_w_px > max_allowed_w_px and len(text) > 0:
            scale = max_allowed_w_px / est_text_w_px
            eff_font_size = max(8, int(font_size * scale))
        actor = self.plotter.add_text(
            text,
            position=(0.5, 0.97),
            viewport=True,
            font_size=eff_font_size,
            color=color,
            shadow=False,
            name=self._status_text_actor_name,
        )
        try:
            text_prop = actor.GetTextProperty()
            text_prop.SetJustificationToCentered()
            text_prop.SetVerticalJustificationToTop()
        except Exception:
            pass
        self.plotter.render()

    def update_status(self):
        if self._is_busy:
            title = "⏳ Trwa obliczanie"
            body = "Kompletowanie ścieżki, podglądu lub operacji Boolean."
            self._set_top_notification(title, body, tone="warning")
            self._update_status_overlay("⏳ CZEKAJ... trwa obliczanie", color=DARK_ACCENT_ORANGE, font_size=14)
            return
        active_section = None
        for section in self.sections:
            if section.header.isChecked():
                active_section = section
                break

        if self.result_mesh is not None:
            if active_section is self.sec_actions:
                title = "Krok 6 — Gotowe"
                body = "Wynik jest gotowy. Teraz wyeksportuj model przyciskiem 'Eksportuj Wynik (STL / OBJ)'."
                text = "Krok 6: Wynik jest gotowy. Teraz wyeksportuj model przyciskiem 'Eksportuj Wynik (STL / OBJ)'."
            elif active_section is self.sec_manage:
                title = "Krok 6 — Gotowe"
                body = "Wynik jest gotowy. Możesz zapisać projekt lub rozpocząć nową sesję."
                text = "Krok 6: Wynik jest gotowy. Możesz zapisać projekt lub rozpocząć nową sesję."
            else:
                title = "Krok 6 — Gotowe"
                body = "Operacja zakończona. Otwórz '4. Operacje i Eksport' lub '5. Projekt i Sesja', aby kontynuować."
                text = "Krok 6: Operacja zakończona. Otwórz '4. Operacje i Eksport' aby wyeksportować wynik albo '5. Projekt i Sesja' aby zapisać ustawienia."
            color = DARK_ACCENT_CYAN
            tone = "success"
        elif self.mesh is None:
            if active_section is self.sec_mesh:
                title = "Krok 1 — Bryła"
                body = "Wczytaj bryłę, ustaw oś główną i zdecyduj czy włączyć auto-centrowanie."
                text = "Krok 1: Wczytaj bryłę, ustaw oś główną i zdecyduj czy włączyć auto-centrowanie."
            else:
                title = "Krok 1 — Bryła"
                body = "Zacznij od sekcji '1. Bryła' — bez wczytanej bryły dalsze kroki są zablokowane."
                text = "Krok 1: Zacznij od sekcji '1. Bryła' - bez wczytanej bryły dalsze kroki są zablokowane."
            color = DARK_ACCENT_RED
            tone = "error"
        elif not self._last_path_rows:
            if active_section is self.sec_pattern:
                title = "Krok 2 — Szyk"
                body = "Ustaw zasięg i gęstość wzorca, a potem wygeneruj ścieżkę szyku na powierzchni."
                text = "Krok 2: Ustaw zasięg i gęstość wzorca, a potem wygeneruj samą ścieżkę szyku na powierzchni."
            else:
                title = "Krok 2 — Szyk"
                body = "Bryła jest gotowa. Otwórz '2. Szyk i Ścieżka na Powierzchni' i wygeneruj przebieg ścieżki."
                text = "Krok 2: Bryła jest gotowa. Otwórz '2. Szyk i Ścieżka na Powierzchni' i wygeneruj przebieg ścieżki."
            color = DARK_ACCENT_GREEN
            tone = "success"
        elif self.stamp_mesh is None:
            if active_section is self.sec_stamp:
                title = "Krok 3 — Stempel"
                body = "Wczytaj stempel, ustaw go na górze lub dole wybranego rzędu, a potem popraw ręcznie."
                text = "Krok 3: Wczytaj stempel, ustaw go na górze lub dole wybranego rzędu, a potem popraw ręcznie."
                color = DARK_ACCENT_PURPLE
                tone = "warning"
            elif active_section is self.sec_pattern:
                title = "Krok 3 — Stempel"
                body = "Ścieżka jest gotowa. Teraz przejdź do '3. Stempel i Ustawienie Bazowe' i wczytaj stempel."
                text = "Krok 3: Ścieżka jest gotowa. Teraz przejdź do '3. Stempel i Ustawienie Bazowe' i wczytaj stempel."
                color = DARK_ACCENT_GREEN
                tone = "success"
            else:
                title = "Krok 3 — Stempel"
                body = "Masz już ścieżkę. Następny krok to wczytanie stempla i ustawienie go na wybranym rzędzie."
                text = "Krok 3: Masz już ścieżkę. Następny krok to wczytanie stempla i ustawienie go na wybranym rzędzie."
                color = DARK_ACCENT_PURPLE
                tone = "warning"
        elif not self.stamp_position_confirmed:
            if active_section is self.sec_stamp:
                title = "Krok 3 — Stempel"
                body = "Wybierz rząd ścieżki, ustaw stempel na górze lub dole, użyj 'Aktywuj ręcznie', a potem kliknij '💾 Zapisz pozycję stempla'."
                text = "Krok 3: Wybierz rząd ścieżki, ustaw stempel na górze/dole, użyj 'Aktywuj ręcznie', a potem kliknij '💾 Zapisz pozycję stempla'."
                color = DARK_ACCENT_PURPLE
                tone = "warning"
            elif active_section is self.sec_actions:
                title = "Krok 4 — Pozycja bazowa"
                body = "Najpierw zapisz pozycję bazową stempla w sekcji '3. Stempel i Ustawienie Bazowe'."
                text = "Krok 4: Najpierw zapisz pozycję bazową stempla w sekcji '3. Stempel i Ustawienie Bazowe'."
                color = DARK_ACCENT_CYAN
                tone = "warning"
            else:
                title = "Krok 3 — Stempel"
                body = "Ścieżka jest gotowa, ale pozycja bazowa stempla nie została jeszcze zapisana."
                text = "Krok 3: Ścieżka jest gotowa, ale pozycja bazowa stempla nie została jeszcze zapisana."
                color = DARK_ACCENT_PURPLE
                tone = "warning"
        elif not self._last_placements:
            if active_section is self.sec_stamp:
                title = "Krok 3 — Stempel"
                body = "Pozycja bazowa stempla jest zapisana. Możesz jeszcze poprawić ustawienie albo przejść do finalnego podglądu stempli."
                text = "Krok 3: Pozycja bazowa stempla jest zapisana. Możesz jeszcze poprawić ustawienie albo przejść do finalnego podglądu stempli."
                color = DARK_ACCENT_PURPLE
                tone = "warning"
            elif active_section is self.sec_pattern:
                title = "Krok 2 — Szyk"
                body = "Ścieżka jest gotowa. Jeśli przebieg jest poprawny, przejdź do sekcji stempla i finalnego podglądu."
                text = "Krok 2: Ścieżka jest gotowa. Jeśli przebieg jest poprawny, przejdź do sekcji stempla i finalnego podglądu."
                color = DARK_ACCENT_GREEN
                tone = "success"
            elif active_section is self.sec_actions:
                title = "Krok 4 — Podgląd"
                body = "Po zapisaniu pozycji bazowej stempla wygeneruj finalny podgląd stempli."
                text = "Krok 4: Po zapisaniu pozycji bazowej stempla wygeneruj finalny podgląd stempli."
                color = DARK_ACCENT_CYAN
                tone = "warning"
            elif active_section is self.sec_manage:
                title = "Krok 5 — Projekt"
                body = "Możesz już zapisać projekt, ale przed Boolean warto jeszcze wygenerować finalny podgląd stempli."
                text = "Krok 5: Możesz już zapisać projekt, ale przed Boolean warto jeszcze wygenerować finalny podgląd stempli."
                color = DARK_ACCENT_YELLOW
                tone = "warning"
            else:
                title = "Krok 4 — Podgląd"
                body = "Otwórz '4. Operacje i Eksport' i użyj 'Generuj Finalny Podgląd Stempli'."
                text = "Krok 4: Otwórz '4. Operacje i Eksport' i użyj 'Generuj Finalny Podgląd Stempli'."
                color = DARK_ACCENT_CYAN
                tone = "warning"
        else:
            if active_section is self.sec_pattern:
                title = "Krok 2 — Szyk"
                body = "Jeśli poprawisz ścieżkę, pozycję bazową stempla trzeba zapisać ponownie."
                text = "Krok 2: Jeśli poprawisz ścieżkę, pozycję bazową stempla trzeba zapisać ponownie."
                color = DARK_ACCENT_GREEN
                tone = "success"
            elif active_section is self.sec_stamp:
                title = "Krok 3 — Stempel"
                body = "Pozycja bazowa stempla jest zapisana. Możesz wejść do '4. Operacje i Eksport' i wykonać Boolean."
                text = "Krok 3: Pozycja bazowa stempla jest zapisana. Możesz wejść do '4. Operacje i Eksport' i wykonać Boolean."
                color = DARK_ACCENT_PURPLE
                tone = "warning"
            elif active_section is self.sec_actions:
                title = "Krok 4 — Boolean"
                body = "Podgląd jest gotowy. Kliknij '🔨 WYKONAJ OPERACJĘ BOOLEAN', aby przygotować finalną bryłę."
                text = "Krok 4: Podgląd jest gotowy. Kliknij '🔨 WYKONAJ OPERACJĘ BOOLEAN', aby przygotować finalną bryłę."
                color = DARK_ACCENT_CYAN
                tone = "success"
            elif active_section is self.sec_manage:
                title = "Krok 5 — Projekt"
                body = "Masz już podgląd szyku. Możesz zapisać projekt teraz albo po wykonaniu Boolean."
                text = "Krok 5: Masz już podgląd szyku. Możesz zapisać projekt teraz albo po wykonaniu Boolean."
                color = DARK_ACCENT_YELLOW
                tone = "warning"
            else:
                title = "Krok 4 — Boolean"
                body = "Otwórz '4. Operacje i Eksport' i kliknij '🔨 WYKONAJ OPERACJĘ BOOLEAN'."
                text = "Krok 4: Otwórz '4. Operacje i Eksport' i kliknij '🔨 WYKONAJ OPERACJĘ BOOLEAN'."
                color = DARK_ACCENT_GREEN
                tone = "success"
        self._set_top_notification(title, body, tone=tone)
        self._update_status_overlay(text, color=color, font_size=12)

    def _collect_stamp_settings_data(self):
        return {
            "mode": "surface_stamp_settings",
            "stamp": {
                "stamp_path": self.stamp_path,
                "align_normal": self.chk_align_normal.isChecked(),
                "normal_smoothing": self.spin_normal_smoothing.value(),
                "normal_offset": self.spin_normal_offset.value(),
                "path_row_index": self.combo_path_row.currentIndex(),
                "anchor_place": self._working_stamp_anchor_place,
                "position_confirmed": self.stamp_position_confirmed,
                "preview_x": self.spin_stamp_x.value(),
                "preview_y": self.spin_stamp_y.value(),
                "preview_z": self.spin_stamp_z.value(),
                "preview_rx": self.spin_stamp_rx.value(),
                "preview_ry": self.spin_stamp_ry.value(),
                "preview_rz": self.spin_stamp_rz.value(),
            },
        }

    def _apply_stamp_settings_data(self, data):
        stamp_data = None
        if data.get("mode") == "surface_stamp_settings":
            stamp_data = data.get("stamp", {})
        elif data.get("mode") == "surface":
            stamp_data = {
                "stamp_path": data.get("stamp_path"),
                "align_normal": data.get("align_normal", True),
                "normal_smoothing": data.get("normal_smoothing", 0.0),
                "normal_offset": data.get("normal_offset", 0.0),
            }
        elif "stamp" in data:
            stamp_data = data.get("stamp", {})
        if not stamp_data:
            raise ValueError("Wybrany plik JSON nie zawiera ustawień stempla dla trybu powierzchniowego.")

        self.chk_align_normal.setChecked(bool(stamp_data.get("align_normal", True)))
        self.spin_normal_smoothing.setValue(float(stamp_data.get("normal_smoothing", 0.0)))
        self.spin_normal_offset.setValue(float(stamp_data.get("normal_offset", 0.0)))
        if self.combo_path_row.count() > 0:
            self.combo_path_row.setCurrentIndex(max(0, min(self.combo_path_row.count() - 1, int(stamp_data.get("path_row_index", 0)))))
        self._working_stamp_anchor_place = stamp_data.get("anchor_place", "top")
        self.spin_stamp_x.setValue(float(stamp_data.get("preview_x", 0.0)))
        self.spin_stamp_y.setValue(float(stamp_data.get("preview_y", 0.0)))
        self.spin_stamp_z.setValue(float(stamp_data.get("preview_z", 0.0)))
        self.spin_stamp_rx.setValue(float(stamp_data.get("preview_rx", 0.0)))
        self.spin_stamp_ry.setValue(float(stamp_data.get("preview_ry", 0.0)))
        self.spin_stamp_rz.setValue(float(stamp_data.get("preview_rz", 0.0)))
        self.stamp_position_confirmed = bool(stamp_data.get("position_confirmed", False))

        stamp_path = stamp_data.get("stamp_path")
        if stamp_path and os.path.exists(stamp_path):
            self.load_stamp_from_path(stamp_path)
        elif stamp_path:
            self.stamp_path = stamp_path
            self.lbl_stamp_path.setText(f"{stamp_path} (plik nie istnieje)")

    def save_stamp_settings_json(self):
        if self.stamp_path is None and self.stamp_mesh is None:
            QMessageBox.warning(self, "Brak stempla", "Najpierw wczytaj stempel, aby zapisać jego ustawienia.")
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Zapisz ustawienie stempla",
            "surface_stamp_settings.json",
            "JSON files (*.json);;Wszystkie pliki (*.*)",
        )
        if not path:
            return
        if not path.lower().endswith(".json"):
            path = f"{path}.json"
        try:
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(self._collect_stamp_settings_data(), fh, indent=2, ensure_ascii=False)
            self.log(f"[Tab 2] Zapisano ustawienie stempla do: {path}")
            QMessageBox.information(self, "Sukces", f"Ustawienie stempla zapisane do:\n{path}")
            self.update_status()
        except Exception as exc:
            QMessageBox.critical(self, "Błąd zapisu ustawienia stempla", str(exc))

    def load_stamp_settings_json(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Wczytaj ustawienie stempla",
            "",
            "JSON files (*.json);;Wszystkie pliki (*.*)",
        )
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            self._apply_stamp_settings_data(data)
            self._cancel_working_stamp_widget()
            self.result_mesh = None
            self.stamp_position_confirmed = bool(data.get("stamp", {}).get("position_confirmed", False)) if isinstance(data.get("stamp"), dict) else self.stamp_position_confirmed
            self._last_placements = []
            self.log(f"[Tab 2] Wczytano ustawienie stempla z: {path}")
            self._refresh_mesh_preview()
            self.update_status()
        except Exception as exc:
            QMessageBox.critical(self, "Błąd wczytywania ustawienia stempla", str(exc))

    def _collect_project_data(self):
        return {
            "mode": "surface",
            "mesh_path": self.mesh_path,
            "stamp_path": self.stamp_path,
            "axis": self.combo_axis.currentText(),
            "centered": self.chk_center.isChecked(),
            "show_edges": self.chk_edges.isChecked(),
            "mesh_opacity": self.spin_mesh_opacity.value(),
            "normal_offset": self.spin_normal_offset.value(),
            "work_radius": self.spin_work_radius.value(),
            "normal_smoothing": self.spin_normal_smoothing.value(),
            "path_smoothing": self.spin_path_smoothing.value(),
            "path_preview_density": self.spin_path_preview_density.value(),
            "pattern_bottom": self.spin_pattern_bottom.value(),
            "pattern_top": self.spin_pattern_top.value(),
            "pattern_height": self.spin_pattern_height.value(),
            "pitch": self.spin_pitch.value(),
            "rows": self.spin_rows.value(),
            "count": self.spin_count.value(),
            "row_angle_offset": self.spin_row_angle_offset.value(),
            "align_normal": self.chk_align_normal.isChecked(),
            "scale_enabled": self.chk_scale.isChecked(),
            "scale_min": self.spin_scale_min.value(),
            "scale_max": self.spin_scale_max.value(),
            "path_row_index": self.combo_path_row.currentIndex(),
            "stamp_position_confirmed": self.stamp_position_confirmed,
            "stamp_anchor_place": self._working_stamp_anchor_place,
            "stamp_preview_x": self.spin_stamp_x.value(),
            "stamp_preview_y": self.spin_stamp_y.value(),
            "stamp_preview_z": self.spin_stamp_z.value(),
            "stamp_preview_rx": self.spin_stamp_rx.value(),
            "stamp_preview_ry": self.spin_stamp_ry.value(),
            "stamp_preview_rz": self.spin_stamp_rz.value(),
        }

    def _apply_project_data(self, data):
        if data.get("mode") != "surface":
            raise ValueError("Ten plik nie zawiera danych trybu powierzchniowego.")
        self.combo_axis.setCurrentText(data.get("axis", "Z"))
        self.chk_center.setChecked(bool(data.get("centered", True)))
        self.chk_edges.setChecked(bool(data.get("show_edges", True)))
        self.spin_mesh_opacity.setValue(float(data.get("mesh_opacity", 0.33)))
        self.spin_normal_offset.setValue(float(data.get("normal_offset", 0.0)))
        self.spin_work_radius.setValue(float(data.get("work_radius", 500.0)))
        self.spin_normal_smoothing.setValue(float(data.get("normal_smoothing", 0.0)))
        self.spin_path_smoothing.setValue(float(data.get("path_smoothing", 7.0)))
        self.spin_path_preview_density.setValue(float(data.get("path_preview_density", 10.0)))
        self.spin_pattern_bottom.setValue(float(data.get("pattern_bottom", 0.0)))
        self.spin_pattern_top.setValue(float(data.get("pattern_top", 0.0)))
        self.spin_pattern_height.setValue(float(data.get("pattern_height", 100.0)))
        self.spin_pitch.setValue(float(data.get("pitch", 800.0)))
        self.spin_rows.setValue(int(data.get("rows", 3)))
        self.spin_count.setValue(int(data.get("count", 45)))
        self.spin_row_angle_offset.setValue(float(data.get("row_angle_offset", 45.0)))
        self.chk_align_normal.setChecked(bool(data.get("align_normal", True)))
        self.chk_scale.setChecked(bool(data.get("scale_enabled", False)))
        self.spin_scale_min.setValue(float(data.get("scale_min", 0.5)))
        self.spin_scale_max.setValue(float(data.get("scale_max", 1.5)))
        self.spin_stamp_x.setValue(float(data.get("stamp_preview_x", 0.0)))
        self.spin_stamp_y.setValue(float(data.get("stamp_preview_y", 0.0)))
        self.spin_stamp_z.setValue(float(data.get("stamp_preview_z", 0.0)))
        self.spin_stamp_rx.setValue(float(data.get("stamp_preview_rx", 0.0)))
        self.spin_stamp_ry.setValue(float(data.get("stamp_preview_ry", 0.0)))
        self.spin_stamp_rz.setValue(float(data.get("stamp_preview_rz", 0.0)))
        self.stamp_position_confirmed = bool(data.get("stamp_position_confirmed", False))
        self._working_stamp_anchor_place = data.get("stamp_anchor_place", "top")

        self.result_mesh = None
        self._last_path_rows = []
        self._last_placements = []

        mesh_path = data.get("mesh_path")
        if mesh_path and os.path.exists(mesh_path):
            self.load_mesh_from_path(mesh_path)
        elif mesh_path:
            self.mesh_path = mesh_path
            self.lbl_mesh_path.setText(f"{mesh_path} (plik nie istnieje)")

        stamp_path = data.get("stamp_path")
        if stamp_path and os.path.exists(stamp_path):
            self.load_stamp_from_path(stamp_path)
        elif stamp_path:
            self.stamp_path = stamp_path
            self.lbl_stamp_path.setText(f"{stamp_path} (plik nie istnieje)")
        if self.combo_path_row.count() > 0:
            self.combo_path_row.setCurrentIndex(max(0, min(self.combo_path_row.count() - 1, int(data.get("path_row_index", 0)))))

    def new_session(self):
        self.mesh = None
        self.stamp_mesh = None
        self._display_mesh = None
        self._path_preview_mesh = None
        self._projection_mesh = None
        self._projection_mesh_fast = None
        self.preview_points = []
        self.preview_normals = []
        self.result_mesh = None
        self._last_path_rows = []
        self._last_placements = []
        self.project_path = None
        self.mesh_path = None
        self.stamp_path = None
        self._source_mesh = None
        self._last_project_path = None
        self.combo_axis.setCurrentText("Z")
        self.chk_center.setChecked(True)
        self.chk_edges.setChecked(True)
        self.spin_mesh_opacity.setValue(0.33)
        self.chk_align_normal.setChecked(True)
        self.spin_normal_smoothing.setValue(0.0)
        self.spin_path_smoothing.setValue(7.0)
        self.spin_normal_offset.setValue(0.0)
        self.spin_work_radius.setValue(500.0)
        self.spin_path_preview_density.setValue(10.0)
        self.spin_pattern_bottom.setValue(0.0)
        self.spin_pattern_top.setValue(0.0)
        self.spin_pattern_height.setValue(100.0)
        self.spin_pitch.setValue(800.0)
        self.spin_rows.setValue(3)
        self.spin_count.setValue(45)
        self.spin_row_angle_offset.setValue(45.0)
        self.chk_min_spacing.setChecked(True)
        self.spin_min_spacing.setValue(5.0)
        self.chk_scale.setChecked(False)
        self.spin_scale_min.setValue(0.5)
        self.spin_scale_max.setValue(1.5)
        self.combo_path_row.clear()
        self._selected_path_row_ids = []
        self.stamp_position_confirmed = False
        self._working_stamp_anchor_place = "top"
        self.spin_stamp_x.setValue(0.0)
        self.spin_stamp_y.setValue(0.0)
        self.spin_stamp_z.setValue(0.0)
        self.spin_stamp_rx.setValue(0.0)
        self.spin_stamp_ry.setValue(0.0)
        self.spin_stamp_rz.setValue(0.0)
        self.lbl_mesh_path.setText("<i>Brak wczytanej bryły</i>")
        self.lbl_stamp_path.setText("<i>Brak wczytanego stempla</i>")
        self.lbl_project_path.setText("<i>Brak zapisanego projektu</i>")
        self._refresh_mesh_preview()
        self.log("[Tab 2] Rozpoczęto nową sesję - ustawienia zostały zresetowane.")
        self.update_status()

    def load_mesh(self):
        path, _ = QFileDialog.getOpenFileName(self, "Wczytaj bryłę", "", "Mesh files (*.stl *.obj *.step *.stp *.ply);;Wszystkie pliki (*.*)")
        if not path:
            return
        self.load_mesh_from_path(path)

    def load_stamp(self):
        path, _ = QFileDialog.getOpenFileName(self, "Wczytaj stempel", "", "Mesh files (*.stl *.obj *.ply *.step *.stp);;Wszystkie pliki (*.*)")
        if not path:
            return
        self.load_stamp_from_path(path)

    def center_camera_button(self):
        if self.plotter is not None:
            self.plotter.reset_camera()
            self.plotter.render()
        self.log("[Tab 2] Widok wyśrodkowany na bryle.")

    def auto_align_mesh_axis(self):
        if self.mesh is None:
            QMessageBox.warning(self, "Brak bryły", "Najpierw wczytaj bryłę.")
            return
        if self._axis_align_worker is not None or self._is_busy:
            return
        self._axis_align_request_id += 1
        request_id = self._axis_align_request_id
        mesh_snapshot = self.mesh.copy()
        self._is_busy = True
        self._show_busy_preview_indicator("Wyrównuję bryłę do osi Z...")
        self.update_status()

        def _compute():
            aligned_mesh = align_mesh_to_longest_extent(mesh_snapshot)
            aligned_mesh = prepare_mesh_for_surface_work(aligned_mesh, auto_align=False, center_on_bbox_center=True)
            return aligned_mesh

        def _on_done(aligned_mesh):
            if request_id != self._axis_align_request_id:
                self._hide_busy_preview_indicator()
                return
            self.mesh = aligned_mesh
            self._display_mesh = aligned_mesh
            self._path_preview_mesh = aligned_mesh
            self._projection_mesh = None
            self._projection_mesh_fast = None
            self.result_mesh = None
            self._last_path_rows = []
            self._selected_path_row_ids = []
            self._last_placements = []
            self.stamp_position_confirmed = False
            self.combo_axis.setCurrentText("Z")
            self._update_pattern_height_default()
            self._refresh_mesh_preview(reset_camera=True)
            self.log("[Tab 2] Zautomatyzowano orientację bryły: najdłuższy wymiar ustawiono jako oś Z, a środek obiektu przesunięto do punktu (0,0,0).")
            self._axis_align_worker = None
            self._is_busy = False
            self._hide_busy_preview_indicator()
            self.update_status()

        def _on_error(msg):
            self.log(f"[Tab 2] [BŁĄD] Automatyczne wyrównanie osi nie powiodło się: {msg}")
            self._axis_align_worker = None
            self._is_busy = False
            self._hide_busy_preview_indicator()
            self.update_status()
            QMessageBox.critical(self, "Błąd osi Z", msg)

        worker = ComputeWorker(_compute)
        worker.finished_ok.connect(_on_done)
        worker.finished_err.connect(_on_error)
        self._axis_align_worker = worker
        worker.start()

    def _on_axis_selection_changed(self, _text):
        self._update_pattern_height_default()

    def _update_pattern_height_default(self):
        """Ustaw domyślną 'Wysokość wzorca' na rzeczywistą wysokość/długość
        wczytanej bryły wzdłuż aktualnie wybranej osi głównej."""
        if self.mesh is None:
            return
        try:
            axis_idx = ["X", "Y", "Z"].index(self.combo_axis.currentText())
            extents = self.mesh.bounds[1] - self.mesh.bounds[0]
            height = float(extents[axis_idx])
        except Exception:
            return
        if height > 0.0:
            self.spin_pattern_height.setValue(height)

    def _refresh_mesh_preview(self, reset_camera=False):
        """Przerysuj scenę zgodnie z aktualnym stanem (bryła, krawędzie, podgląd stempli lub wynik).

        Jedna metoda odpowiada za spójne rysowanie krawędzi (checkbox "Pokaż krawędzie
        siatki") zarówno dla bryły źródłowej, podglądu stempli, jak i wyniku operacji
        Boolean - dzięki temu przełącznik wireframe działa tak samo jak w Tab 1.
        """
        if self.plotter is None:
            return
        for actor_name in self._preview_actor_names:
            try:
                self.plotter.remove_actor(actor_name, render=False)
            except Exception:
                pass
        self._preview_actor_names.clear()
        if self.mesh is not None:
            try:
                mesh_for_display = self._display_mesh if self._display_mesh is not None else self.mesh
                mesh_pv = pv.wrap(mesh_for_display)
                self.plotter.add_mesh(
                    mesh_pv,
                    color=(0.35, 0.6, 0.95),
                    opacity=max(0.05, min(0.95, self.spin_mesh_opacity.value())),
                    show_edges=self.chk_edges.isChecked(),
                    name="surface_mode_mesh_actor",
                )
                self._preview_actor_names.append("surface_mode_mesh_actor")
                self._show_model_axes()
            except Exception as exc:
                self.log(f"[Tab 2] Nie udało się odświeżyć podglądu bryły: {exc}")

        if self.result_mesh is not None:
            self._add_result_preview(self.result_mesh)
        elif self._last_path_rows:
            for idx, row_points in enumerate(self._last_path_rows):
                self._add_path_preview(row_points, idx)
            if self.stamp_mesh is not None:
                self._add_working_stamp_preview()
        elif self._last_placements:
            self._add_stamps_batch_preview(self._last_placements)
        elif self.stamp_mesh is not None:
            self._add_working_stamp_preview()

        if reset_camera:
            self.plotter.reset_camera()
        self.plotter.render()
        self.update_status()

    def _decimate_row_for_preview(self, row_points, density_percent):
        points = np.asarray(row_points, dtype=float)
        if len(points) <= 2:
            return points
        density = max(1.0, min(100.0, float(density_percent))) / 100.0
        if density >= 0.999:
            return points
        target_count = max(min(len(points), 6), int(round(len(points) * density)))
        if target_count >= len(points):
            return points
        idx = np.linspace(0, len(points) - 1, num=target_count, dtype=int)
        idx[0] = 0
        idx[-1] = len(points) - 1
        idx = np.unique(idx)
        if len(idx) < 2:
            return points
        return points[idx]

    def _apply_preview_density_to_rows(self, rows, density_percent):
        if not rows:
            return []
        out_rows = []
        for row in rows:
            out_rows.append(self._decimate_row_for_preview(row, density_percent))
        return out_rows

    def preview_surface_path(self):
        if self.mesh is None:
            QMessageBox.warning(self, "Brak bryły", "Najpierw wczytaj bryłę.")
            return
        if self._path_preview_worker is not None or self._is_busy:
            return
        self._path_preview_request_id += 1
        request_id = self._path_preview_request_id
        density_percent = float(self.spin_path_preview_density.value())

        self._is_busy = True
        self._show_busy_preview_indicator("Generuję podgląd ścieżki szyku...")
        self.update_status()

        def _compute():
            projected_points, _normals, row_ids, _raw_points = self._generate_surface_projection_data(for_preview=True)
            rows = self._build_path_rows(projected_points, row_ids, raw_points=_raw_points, fast_preview=False)
            rows = self._apply_preview_density_to_rows(rows, density_percent)
            return projected_points, row_ids, rows

        def _on_done(result):
            if request_id != self._path_preview_request_id:
                self._hide_busy_preview_indicator()
                return
            projected_points, row_ids, rows = result
            if len(projected_points) == 0:
                self.log("[Tab 2] Nie wygenerowano ścieżki szyku - sprawdź parametry szyku i promień bazowy.")
                self._path_preview_worker = None
                self._is_busy = False
                self._hide_busy_preview_indicator()
                self.update_status()
                return

            self.result_mesh = None
            self._last_placements = []
            self._last_path_rows = rows
            self._selected_path_row_ids = [int(row_id) for row_id in sorted(set(np.asarray(row_ids, dtype=int).tolist()))]
            self._populate_path_row_selector(self._selected_path_row_ids)
            self.stamp_position_confirmed = False
            self._cancel_working_stamp_widget()
            self.preview_points = np.array(projected_points, dtype=float)
            self.preview_normals = np.zeros((0, 3), dtype=float)
            self._refresh_mesh_preview()
            self.log(
                f"[Tab 2] Wygenerowano podgląd ścieżki dla {len(projected_points)} punktów "
                f"w {len(self._last_path_rows)} rzędach."
            )
            self._path_preview_worker = None
            self._is_busy = False
            self._hide_busy_preview_indicator()
            self.update_status()

        def _on_error(msg):
            self.log(f"[Tab 2] [BŁĄD] Generowanie podglądu ścieżki nie powiodło się: {msg}")
            self._path_preview_worker = None
            self._is_busy = False
            self._hide_busy_preview_indicator()
            self.update_status()
            QMessageBox.critical(self, "Błąd podglądu szyku", msg)

        worker = ComputeWorker(_compute)
        worker.finished_ok.connect(_on_done)
        worker.finished_err.connect(_on_error)
        self._path_preview_worker = worker
        worker.start()

    def preview_surface(self):
        if self.mesh is None:
            QMessageBox.warning(self, "Brak bryły", "Najpierw wczytaj bryłę.")
            return
        if self.stamp_mesh is None:
            QMessageBox.warning(self, "Brak stempla", "Najpierw wczytaj plik ze stemplem.")
            return
        if not self._last_path_rows:
            QMessageBox.warning(self, "Brak ścieżki szyku", "Najpierw wygeneruj podgląd ścieżki szyku w sekcji '2. Szyk i Ścieżka na Powierzchni'.")
            return
        if not self.stamp_position_confirmed:
            QMessageBox.warning(self, "Brak zapisanej pozycji stempla", "Najpierw ustaw stempel ręcznie i kliknij '💾 Zapisz pozycję stempla'.")
            return

        if self._surface_preview_worker is not None or self._is_busy:
            return

        self._is_busy = True
        self._show_busy_preview_indicator("Generuję finalny podgląd stempli...")
        self.update_status()

        def _compute():
            return self._generate_surface_layout()

        def _on_done(placements):
            if not placements:
                self.log("[Tab 2] Nie wygenerowano pozycji podglądu - sprawdź parametry szyku i promień bazowy.")
                self._surface_preview_worker = None
                self._is_busy = False
                self._hide_busy_preview_indicator()
                self.update_status()
                return

            self.result_mesh = None
            self._last_path_rows = []
            self._last_placements = placements
            self.preview_points = np.array([item[0] for item in placements], dtype=float)
            self.preview_normals = np.array([item[1] for item in placements], dtype=float)

            self._refresh_mesh_preview()

            for idx, (anchor, normal, scale) in enumerate(placements):
                if idx < 10:
                    self.log(f"[Tab 2] punkt {idx + 1}: ({anchor[0]:.2f}, {anchor[1]:.2f}, {anchor[2]:.2f})")

            self.log(f"[Tab 2] Wygenerowano podgląd dla {len(placements)} punktów.")
            self._surface_preview_worker = None
            self._is_busy = False
            self._hide_busy_preview_indicator()
            self.update_status()

        def _on_error(msg):
            self.log(f"[Tab 2] [BŁĄD] Generowanie finalnego podglądu nie powiodło się: {msg}")
            self._surface_preview_worker = None
            self._is_busy = False
            self._hide_busy_preview_indicator()
            self.update_status()
            QMessageBox.critical(self, "Błąd podglądu stempli", msg)

        worker = ComputeWorker(_compute)
        worker.finished_ok.connect(_on_done)
        worker.finished_err.connect(_on_error)
        self._surface_preview_worker = worker
        worker.start()

    def perform_boolean(self):
        if self._is_busy:
            return
        mesh_source = self._get_boolean_source_mesh()
        if mesh_source is None:
            QMessageBox.warning(self, "Brak bryły", "Najpierw wczytaj bryłę.")
            return
        if self.stamp_mesh is None:
            QMessageBox.warning(self, "Brak stempla", "Najpierw wczytaj plik ze stemplem.")
            return
        if not self._last_path_rows:
            QMessageBox.warning(self, "Brak ścieżki szyku", "Najpierw wygeneruj podgląd ścieżki szyku.")
            return
        if not self.stamp_position_confirmed:
            QMessageBox.warning(self, "Brak zapisanej pozycji stempla", "Najpierw ustaw i zapisz pozycję bazową stempla.")
            return

        self._is_busy = True
        self.btn_boolean.setEnabled(False)
        self._show_busy_preview_indicator("Obliczam rozmieszczenie stempli do Boolean...")
        self.update_status()

        def _compute():
            placements = self._generate_surface_layout()
            if not placements:
                return {"placements": [], "stamp_copies": []}

            # Delta ustawienia recznego liczymy RAZ (patrz _compute_manual_pose_delta) -
            # zamiast rzutowac ten sam punkt odniesienia na powierzchnie dla kazdego
            # pojedynczego stempla w petli.
            manual_delta = self._compute_manual_pose_delta()
            stamp_copies = []
            for point, normal, scale in placements:
                stamp_copy = self._build_stamp_copy(point, normal, scale, manual_delta=manual_delta)
                if stamp_copy is not None:
                    stamp_copies.append(stamp_copy)
            return {"placements": placements, "stamp_copies": stamp_copies}

        def _on_layout_ready(payload):
            self._active_worker = None
            placements = payload.get("placements", [])
            stamp_copies = payload.get("stamp_copies", [])
            if not placements:
                self._is_busy = False
                self.btn_boolean.setEnabled(True)
                self._hide_busy_preview_indicator()
                self.update_status()
                self.log("[Tab 2] Nie wygenerowano pozycji do operacji Boolean - sprawdź parametry szyku i promień bazowy.")
                return

            if len(placements) > 2000:
                reply = QMessageBox.question(
                    self,
                    "Duży zestaw stempli",
                    f"Zostanie zastosowanych {len(placements)} stempli. Czy kontynuować?",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                if reply != QMessageBox.Yes:
                    self._is_busy = False
                    self.btn_boolean.setEnabled(True)
                    self._hide_busy_preview_indicator()
                    self.update_status()
                    return

            if self.chk_min_spacing.isChecked():
                violates, min_distance = check_min_spacing(placements, self.spin_min_spacing.value())
                if violates:
                    reply = QMessageBox.question(
                        self,
                        "Minimalny odstęp naruszony",
                        f"Znaleziono miejsca z odległością {min_distance:.2f} mm, mniejszą niż minimalny odstęp {self.spin_min_spacing.value():.2f} mm. Czy kontynuować?",
                        QMessageBox.Yes | QMessageBox.No,
                        QMessageBox.No,
                    )
                    if reply != QMessageBox.Yes:
                        self._is_busy = False
                        self.btn_boolean.setEnabled(True)
                        self._hide_busy_preview_indicator()
                        self.update_status()
                        return

            if not stamp_copies:
                self._is_busy = False
                self.btn_boolean.setEnabled(True)
                self._hide_busy_preview_indicator()
                self.update_status()
                QMessageBox.critical(self, "Błąd Boolean", "Nie udało się przygotować żadnej kopii stempla.")
                return

            self._pending_boolean_total = len(placements)
            mesh_snapshot = mesh_source.copy()

            def _compute(progress_callback=None):
                return apply_stamps_batched(mesh_snapshot, stamp_copies, progress_callback=progress_callback)

            self.log(f"[Tab 2] Uruchamiam operację Boolean w tle dla {len(stamp_copies)} stempli (partiami)...")
            worker = ComputeWorker(_compute)
            worker.progress.connect(self._on_boolean_progress)
            worker.finished_ok.connect(self._on_boolean_finished)
            worker.finished_err.connect(self._on_boolean_error)
            self._active_worker = worker
            worker.start()

        worker = ComputeWorker(_compute)
        worker.finished_ok.connect(_on_layout_ready)
        worker.finished_err.connect(self._on_boolean_error)
        self._active_worker = worker
        worker.start()

    def _on_boolean_progress(self, current, total):
        total = max(1, total)
        pct = int(100 * current / total)
        self._update_status_overlay(f"⏳ Operacja Boolean: {current}/{total} stempli ({pct}%)", color=DARK_ACCENT_ORANGE, font_size=14)

    def _on_boolean_finished(self, result_data):
        self._is_busy = False
        self.btn_boolean.setEnabled(True)
        self._active_worker = None
        result, applied, errors = result_data
        total = getattr(self, "_pending_boolean_total", applied)
        if result is None or len(result.vertices) == 0:
            self.update_status()
            QMessageBox.critical(self, "Błąd Boolean", "Operacja Boolean nie wygenerowała poprawnej bryły.")
            return

        self.result_mesh = result
        self._last_placements = []
        self._refresh_mesh_preview()
        self.log(f"[Tab 2] Przygotowano {total} miejsc, zastosowano {applied} stempli.")
        for err in errors[:20]:
            self.log(f"[Tab 2] {err}")
        if len(errors) > 20:
            self.log(f"[Tab 2] ... oraz {len(errors) - 20} kolejnych błędów (pominięto w logu).")
        if applied == 0:
            QMessageBox.warning(
                self,
                "Brak zastosowanych stempli",
                "Operacja Boolean zakończyła się, ale żaden stempel nie został zastosowany. "
                "Wynik jest identyczny z wczytaną bryłą - sprawdź log po szczegóły błędów.",
            )

    def _on_boolean_error(self, msg):
        self._is_busy = False
        self.btn_boolean.setEnabled(True)
        self._active_worker = None
        self._hide_busy_preview_indicator()
        self.log(f"[Tab 2] [BŁĄD] Operacja Boolean nie powiodła się: {msg}")
        self.update_status()
        QMessageBox.critical(self, "Błąd Boolean", msg)

    def export_result(self):
        if self.result_mesh is None:
            QMessageBox.warning(self, "Brak wyniku", "Najpierw wykonaj operację Boolean.")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Eksportuj bryłę", "", "STL files (*.stl);;OBJ files (*.obj);;Wszystkie pliki (*.*)")
        if not path:
            return
        if not path.lower().endswith((".stl", ".obj")):
            path = f"{path}.stl"
        try:
            self.result_mesh.export(path)
            self.log(f"[Tab 2] Eksportowano wynik do: {path}")
        except Exception as exc:
            QMessageBox.critical(self, "Błąd eksportu", str(exc))

    def save_project(self):
        if self.mesh is None:
            QMessageBox.warning(self, "Brak bryły", "Najpierw wczytaj bryłę, aby zapisać projekt.")
            return
        default_name = "surface_project.json"
        if self._last_project_path:
            default_name = os.path.basename(self._last_project_path)
        path, _ = QFileDialog.getSaveFileName(self, "Zapisz projekt powierzchni", default_name, "JSON files (*.json);;Wszystkie pliki (*.*)")
        if not path:
            return
        data = self._collect_project_data()
        try:
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2, ensure_ascii=False)
            self.project_path = path
            self._last_project_path = path
            self.lbl_project_path.setText(f"Zapisano: {path}")
            self.log(f"[Tab 2] Zapisano projekt do: {path}")
            QMessageBox.information(self, "Sukces", f"Projekt powierzchni zapisany do:\n{path}")
            self.update_status()
        except Exception as exc:
            QMessageBox.critical(self, "Błąd zapisu projektu", str(exc))

    def load_project(self):
        path, _ = QFileDialog.getOpenFileName(self, "Wczytaj projekt powierzchni", "", "JSON files (*.json);;Wszystkie pliki (*.*)")
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            self.project_path = path
            self._last_project_path = path
            self.lbl_project_path.setText(f"Wczytano: {path}")
            self._apply_project_data(data)
            self.log(f"[Tab 2] Wczytano projekt z: {path}")
            self.update_status()
        except Exception as exc:
            QMessageBox.critical(self, "Błąd wczytywania projektu", str(exc))

    def _generate_surface_layout(self):
        projected_points, normals, _row_ids, _raw_points = self._generate_surface_projection_data()
        if len(projected_points) == 0:
            return []

        axis_idx = ["X", "Y", "Z"].index(self.combo_axis.currentText())

        if len(projected_points) > 0:
            if axis_idx == 0:
                radii = np.sqrt(projected_points[:, 1] ** 2 + projected_points[:, 2] ** 2)
            elif axis_idx == 1:
                radii = np.sqrt(projected_points[:, 0] ** 2 + projected_points[:, 2] ** 2)
            else:
                radii = np.sqrt(projected_points[:, 0] ** 2 + projected_points[:, 1] ** 2)
            radius_min = float(np.min(radii)) if len(radii) > 0 else 0.0
            radius_max = float(np.max(radii)) if len(radii) > 0 else 0.0
        else:
            radius_min = 0.0
            radius_max = 0.0

        placements = []
        for point, normal in zip(projected_points, normals):
            pt = np.array(point, dtype=float)
            if not np.isfinite(pt).all():
                continue
            nrm = np.array(normal, dtype=float)
            nrm_norm = np.linalg.norm(nrm)
            if nrm_norm > 1e-9:
                nrm = nrm / nrm_norm
            else:
                nrm = np.array([0.0, 0.0, 1.0])
            anchor = pt + nrm * self.spin_normal_offset.value()
            if not np.isfinite(anchor).all():
                continue
            if self.chk_scale.isChecked():
                if axis_idx == 0:
                    radius = math.sqrt(float(pt[1]) ** 2 + float(pt[2]) ** 2)
                elif axis_idx == 1:
                    radius = math.sqrt(float(pt[0]) ** 2 + float(pt[2]) ** 2)
                else:
                    radius = math.sqrt(float(pt[0]) ** 2 + float(pt[1]) ** 2)
                scale = compute_scale_for_radius(
                    radius,
                    radius_min,
                    radius_max,
                    self.spin_scale_min.value(),
                    self.spin_scale_max.value(),
                )
            else:
                scale = 1.0
            placements.append((anchor, nrm, scale))
        return placements

    def _generate_surface_projection_data(self, for_preview=False):
        source_mesh = self._get_projection_mesh(for_preview=for_preview)
        if source_mesh is None:
            return np.zeros((0, 3)), np.zeros((0, 3)), np.zeros(0, dtype=int), np.zeros((0, 3), dtype=float)
        axis_idx = ["X", "Y", "Z"].index(self.combo_axis.currentText())
        axis_vec = np.array([1.0, 0.0, 0.0]) if axis_idx == 0 else (np.array([0.0, 1.0, 0.0]) if axis_idx == 1 else np.array([0.0, 0.0, 1.0]))

        extents = source_mesh.bounding_box.extents
        max_extent = max(extents[0], extents[1], extents[2])
        radius = max(1.0, min(self.spin_work_radius.value(), max_extent * 0.5))
        # "Dół/góra wzorca" oznaczają odległość od FAKTYCZNEJ podstawy bryły
        # wzdłuż wybranej osi - nie od globalnego zera układu współrzędnych.
        # Po auto-wyrównaniu osi (środek obiektu w punkcie 0,0,0) zero układu
        # to środek bryły, a nie jej podstawa, więc bez tego przesunięcia
        # cały szyk potrafił wylądować np. w okolicy szyjki/korka zamiast na
        # całej wysokości bryły.
        axis_min = float(source_mesh.bounds[0][axis_idx])
        span_start, span_end, span_height = resolve_pattern_span(
            self.spin_pattern_bottom.value(),
            self.spin_pattern_top.value(),
            self.spin_pattern_height.value(),
        )
        if span_height <= 0.0:
            span_height = max(extents[axis_idx], 1.0)
            span_start = 0.0
            span_end = span_height
        span_start += axis_min
        span_end += axis_min
        pipe_len = max(span_height, 1.0)
        raw_positions = generate_hole_positions(
            radius=radius,
            pipe_len=pipe_len,
            pitch=self.spin_pitch.value(),
            rows=int(self.spin_rows.value()),
            count=int(self.spin_count.value()),
            z_start=0.0,
            angle_start_deg=0.0,
            top_margin=0.0,
            row_angle_offset_deg=self.spin_row_angle_offset.value(),
            row_z_offset=0.0,
        )
        if not raw_positions:
            return np.zeros((0, 3)), np.zeros((0, 3)), np.zeros(0, dtype=int), np.zeros((0, 3), dtype=float)

        points = np.array([[p[0], p[1], p[2]] for p in raw_positions], dtype=float)
        raw_points = np.array(points, dtype=float, copy=True)
        row_ids = np.array([int(p[4]) for p in raw_positions], dtype=int)
        if span_start != 0.0 or span_end != pipe_len:
            if axis_idx == 2:
                points[:, 2] = span_start + (points[:, 2] / max(pipe_len, 1e-9)) * span_height
            elif axis_idx == 1:
                points[:, 1] = span_start + (points[:, 1] / max(pipe_len, 1e-9)) * span_height
            else:
                points[:, 0] = span_start + (points[:, 0] / max(pipe_len, 1e-9)) * span_height
            raw_points = np.array(points, dtype=float, copy=True)
        if axis_idx != 2:
            from_axis = np.array([0.0, 0.0, 1.0])
            to_axis = axis_vec
            cross = np.cross(from_axis, to_axis)
            norm_cross = np.linalg.norm(cross)
            if norm_cross > 1e-9:
                angle = math.acos(max(-1.0, min(1.0, np.dot(from_axis, to_axis))))
                R = trimesh.transformations.rotation_matrix(angle, cross / norm_cross)
                points = points @ R[:3, :3].T
                raw_points = raw_points @ R[:3, :3].T

        projected_points, normals = self._project_points_to_surface(points, mesh_override=source_mesh, axis_vec=axis_vec)
        if self.spin_normal_smoothing.value() > 0.0:
            normals = estimate_local_surface_normals(source_mesh, projected_points, self.spin_normal_smoothing.value())
        if len(projected_points) == 0:
            return np.zeros((0, 3)), np.zeros((0, 3)), np.zeros(0, dtype=int), np.zeros((0, 3), dtype=float)
        if len(row_ids) != len(projected_points):
            row_ids = np.resize(row_ids, len(projected_points))
        if len(raw_points) != len(projected_points):
            raw_points = np.resize(raw_points, projected_points.shape)
        return projected_points, normals, row_ids, raw_points

    def _build_path_rows(self, projected_points, row_ids, raw_points=None, fast_preview=False, preview_density=100.0):
        if projected_points is None or len(projected_points) == 0:
            return []
        rows = []
        row_ids_arr = np.asarray(row_ids, dtype=int).reshape(-1)
        points_arr = np.asarray(projected_points, dtype=float)
        raw_points_arr = None if raw_points is None else np.asarray(raw_points, dtype=float)
        preview_mesh = None
        axis_vec = None
        if fast_preview:
            preview_mesh = self._get_projection_mesh(for_preview=True)
            axis_idx = ["X", "Y", "Z"].index(self.combo_axis.currentText())
            axis_vec = np.array([1.0, 0.0, 0.0]) if axis_idx == 0 else (np.array([0.0, 1.0, 0.0]) if axis_idx == 1 else np.array([0.0, 0.0, 1.0]))
        for row_id in np.unique(row_ids_arr):
            row_points = points_arr[row_ids_arr == row_id]
            if len(row_points) >= 2:
                if fast_preview:
                    row_fast = self._decimate_row_for_preview(row_points, preview_density)
                    # Fast preview intentionally avoids dense row smoothing/reprojection.
                    # We keep decimated points that already lie on the surface.
                    if preview_mesh is not None and len(row_fast) > 0:
                        snapped, _snapped_normals = self._project_points_to_surface(
                            row_fast,
                            mesh_override=preview_mesh,
                            axis_vec=axis_vec,
                        )
                        if snapped is not None and len(snapped) == len(row_fast):
                            row_fast = np.asarray(snapped, dtype=float)
                    rows.append(row_fast)
                elif raw_points_arr is not None and len(raw_points_arr) == len(points_arr):
                    row_raw_points = raw_points_arr[row_ids_arr == row_id]
                    rows.append(self._build_smooth_path_row(row_raw_points, row_points))
                else:
                    rows.append(row_points)
        return rows

    def _build_smooth_path_row(self, raw_row_points, projected_row_points):
        if raw_row_points is None or len(raw_row_points) < 2:
            return projected_row_points
        dense_raw_points = [np.array(raw_row_points[0], dtype=float)]
        for start_point, end_point in zip(raw_row_points[:-1], raw_row_points[1:]):
            start_point = np.array(start_point, dtype=float)
            end_point = np.array(end_point, dtype=float)
            chord = float(np.linalg.norm(end_point - start_point))
            steps = max(6, min(24, int(chord / 6.0) + 2))
            for step in range(1, steps):
                t = step / float(steps)
                dense_raw_points.append(start_point * (1.0 - t) + end_point * t)
            dense_raw_points.append(end_point)
        dense_raw_points = np.asarray(dense_raw_points, dtype=float)
        source_mesh = self._get_projection_mesh()
        axis_idx = ["X", "Y", "Z"].index(self.combo_axis.currentText())
        axis_vec = np.array([1.0, 0.0, 0.0]) if axis_idx == 0 else (np.array([0.0, 1.0, 0.0]) if axis_idx == 1 else np.array([0.0, 0.0, 1.0]))
        dense_projected, _dense_normals = self._project_points_to_surface(dense_raw_points, mesh_override=source_mesh, axis_vec=axis_vec)
        if dense_projected is None or len(dense_projected) < 2:
            return projected_row_points
        deduped = [dense_projected[0]]
        for point in dense_projected[1:]:
            if np.linalg.norm(point - deduped[-1]) > 1e-6:
                deduped.append(point)
        dense_projected = np.asarray(deduped, dtype=float)
        if len(dense_projected) < 2:
            return projected_row_points
        if len(dense_projected) >= 3:
            dense_projected = self._smooth_and_resnap_row(dense_projected, source_mesh, window=int(max(1, round(self.spin_path_smoothing.value()))))
        return dense_projected

    def _smooth_and_resnap_row(self, points, mesh_ref, window=7):
        """Uśrednij (moving average) sekwencję punktów wzdłuż rzędu i przyklej
        je z powrotem do powierzchni - tak wzorzec staje się gładką linią
        podążającą za ogólnym kształtem bryły, zamiast kopiować lokalny szum.
        """
        points = np.asarray(points, dtype=float)
        smoothed = smooth_path_points(points, window=window)
        if mesh_ref is None:
            return smoothed
        try:
            closest, _dist, _tri = mesh_ref.nearest.on_surface(smoothed)
            return np.asarray(closest, dtype=float)
        except Exception:
            return smoothed

    def _load_trimesh_geometry(self, path):
        try:
            mesh = trimesh.load(path, force='mesh', process=False)
        except TypeError:
            mesh = trimesh.load(path, force='mesh')
        except Exception:
            mesh = trimesh.load(path)

        if isinstance(mesh, trimesh.Scene):
            if len(mesh.geometry) == 1:
                mesh = next(iter(mesh.geometry.values()))
            else:
                mesh = trimesh.util.concatenate(list(mesh.geometry.values()))

        if mesh is None:
            raise ValueError("Nie udało się wczytać siatki z pliku.")
        return mesh

    def _show_busy_preview_indicator(self, reason):
        self._preview_busy_count = max(0, self._preview_busy_count + 1)
        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, 0)
        self._update_status_overlay(f"⏳ {reason}", color=DARK_ACCENT_CYAN, font_size=14)

    def _hide_busy_preview_indicator(self):
        self._preview_busy_count = max(0, self._preview_busy_count - 1)
        if self._preview_busy_count <= 0:
            self.progress_bar.setVisible(False)
            self.progress_bar.setValue(0)
            self.update_status()

    def _schedule_preview_mesh_build(self, mesh, target_faces, kind, force=False):
        if mesh is None:
            return
        generation_id = self._preview_mesh_generation_id
        self._show_busy_preview_indicator("Przygotowuję uproszczoną siatkę podglądu...")

        def _build():
            return self._build_preview_mesh_impl(mesh, target_faces=target_faces, force=force)

        def _on_done(result):
            if generation_id != self._preview_mesh_generation_id:
                self._hide_busy_preview_indicator()
                return
            if kind == "display":
                self._display_mesh = result if result is not None else mesh
                self._projection_mesh_fast = self._display_mesh
            elif kind == "path":
                self._projection_mesh_fast = result if result is not None else mesh
            self._refresh_mesh_preview()
            self._hide_busy_preview_indicator()

        def _on_error(msg):
            if generation_id != self._preview_mesh_generation_id:
                self._hide_busy_preview_indicator()
                return
            self.log(f"[Tab 2] Przygotowanie siatki podglądu nie powiodło się: {msg}")
            self._hide_busy_preview_indicator()

        worker = ComputeWorker(_build)
        self._preview_build_workers.append(worker)
        worker.finished_ok.connect(_on_done)
        worker.finished_err.connect(_on_error)
        worker.start()

    def load_mesh_from_path(self, path):
        if self._mesh_load_worker is not None or self._is_busy:
            return
        self._is_busy = True
        self._show_busy_preview_indicator("Wczytuję bryłę i przygotowuję siatkę roboczą...")
        self.update_status()
        self.log(f"[Tab 2] Wczytywanie bryły: {path}")
        center_enabled = self.chk_center.isChecked()

        def _compute():
            source_mesh = self._load_trimesh_geometry(path)
            if center_enabled:
                source_mesh = prepare_mesh_for_surface_work(source_mesh)
            working_mesh = extract_external_surface_mesh(source_mesh, strict=False)
            if working_mesh is None:
                working_mesh = source_mesh.copy()
            preprocessed = False
            source_faces = 0
            working_faces = 0
            reduced_faces = 0
            try:
                source_faces = int(len(source_mesh.faces))
            except Exception:
                source_faces = 0
            try:
                working_faces = int(len(working_mesh.faces))
            except Exception:
                working_faces = 0
            if working_faces > 350000:
                target_faces = 180000 if working_faces > 900000 else 240000
                reduced = self._build_preview_mesh_impl(working_mesh, target_faces=target_faces, force=True)
                if reduced is not None and len(reduced.faces) > 0 and len(reduced.faces) < working_faces:
                    working_mesh = reduced
                    preprocessed = True
                    reduced_faces = int(len(working_mesh.faces))
                    try:
                        working_mesh = repair_mesh_for_boolean(working_mesh)
                    except Exception:
                        pass
                    try:
                        smoothed = working_mesh.copy()
                        trimesh.smoothing.filter_taubin(smoothed, lamb=0.45, nu=-0.52, iterations=4)
                        working_mesh = smoothed
                    except Exception:
                        pass
            return {
                "source_mesh": source_mesh,
                "working_mesh": working_mesh,
                "source_faces": source_faces,
                "working_faces": working_faces,
                "preprocessed": preprocessed,
                "reduced_faces": reduced_faces,
            }

        def _on_done(payload):
            source_mesh = payload["source_mesh"]
            working_mesh = payload["working_mesh"]
            self._source_mesh = source_mesh
            self.mesh = working_mesh
            self._preview_mesh_generation_id += 1
            self._display_mesh = working_mesh
            self._path_preview_mesh = working_mesh
            self._projection_mesh = None
            self._projection_mesh_fast = None
            self.mesh_path = path
            self.result_mesh = None
            self._last_path_rows = []
            self._selected_path_row_ids = []
            self._last_placements = []
            self.stamp_position_confirmed = False
            self.lbl_mesh_path.setText(path)
            self._update_pattern_height_default()
            self.log(f"[Tab 2] Wczytano bryłę: {path}")
            self._log_ray_backend_status()
            if payload.get("preprocessed"):
                self.log(
                    "[Tab 2] Auto-optymalizacja dużej bryły: "
                    f"{payload.get('source_faces', 0)} -> {payload.get('reduced_faces', 0)} trójkątów "
                    "(uproszczenie + naprawa + lekkie wygładzenie)."
                )
            if payload.get("working_faces", 0) and payload.get("working_faces") != payload.get("source_faces"):
                self.log(
                    f"[Tab 2] Skorupa robocza zewnętrznej powierzchni: {payload.get('source_faces', 0)} -> {payload.get('working_faces', 0)} trójkątów."
                )
            self._refresh_mesh_preview(reset_camera=True)
            self._schedule_preview_mesh_build(working_mesh, target_faces=70000, kind="display")
            self._mesh_load_worker = None
            self._is_busy = False
            self._hide_busy_preview_indicator()
            self.update_status()

        def _on_error(msg):
            self._mesh_load_worker = None
            self._is_busy = False
            self._hide_busy_preview_indicator()
            self.update_status()
            QMessageBox.critical(self, "Błąd wczytywania bryły", msg)

        worker = ComputeWorker(_compute)
        worker.finished_ok.connect(_on_done)
        worker.finished_err.connect(_on_error)
        self._mesh_load_worker = worker
        worker.start()

    def load_stamp_from_path(self, path):
        try:
            stamp = self._load_trimesh_geometry(path)
            self.stamp_mesh = stamp
            self.stamp_path = path
            self.result_mesh = None
            self._last_placements = []
            self.stamp_position_confirmed = False
            pose_is_default = all(
                abs(value) < 1e-9 for value in (
                    self.spin_stamp_x.value(), self.spin_stamp_y.value(), self.spin_stamp_z.value(),
                    self.spin_stamp_rx.value(), self.spin_stamp_ry.value(), self.spin_stamp_rz.value(),
                )
            )
            if self.mesh is not None and pose_is_default:
                self.place_working_stamp("top")
            self.lbl_stamp_path.setText(path)
            self.log(f"[Tab 2] Wczytano stempel: {path}")
            self._refresh_mesh_preview()
            self.update_status()
        except Exception as exc:
            QMessageBox.critical(self, "Błąd wczytywania stempla", str(exc))

    def _project_points_to_surface(self, points, mesh_override=None, axis_vec=None):
        """Rzutuj punkty idealnego szyku na rzeczywistą powierzchnię bryły.

        Domyślna metoda najpierw wysyła promień z bezpiecznej odległości NA ZEWNĄTRZ
        do osi obiektu. Dzięki temu pierwsze trafienie jest zewnętrzną powłoką,
        a nie przypadkową wewnętrzną ścianką albo fragmentem szumu skanu. To jest
        ważne zwłaszcza na szyjce butelki, gdzie wąski przekrój i artefakty skanu
        potrafiły powodować poszarpany, skaczący przebieg ścieżki.

        Gdy promień nie trafi w siatkę (np. oś wypada poza bryłą w danym miejscu,
        albo mesh nie jest zamknięty), używamy jako fallback klasycznego rzutu od
        osi na zewnątrz, a dopiero na końcu najbliższego punktu na powierzchni.
        """
        mesh_ref = mesh_override if mesh_override is not None else self.mesh
        if mesh_ref is None:
            return np.zeros((0, 3)), np.zeros((0, 3))
        points = np.asarray(points, dtype=float)
        if points.ndim == 1:
            points = points.reshape(1, -1)
        if len(points) == 0:
            return np.zeros((0, 3)), np.zeros((0, 3))

        projected = np.array(points, dtype=float, copy=True)
        normals = np.tile(np.array([0.0, 0.0, 1.0]), (len(points), 1))
        hit_mask = np.zeros(len(points), dtype=bool)
        axis_points = None
        radial_dirs = None

        if axis_vec is not None:
            axis_vec_arr = np.asarray(axis_vec, dtype=float)
            axis_norm = np.linalg.norm(axis_vec_arr)
            if axis_norm > 1e-9:
                axis_vec_arr = axis_vec_arr / axis_norm
                axis_component = points @ axis_vec_arr
                axis_points = np.outer(axis_component, axis_vec_arr)
                radial_vec = points - axis_points
                radial_len = np.linalg.norm(radial_vec, axis=1)
                radial_dirs = np.zeros_like(radial_vec)
                valid_all = radial_len > 1e-6
                if np.any(valid_all):
                    radial_dirs[valid_all] = radial_vec[valid_all] / radial_len[valid_all, None]
                valid = radial_len > 1e-6
                if np.any(valid):
                    valid_indices = np.where(valid)[0]
                    try:
                        bbox = mesh_ref.bounds
                        diag = float(np.linalg.norm(np.asarray(bbox[1]) - np.asarray(bbox[0])))
                    except Exception:
                        diag = 1000.0
                    outside_dist = max(diag * 1.25, 100.0)
                    ray_origins = points[valid] + radial_dirs[valid] * outside_dist
                    ray_directions = -radial_dirs[valid]
                    try:
                        locations, index_ray, index_tri = mesh_ref.ray.intersects_location(
                            ray_origins=ray_origins,
                            ray_directions=ray_directions,
                            multiple_hits=False,
                        )
                    except Exception:
                        locations = np.zeros((0, 3))
                        index_ray = np.zeros(0, dtype=int)
                        index_tri = np.zeros(0, dtype=int)
                    if len(locations) > 0:
                        for local_idx in range(len(locations)):
                            ray_i = int(index_ray[local_idx])
                            orig_idx = valid_indices[ray_i]
                            projected[orig_idx] = locations[local_idx]
                            hit_mask[orig_idx] = True
                            try:
                                face_normal = mesh_ref.face_normals[int(index_tri[local_idx])]
                                face_norm_len = np.linalg.norm(face_normal)
                                if face_norm_len > 1e-9:
                                    normals[orig_idx] = face_normal / face_norm_len
                            except Exception:
                                pass

        remaining_idx = np.where(~hit_mask)[0]
        if len(remaining_idx) > 0 and axis_points is not None and radial_dirs is not None:
            valid_second = np.linalg.norm(radial_dirs[remaining_idx], axis=1) > 1e-9
            if np.any(valid_second):
                local_idx = remaining_idx[valid_second]
                try:
                    ray_origins2 = axis_points[local_idx]
                    ray_dirs2 = radial_dirs[local_idx]
                    locations2, index_ray2, index_tri2 = mesh_ref.ray.intersects_location(
                        ray_origins=ray_origins2,
                        ray_directions=ray_dirs2,
                        multiple_hits=False,
                    )
                except Exception:
                    locations2 = np.zeros((0, 3))
                    index_ray2 = np.zeros(0, dtype=int)
                    index_tri2 = np.zeros(0, dtype=int)
                if len(locations2) > 0:
                    for local_i in range(len(locations2)):
                        ray_i = int(index_ray2[local_i])
                        orig_idx = local_idx[ray_i]
                        projected[orig_idx] = locations2[local_i]
                        hit_mask[orig_idx] = True
                        try:
                            face_normal = mesh_ref.face_normals[int(index_tri2[local_i])]
                            face_norm_len = np.linalg.norm(face_normal)
                            if face_norm_len > 1e-9:
                                normals[orig_idx] = face_normal / face_norm_len
                        except Exception:
                            pass

        remaining_idx = np.where(~hit_mask)[0]
        if len(remaining_idx) > 0:
            try:
                result = mesh_ref.nearest.on_surface(points[remaining_idx])
            except Exception as exc:
                self.log(f"[Tab 2] Rzut na powierzchnię nie powiódł się: {exc}")
                result = None
            if result is not None:
                nearest_points = points[remaining_idx]
                face_indices = None
                if isinstance(result, tuple):
                    # mesh.nearest.on_surface(points) zwraca (closest_points, distance, triangle_id) -
                    # indeks trojkata jest na pozycji 2, nie 1 (tam jest dystans).
                    if len(result) >= 1:
                        nearest_points = np.asarray(result[0], dtype=float)
                    if len(result) >= 3:
                        face_indices = np.asarray(result[2])
                else:
                    nearest_points = np.asarray(result, dtype=float)
                if nearest_points.ndim == 1:
                    nearest_points = nearest_points.reshape(1, -1)
                projected[remaining_idx] = nearest_points
                if face_indices is not None and len(face_indices) > 0:
                    face_indices = face_indices.astype(int)
                    if len(face_indices) != len(remaining_idx):
                        face_indices = np.resize(face_indices, len(remaining_idx))
                    nrm = mesh_ref.face_normals[face_indices]
                    if nrm.ndim == 1:
                        nrm = nrm.reshape(1, -1)
                    norm = np.linalg.norm(nrm, axis=1, keepdims=True)
                    nrm = nrm / np.where(norm > 1e-9, norm, 1.0)
                    normals[remaining_idx] = nrm

        return projected, normals

    def _get_projection_mesh(self, for_preview=False):
        """Zwraca (budując i cache'ując w razie potrzeby) lekką siatkę używaną
        wyłącznie do rzutowania promieni (ray casting) na powierzchnię.

        Rzutowanie promieni na pełnej siatce z milionami trójkątów jest zbyt
        wolne i potrafi zawiesić UI (np. przy generowaniu podglądu ścieżki
        szyku), dlatego tutaj ZAWSZE wymuszamy uproszczenie do rozsądnej
        liczby trójkątów, niezależnie od siatki użytej do samego
        wyświetlania podglądu 3D.
        """
        if self.mesh is None:
            return None
        if for_preview and self._projection_mesh_fast is not None:
            return self._projection_mesh_fast
        if for_preview and self._display_mesh is not None:
            self._projection_mesh_fast = self._display_mesh
            return self._projection_mesh_fast
        if (not for_preview) and self._projection_mesh is not None:
            return self._projection_mesh
        try:
            face_count = len(self.mesh.faces)
        except Exception:
            face_count = 0
        target_faces = 120000
        if for_preview:
            if face_count > 150000:
                target_faces = min(25000, max(8000, int(face_count * 0.015)))
            else:
                target_faces = min(50000, max(12000, int(max(1, face_count) * 0.20)))
        elif face_count > 150000:
            target_faces = min(120000, max(30000, int(face_count * 0.10)))
        if face_count > 150000:
            self.log(f"[Tab 2] Upraszczam siatkę do rzutowania promieni ({face_count} -> ~{target_faces} trójkątów), aby uniknąć zawieszenia.")
        projection_mesh = self._build_preview_mesh(self.mesh, target_faces=target_faces, force=True)
        projection_mesh = self._prepare_projection_mesh_surface(projection_mesh, fast_mode=for_preview)
        if for_preview:
            self._projection_mesh_fast = projection_mesh
            return self._projection_mesh_fast
        self._projection_mesh = projection_mesh
        return self._projection_mesh

    def _get_boolean_source_mesh(self):
        if self._source_mesh is not None:
            return self._source_mesh
        return self.mesh

    def _prepare_projection_mesh_surface(self, mesh, fast_mode=False):
        """Napraw i wygładź siatkę używaną tylko do rzutowania promieni.

        Surowe siatki ze skanu 3D bywają dziurawe i zaszumione (drobne piki,
        niepołączone wierzchołki). Bez naprawy/wygładzenia szyk "kopiuje"
        każdy taki szum, przez co ścieżka wygląda na poszarpaną. Chcemy,
        żeby wzorzec podążał za OGÓLNYM kształtem bryły - jak taśma naklejona
        na wazon - więc naprawiamy dziury/normalne, a potem wygładzamy
        powierzchnię filtrem Taubina (nie kurczy modelu, w przeciwieństwie
        do zwykłego wygładzania Laplace'a).
        """
        if mesh is None:
            return None
        prepared = mesh
        try:
            filtered = extract_external_surface_mesh(prepared)
            if filtered is not None:
                try:
                    before_faces = int(len(prepared.faces))
                    after_faces = int(len(filtered.faces))
                except Exception:
                    before_faces = 0
                    after_faces = 0
                if before_faces > 0 and after_faces > 0 and after_faces < before_faces:
                    self.log(
                        f"[Tab 2] Filtr powierzchni zewnętrznej (podgląd/szyk): {before_faces} -> {after_faces} trójkątów."
                    )
                prepared = filtered
        except Exception as exc:
            self.log(f"[Tab 2] Filtr powierzchni zewnętrznej nie powiódł się: {exc}")
        try:
            if not fast_mode:
                prepared = repair_mesh_for_boolean(prepared)
        except Exception as exc:
            self.log(f"[Tab 2] Naprawa siatki do rzutowania nie powiodła się: {exc}")
            pass
        try:
            smoothed = prepared.copy()
            if len(smoothed.faces) <= 250000:
                iterations = 2 if fast_mode else 6
                trimesh.smoothing.filter_taubin(smoothed, lamb=0.5, nu=-0.53, iterations=iterations)
            prepared = smoothed
        except Exception as exc:
            self.log(f"[Tab 2] Wygładzanie siatki do rzutowania nie powiodło się: {exc}")
        return prepared

    def _build_preview_mesh(self, mesh, target_faces, force=False):
        return self._build_preview_mesh_impl(mesh, target_faces=target_faces, force=force)

    def _build_preview_mesh_impl(self, mesh, target_faces, force=False):
        if mesh is None:
            return None
        try:
            face_count = len(mesh.faces)
        except Exception:
            return mesh
        if face_count <= target_faces:
            return mesh
        if face_count > 1500000 and not force:
            return mesh
        if face_count > 400000 and not force:
            target_faces = min(target_faces, 40000)
        try:
            reduced = mesh.simplify_quadric_decimation(face_count=target_faces, aggression=6)
            if reduced is not None and len(reduced.faces) > 0:
                return reduced
        except Exception as exc:
            self.log(f"[Tab 2] Uproszczenie siatki podglądu nie powiodło się: {exc}")
        try:
            mesh_pv = pv.wrap(mesh)
            if not mesh_pv.is_all_triangles:
                mesh_pv = mesh_pv.triangulate()
            reduction = 1.0 - min(0.99, max(0.0, float(target_faces) / float(face_count)))
            reduced_pv = mesh_pv.decimate_pro(reduction, preserve_topology=True)
            faces_arr = np.asarray(reduced_pv.faces)
            if faces_arr.size >= 4:
                faces_tri = faces_arr.reshape(-1, 4)[:, 1:4]
                reduced_tm = trimesh.Trimesh(
                    vertices=np.asarray(reduced_pv.points),
                    faces=faces_tri,
                    process=False,
                )
                if len(reduced_tm.faces) > 0:
                    return reduced_tm
        except Exception as exc:
            self.log(f"[Tab 2] PyVista uproszczenie siatki podglądu nie powiodło się: {exc}")
        return mesh

    def _populate_path_row_selector(self, row_ids):
        previous_index = self.combo_path_row.currentIndex()
        self.combo_path_row.blockSignals(True)
        self.combo_path_row.clear()
        for idx, row_id in enumerate(row_ids):
            self.combo_path_row.addItem(f"Rząd {idx + 1}", row_id)
        self.combo_path_row.blockSignals(False)
        if self.combo_path_row.count() > 0:
            self.combo_path_row.setCurrentIndex(max(0, min(self.combo_path_row.count() - 1, previous_index if previous_index >= 0 else 0)))

    def _on_working_stamp_pose_changed(self):
        if self._syncing_ui or self.stamp_mesh is None:
            return
        self.stamp_position_confirmed = False
        self._working_stamp_base_transform = self._build_transform_from_params(
            self.spin_stamp_x.value(),
            self.spin_stamp_y.value(),
            self.spin_stamp_z.value(),
            self.spin_stamp_rx.value(),
            self.spin_stamp_ry.value(),
            self.spin_stamp_rz.value(),
        )
        if self._working_stamp_widget is not None:
            self._cancel_working_stamp_widget()
        self._refresh_mesh_preview()

    @staticmethod
    def _decompose_transform(T):
        trans = trimesh.transformations.translation_from_matrix(T)
        rot = np.array(T, copy=True)
        rot[:3, 3] = 0
        try:
            rx, ry, rz = trimesh.transformations.euler_from_matrix(rot, axes='sxyz')
        except Exception:
            rx = ry = rz = 0.0
        return (trans[0], trans[1], trans[2], math.degrees(rx), math.degrees(ry), math.degrees(rz))

    def _build_transform_from_params(self, x, y, z, rx, ry, rz):
        transform = trimesh.transformations.euler_matrix(math.radians(rx), math.radians(ry), math.radians(rz), 'sxyz')
        transform[:3, 3] = [x, y, z]
        return transform

    def _set_working_stamp_pose_fields(self, x, y, z, rx, ry, rz):
        self._syncing_ui = True
        try:
            self.spin_stamp_x.setValue(float(x))
            self.spin_stamp_y.setValue(float(y))
            self.spin_stamp_z.setValue(float(z))
            self.spin_stamp_rx.setValue(float(rx))
            self.spin_stamp_ry.setValue(float(ry))
            self.spin_stamp_rz.setValue(float(rz))
        finally:
            self._syncing_ui = False
        self._working_stamp_base_transform = self._build_transform_from_params(x, y, z, rx, ry, rz)

    def _build_working_stamp_halo_mesh(self):
        if self.stamp_mesh is None:
            return None
        extents = self.stamp_mesh.bounding_box.extents
        w = extents[0] * 1.5
        h = extents[1] * 1.5
        return pv.Plane(center=(0, 0, 0), direction=(0, 0, 1), i_size=w, j_size=h, i_resolution=10, j_resolution=10)

    def _build_working_stamp_axes_meshes(self):
        if self.stamp_mesh is None:
            return []
        size = max(self.stamp_mesh.bounding_box.extents) * 0.6
        radius = size * 0.025
        meshes = []
        meshes.append(pv.Line((0, 0, 0), (size, 0, 0)).tube(radius=radius))
        meshes.append(pv.Line((0, 0, 0), (0, size, 0)).tube(radius=radius))
        meshes.append(pv.Line((0, 0, 0), (0, 0, size)).tube(radius=radius))
        return meshes

    def _update_working_stamp_helpers(self, user_matrix=None):
        if self.stamp_mesh is None:
            return
        if user_matrix is None:
            user_matrix = getattr(self._working_stamp_actor, 'user_matrix', None)
        if user_matrix is None:
            user_matrix = np.eye(4)
        combined = np.array(user_matrix) @ (self._working_stamp_base_transform if self._working_stamp_base_transform is not None else np.eye(4))
        if self._working_stamp_halo_actor is not None:
            self._working_stamp_halo_actor.user_matrix = combined
        for actor in self._working_stamp_axes_actors:
            actor.user_matrix = combined

    def _cancel_working_stamp_widget(self):
        if self._working_stamp_widget is not None:
            try:
                self._working_stamp_widget.remove()
            except Exception:
                pass
            self._working_stamp_widget = None
        try:
            self.plotter.remove_actor(self._working_stamp_live_name, render=False)
        except Exception:
            pass
        self._working_stamp_actor = None
        try:
            self.plotter.remove_actor(self._working_stamp_halo_name, render=False)
        except Exception:
            pass
        self._working_stamp_halo_actor = None
        for name in self._working_stamp_axes_names:
            try:
                self.plotter.remove_actor(name, render=False)
            except Exception:
                pass
        self._working_stamp_axes_actors = []

    def _on_working_stamp_widget_interact(self, user_matrix):
        combined = np.array(user_matrix) @ (self._working_stamp_base_transform if self._working_stamp_base_transform is not None else np.eye(4))
        x, y, z, rx, ry, rz = self._decompose_transform(combined)
        self._set_working_stamp_pose_fields(x, y, z, rx, ry, rz)
        self._update_working_stamp_helpers(user_matrix)

    def _on_working_stamp_widget_release(self, user_matrix):
        self._on_working_stamp_widget_interact(user_matrix)
        self.log("[Tab 2] Pozycja stempla zaktualizowana interaktywnie.")

    def start_working_stamp_widget(self):
        if self.stamp_mesh is None:
            QMessageBox.warning(self, "Brak stempla", "Najpierw wczytaj stempel.")
            return
        if not self._last_path_rows:
            QMessageBox.warning(self, "Brak ścieżki szyku", "Najpierw wygeneruj podgląd ścieżki szyku.")
            return
        if self._working_stamp_base_transform is None:
            self._working_stamp_base_transform = self._build_transform_from_params(
                self.spin_stamp_x.value(), self.spin_stamp_y.value(), self.spin_stamp_z.value(),
                self.spin_stamp_rx.value(), self.spin_stamp_ry.value(), self.spin_stamp_rz.value(),
            )
        preview_mesh = self.stamp_mesh.copy()
        bounds = preview_mesh.bounds
        center = np.array([
            (bounds[0][0] + bounds[1][0]) / 2.0,
            (bounds[0][1] + bounds[1][1]) / 2.0,
            (bounds[0][2] + bounds[1][2]) / 2.0,
        ], dtype=float)
        preview_mesh.apply_translation(-center)
        preview_mesh.apply_transform(self._working_stamp_base_transform)
        self._cancel_working_stamp_widget()
        self._working_stamp_actor = self.plotter.add_mesh(pv.wrap(preview_mesh), color=(0.98, 0.72, 0.18), name=self._working_stamp_live_name)
        halo_mesh = self._build_working_stamp_halo_mesh()
        if halo_mesh is not None:
            self._working_stamp_halo_actor = self.plotter.add_mesh(halo_mesh, style='wireframe', color=(0.98, 0.72, 0.18), opacity=0.25, line_width=1, name=self._working_stamp_halo_name)
            self._working_stamp_halo_actor.user_matrix = np.eye(4)
        axes_meshes = self._build_working_stamp_axes_meshes()
        axes_colors = ['red', 'green', 'blue']
        for mesh, color, name in zip(axes_meshes, axes_colors, self._working_stamp_axes_names):
            actor = self.plotter.add_mesh(mesh, color=color, opacity=0.85, line_width=4, name=name)
            actor.user_matrix = np.eye(4)
            self._working_stamp_axes_actors.append(actor)
        self._update_working_stamp_helpers(np.eye(4))
        self._working_stamp_widget = self.plotter.add_affine_transform_widget(
            self._working_stamp_actor,
            scale=2.0,
            interact_callback=self._on_working_stamp_widget_interact,
            release_callback=self._on_working_stamp_widget_release,
        )
        self.stamp_position_confirmed = False
        self.plotter.render()
        self.log("[Tab 2] Widget stempla aktywny - ustaw pozycję i kliknij '💾 Zapisz pozycję stempla'.")
        self.update_status()

    def confirm_working_stamp_position(self):
        if self.stamp_mesh is None:
            return
        if self._working_stamp_actor is not None:
            extra = getattr(self._working_stamp_actor, 'user_matrix', None)
            if extra is not None:
                self._working_stamp_base_transform = np.array(extra) @ (self._working_stamp_base_transform if self._working_stamp_base_transform is not None else np.eye(4))
                x, y, z, rx, ry, rz = self._decompose_transform(self._working_stamp_base_transform)
                self._set_working_stamp_pose_fields(x, y, z, rx, ry, rz)
        self._cancel_working_stamp_widget()
        self.stamp_position_confirmed = True
        self._refresh_mesh_preview()
        self.log(f"[Tab 2] Pozycja bazowa stempla zapisana (x={self.spin_stamp_x.value():.1f}, y={self.spin_stamp_y.value():.1f}, z={self.spin_stamp_z.value():.1f}, rx={self.spin_stamp_rx.value():.1f}st, ry={self.spin_stamp_ry.value():.1f}st, rz={self.spin_stamp_rz.value():.1f}st).")
        self.open_section(self.sec_actions)
        self.update_status()

    def _get_selected_path_endpoint(self, place):
        if not self._last_path_rows or self.combo_path_row.count() == 0:
            return None, None
        row_index = max(0, min(len(self._last_path_rows) - 1, self.combo_path_row.currentIndex()))
        row_points = np.asarray(self._last_path_rows[row_index], dtype=float)
        if len(row_points) == 0:
            return None, None
        axis_idx = ["X", "Y", "Z"].index(self.combo_axis.currentText())
        if place == 'bottom':
            point = row_points[int(np.argmin(row_points[:, axis_idx]))]
        else:
            point = row_points[int(np.argmax(row_points[:, axis_idx]))]
        projected, normals = self._project_points_to_surface(np.asarray(point, dtype=float).reshape(1, 3), mesh_override=self._get_projection_mesh())
        if len(projected) == 0:
            return None, None
        return np.asarray(projected[0], dtype=float), np.asarray(normals[0], dtype=float)

    def _build_anchor_transform(self, point, normal):
        transform = np.eye(4)
        if self.chk_align_normal.isChecked():
            transform = self._build_alignment_transform(normal)
        transform[:3, 3] = np.asarray(point, dtype=float)
        return transform

    def _build_working_stamp_copy(self):
        if self.stamp_mesh is None:
            return None
        stamp_copy = self.stamp_mesh.copy()
        bounds = stamp_copy.bounds
        center = np.array([
            (bounds[0][0] + bounds[1][0]) / 2.0,
            (bounds[0][1] + bounds[1][1]) / 2.0,
            (bounds[0][2] + bounds[1][2]) / 2.0,
        ], dtype=float)
        stamp_copy.apply_translation(-center)
        transform = self._working_stamp_base_transform
        if transform is None:
            transform = self._build_transform_from_params(
                self.spin_stamp_x.value(), self.spin_stamp_y.value(), self.spin_stamp_z.value(),
                self.spin_stamp_rx.value(), self.spin_stamp_ry.value(), self.spin_stamp_rz.value(),
            )
        stamp_copy.apply_transform(transform)
        return stamp_copy

    def _add_working_stamp_preview(self):
        if self.plotter is None or self.stamp_mesh is None:
            return
        stamp_preview = self._build_working_stamp_copy()
        if stamp_preview is None:
            return
        mesh_pv = pv.wrap(stamp_preview)
        name = f"surface_working_stamp_{len(self._preview_actor_names)}"
        self.plotter.add_mesh(
            mesh_pv,
            color=(0.98, 0.72, 0.18),
            opacity=0.92,
            show_edges=self.chk_edges.isChecked(),
            name=name,
        )
        self._preview_actor_names.append(name)
        self.plotter.render()

    def place_working_stamp(self, place):
        if self.stamp_mesh is None:
            return
        if not self._last_path_rows:
            QMessageBox.warning(self, "Brak ścieżki szyku", "Najpierw wygeneruj podgląd ścieżki szyku.")
            return
        point, normal = self._get_selected_path_endpoint(place)
        if point is None or normal is None:
            QMessageBox.warning(self, "Brak punktu zaczepienia", "Nie udało się wyznaczyć punktu zaczepienia na wybranym rzędzie ścieżki.")
            return
        self._working_stamp_anchor_place = place
        anchor_transform = self._build_anchor_transform(point + np.asarray(normal, dtype=float) * self.spin_normal_offset.value(), normal)
        x, y, z, rx, ry, rz = self._decompose_transform(anchor_transform)
        self._set_working_stamp_pose_fields(x, y, z, rx, ry, rz)
        self.stamp_position_confirmed = False
        self._cancel_working_stamp_widget()
        self._refresh_mesh_preview()

    def reset_working_stamp_pose(self):
        self.stamp_position_confirmed = False
        self.place_working_stamp("top")

    def _add_path_preview(self, row_points, row_idx):
        if self.plotter is None:
            return
        points_arr = np.asarray(row_points, dtype=float)
        if len(points_arr) < 2:
            return
        try:
            path_poly = pv.lines_from_points(points_arr, close=False)
        except Exception:
            return
        name = f"surface_path_{row_idx}_{len(self._preview_actor_names)}"
        self.plotter.add_mesh(
            path_poly,
            color=(0.15, 0.95, 0.55),
            line_width=4,
            opacity=1.0,
            show_edges=False,
            name=name,
        )
        self._preview_actor_names.append(name)

    def _add_stamps_batch_preview(self, placements):
        """Dodaj podgląd wszystkich stempli i znaczników lądowania NA RAZ, jako
        dwie połączone siatki (zamiast osobnego aktora VTK + pełnego renderu
        sceny na KAŻDY pojedynczy punkt szyku).

        Wcześniej dla N punktów szyku wykonywano N*2 wywołań `add_mesh` i N*2
        pełnych renderów całej sceny (łącznie z dużą siatką bryły) - dla wzorów
        liczących setki/tysiące punktów to było główne źródło "zamulenia" przy
        generowaniu podglądu szyku. Scalenie w jedną siatkę na typ obiektu daje
        dokładnie ten sam wygląd, ale przy stałej (bardzo małej) liczbie aktorów
        i jednym renderze na końcu `_refresh_mesh_preview`.
        """
        if self.plotter is None or not placements:
            return
        manual_delta = self._compute_manual_pose_delta()
        stamp_copies = []
        centers = []
        for anchor, normal, scale in placements:
            if self.stamp_mesh is not None:
                stamp_copy = self._build_stamp_copy(anchor, normal, scale, manual_delta=manual_delta)
                if stamp_copy is not None:
                    stamp_copies.append(stamp_copy)
            centers.append(anchor)
        if stamp_copies:
            try:
                combined = trimesh.util.concatenate(stamp_copies) if len(stamp_copies) > 1 else stamp_copies[0]
            except Exception:
                combined = stamp_copies[0]
            try:
                mesh_pv = pv.wrap(combined)
                name = "surface_preview_stamps"
                self.plotter.add_mesh(
                    mesh_pv,
                    color=(0.95, 0.65, 0.2),
                    opacity=0.85,
                    show_edges=self.chk_edges.isChecked(),
                    name=name,
                )
                self._preview_actor_names.append(name)
            except Exception as exc:
                self.log(f"[Tab 2] Nie udało się narysować podglądu stempli: {exc}")
        if centers:
            try:
                centers_arr = np.asarray(centers, dtype=float)
                markers = pv.PolyData(centers_arr).glyph(geom=pv.Sphere(radius=0.5), orient=False, scale=False)
                name = "surface_landing_markers"
                self.plotter.add_mesh(
                    markers,
                    color=(0.95, 0.15, 0.15),
                    opacity=0.95,
                    show_edges=False,
                    name=name,
                )
                self._preview_actor_names.append(name)
            except Exception as exc:
                self.log(f"[Tab 2] Nie udało się narysować znaczników lądowania: {exc}")

    def _show_model_axes(self):
        mesh_ref = self._display_mesh if self._display_mesh is not None else self.mesh
        if self.plotter is None or mesh_ref is None:
            return
        for actor_name in self._axis_actor_names:
            try:
                self.plotter.remove_actor(actor_name, render=False)
            except Exception:
                pass
        self._axis_actor_names = []
        bounds = mesh_ref.bounds
        center = np.array([(bounds[0][0] + bounds[1][0]) / 2.0,
                           (bounds[0][1] + bounds[1][1]) / 2.0,
                           (bounds[0][2] + bounds[1][2]) / 2.0])
        scale = max(1.0, max(bounds[1] - bounds[0])) * 0.2
        line_source = pv.Line(center, center + np.array([scale, 0, 0]))
        line_y = pv.Line(center, center + np.array([0, scale, 0]))
        line_z = pv.Line(center, center + np.array([0, 0, scale]))
        self.plotter.add_mesh(line_source, color='red', line_width=3, name='surface_axis_x')
        self.plotter.add_mesh(line_y, color='green', line_width=3, name='surface_axis_y')
        self.plotter.add_mesh(line_z, color='blue', line_width=3, name='surface_axis_z')
        self._axis_actor_names = ['surface_axis_x', 'surface_axis_y', 'surface_axis_z']

    def _add_result_preview(self, result_mesh):
        if self.plotter is None or result_mesh is None:
            return
        mesh_pv = pv.wrap(result_mesh)
        name = f"surface_result_{len(self._preview_actor_names)}"
        self.plotter.add_mesh(
            mesh_pv,
            color=(0.95, 0.35, 0.35),
            opacity=0.9,
            show_edges=self.chk_edges.isChecked(),
            name=name,
        )
        self._preview_actor_names.append(name)

    def _compute_manual_pose_delta(self):
        """Oblicz RAZ przesunięcie (delta) pomiędzy zapisaną ręczną pozycją
        stempla a punktem odniesienia na ścieżce.

        Ta sama delta jest potem używana dla KAŻDEGO punktu szyku, zamiast
        ponownie rzutować punkt odniesienia na powierzchnię (ray casting) przy
        każdym pojedynczym stemplu - dla wzorów z setkami/tysiącami punktów
        było to główne, ukryte źródło zamulenia (ten sam wynik liczony od nowa
        za każdym razem w pętli).
        """
        if not (self.stamp_position_confirmed and self._last_path_rows and self.combo_path_row.count() > 0):
            return None
        manual_transform = self._build_transform_from_params(
            self.spin_stamp_x.value(),
            self.spin_stamp_y.value(),
            self.spin_stamp_z.value(),
            self.spin_stamp_rx.value(),
            self.spin_stamp_ry.value(),
            self.spin_stamp_rz.value(),
        )
        ref_point, ref_normal = self._get_selected_path_endpoint(self._working_stamp_anchor_place)
        if ref_point is None or ref_normal is None:
            return None
        ref_anchor = self._build_anchor_transform(ref_point + np.asarray(ref_normal, dtype=float) * self.spin_normal_offset.value(), ref_normal)
        try:
            return np.linalg.inv(ref_anchor) @ manual_transform
        except Exception:
            return None

    def _build_stamp_copy(self, point, normal, scale=1.0, manual_delta=_AUTO_DELTA):
        if self.stamp_mesh is None:
            return None
        stamp_copy = self.stamp_mesh.copy()
        bounds = stamp_copy.bounds
        center = np.array([
            (bounds[0][0] + bounds[1][0]) / 2.0,
            (bounds[0][1] + bounds[1][1]) / 2.0,
            (bounds[0][2] + bounds[1][2]) / 2.0,
        ], dtype=float)
        stamp_copy.apply_translation(-center)
        if scale != 1.0:
            stamp_copy.apply_scale(scale)

        final_transform = None
        if manual_delta is _AUTO_DELTA:
            manual_delta = self._compute_manual_pose_delta()
        if manual_delta is not None:
            target_anchor = self._build_anchor_transform(point, normal)
            final_transform = target_anchor @ manual_delta
        if final_transform is None:
            final_transform = self._build_anchor_transform(point, normal)

        stamp_copy.apply_transform(final_transform)
        return stamp_copy

    def _build_alignment_transform(self, normal):
        normal = np.array(normal, dtype=float)
        norm = np.linalg.norm(normal)
        if norm < 1e-9:
            normal = np.array([0.0, 0.0, 1.0])
        else:
            normal = normal / norm
        z_axis = np.array([0.0, 0.0, 1.0])
        if np.allclose(normal, z_axis):
            return np.eye(4)
        axis = np.cross(z_axis, normal)
        axis_norm = np.linalg.norm(axis)
        if axis_norm < 1e-9:
            return np.eye(4)
        axis = axis / axis_norm
        angle = math.acos(max(-1.0, min(1.0, np.dot(z_axis, normal))))
        return trimesh.transformations.rotation_matrix(angle, axis)

    def _button_style(self, color):
        return f"""
            QPushButton {{
                background-color: {color}; color: {DARK_BG};
                border: none; border-radius: 4px; padding: 8px;
                font-weight: bold; font-size: 12px;
            }}
            QPushButton:hover {{ background-color: {self._lighter_color(color)}; }}
            QPushButton:pressed {{ background-color: {self._darker_color(color)}; }}
        """

    def _combo_style(self):
        return f"""
            QComboBox {{
                background-color: {DARK_INPUT_BG}; color: {DARK_TEXT};
                border: 1px solid {DARK_BORDER}; border-radius: 4px; padding: 4px;
            }}
        """

    def _lighter_color(self, hex_color, factor=1.2):
        hex_color = hex_color.lstrip('#')
        r = min(255, int(int(hex_color[0:2], 16) * factor))
        g = min(255, int(int(hex_color[2:4], 16) * factor))
        b = min(255, int(int(hex_color[4:6], 16) * factor))
        return f"#{r:02x}{g:02x}{b:02x}"

    def _darker_color(self, hex_color, factor=0.8):
        hex_color = hex_color.lstrip('#')
        r = int(int(hex_color[0:2], 16) * factor)
        g = int(int(hex_color[2:4], 16) * factor)
        b = int(int(hex_color[4:6], 16) * factor)
        return f"#{r:02x}{g:02x}{b:02x}"
