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
    QPushButton, QComboBox, QCheckBox, QFileDialog, QMessageBox, QApplication, QFrame, QProgressBar,
    QListWidget, QListWidgetItem, QAbstractItemView, QToolButton
)
from PySide6.QtCore import Qt, QEvent

from concurrent.futures import ThreadPoolExecutor, as_completed
from shared_core import (
    DARK_BG, DARK_PANEL, DARK_BORDER, DARK_TEXT, DARK_TEXT_DIM,
    DARK_ACCENT_RED, DARK_ACCENT_GREEN, DARK_ACCENT_BLUE, DARK_ACCENT_PURPLE,
    DARK_ACCENT_ORANGE, DARK_ACCENT_CYAN, DARK_ACCENT_YELLOW,
    DARK_INPUT_BG,
    CustomDoubleSpinBox, CustomSpinBox, CollapsibleSection, repair_mesh_for_boolean,
    ComputeWorker, MAX_WORKERS, SEGMENT_OVERLAP,
)
from pipe_mode import generate_hole_positions

# Sentinel używany przez `_build_stamp_copy` do odróżnienia "nie podano delty, policz
# sam" od jawnego `None`.
_AUTO_DELTA = object()


class ClickableStepLabel(QLabel):
    """Etykieta kroku z możliwością kliknięcia do szybkiej nawigacji w accordionie."""
    def __init__(self, text="", parent=None, on_click=None):
        super().__init__(text, parent)
        self._on_click = on_click
        self.setCursor(Qt.PointingHandCursor)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self._on_click:
            self._on_click()
        super().mousePressEvent(event)


def compute_scale_for_radius(radius, radius_min, radius_max, scale_min, scale_max):
    if radius_max <= radius_min:
        return scale_min
    if radius <= radius_min:
        return scale_min
    if radius >= radius_max:
        return scale_max
    ratio = (radius - radius_min) / (radius_max - radius_min)
    return scale_min + (scale_max - scale_min) * ratio


def check_min_spacing(placements, min_spacing):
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
    try:
        n_faces = len(mesh.faces)
    except Exception:
        return 100
    if n_faces < 100_000:
        return 250
    elif n_faces < 500_000:
        return 120
    else:
        return 60


def _segment_mesh_for_boolean(mesh, segment_count):
    """Dzieli bryłę na segmenty wzdłuż najdłuższej osi bounding-box."""
    if segment_count <= 1:
        return [mesh]
    bounds = mesh.bounds  # shape (2, 3)
    extents = bounds[1] - bounds[0]
    axis = int(np.argmax(extents))  # najdłuższa oś: 0=X, 1=Y, 2=Z
    axis_min = float(bounds[0, axis])
    axis_max = float(bounds[1, axis])
    seg_len = (axis_max - axis_min) / segment_count

    # Rozmiary prostopadłościanu do cięcia – z zapasem
    other_extents = [extents[i] + 20.0 for i in range(3)]

    segments = []
    for i in range(segment_count):
        lo = axis_min + i * seg_len - SEGMENT_OVERLAP / 2
        hi = axis_min + (i + 1) * seg_len + SEGMENT_OVERLAP / 2
        box_extents = list(other_extents)
        box_extents[axis] = hi - lo
        cutter = trimesh.creation.box(extents=box_extents)
        center = [(bounds[0, j] + bounds[1, j]) / 2.0 for j in range(3)]
        center[axis] = (lo + hi) / 2.0
        cutter.apply_translation(center)
        try:
            seg = mesh.intersection(cutter, engine='manifold', check_volume=False)
            if seg is not None and len(seg.vertices) > 0:
                segments.append(seg)
        except Exception:
            # awaryjny fallback – przytnij wierzchołki
            seg = mesh.copy()
            mask = (seg.vertices[:, axis] >= lo) & (seg.vertices[:, axis] <= hi)
            if np.any(mask):
                seg.update_vertices(mask)
            segments.append(seg)
    return segments


def _assign_stamps_to_segments(stamp_copies, segment_bounds_list, axis):
    """Przydziela gotowe kopie stempli do segmentów po nakładaniu się AABB."""
    segment_stamps = [[] for _ in range(len(segment_bounds_list))]
    for idx, stamp in enumerate(stamp_copies):
        try:
            s_min = float(stamp.bounds[0, axis])
            s_max = float(stamp.bounds[1, axis])
        except Exception:
            for lst in segment_stamps:
                lst.append(idx)
            continue
        for seg_idx, (seg_lo, seg_hi) in enumerate(segment_bounds_list):
            if s_min <= seg_hi and s_max >= seg_lo:
                segment_stamps[seg_idx].append(idx)
    return segment_stamps


def _process_segment_with_copies(seg_mesh, stamp_copies, stamp_indices, union_mode, batch_size):
    """Wykonuje boolean na pojedynczym segmencie używając gotowych kopii stempli."""
    if seg_mesh is None or len(seg_mesh.vertices) == 0:
        return seg_mesh, 0, []
    if not stamp_indices:
        return seg_mesh, 0, []

    engines = ['manifold', 'blender']
    result = seg_mesh
    applied = 0
    errors = []

    relevant = [stamp_copies[i] for i in stamp_indices]

    for start in range(0, len(relevant), batch_size):
        batch = relevant[start:start + batch_size]

        # Najpierw złącz wszystkie stemple w partii w jedną siatkę (szybciej)
        if len(batch) > 1:
            try:
                combined = trimesh.boolean.union(batch, engine='manifold', check_volume=False)
                batch_to_apply = [combined] if (combined is not None and len(combined.vertices) > 0) else batch
            except Exception:
                batch_to_apply = batch
        else:
            batch_to_apply = batch

        candidate = None
        for engine in engines:
            try:
                if union_mode:
                    candidate = trimesh.boolean.union([result] + batch_to_apply, engine=engine, check_volume=False)
                else:
                    candidate = trimesh.boolean.difference([result] + batch_to_apply, engine=engine, check_volume=False)
                if candidate is not None and len(candidate.vertices) > 0:
                    break
            except Exception:
                candidate = None

        if candidate is not None and len(candidate.vertices) > 0:
            result = candidate
            applied += len(batch)
        else:
            # Awaria partii – spróbuj po jednym
            for local_i, stamp in enumerate(batch):
                cand = None
                for engine in engines:
                    try:
                        if union_mode:
                            cand = trimesh.boolean.union([result, stamp], engine=engine, check_volume=False)
                        else:
                            cand = trimesh.boolean.difference([result, stamp], engine=engine, check_volume=False)
                        if cand is not None and len(cand.vertices) > 0:
                            break
                    except Exception:
                        cand = None
                if cand is not None and len(cand.vertices) > 0:
                    result = cand
                    applied += 1
                else:
                    errors.append(f"Stempel #{stamp_indices[start + local_i] + 1}: wszystkie silniki zawiodły")

    return result, applied, errors


def apply_stamps_batched(base_mesh, stamp_copies, union_mode=False, progress_callback=None):
    """
    Wykonuje operację Boolean z segmentacją przestrzenną i przetwarzaniem równoległym.
    Bryla jest dzielona na segmenty wzdłuż najdłuższej osi; każdy segment jest
    przetwarzany równolegle w osobnym wątku. Na końcu segmenty są łączone przez union.
    """
    total = len(stamp_copies)
    applied = 0
    errors = []

    if total == 0:
        return base_mesh.copy(), applied, errors

    # Dobierz liczbę segmentów do liczby dostępnych wątków i rozmiaru problemu
    n_segments = min(MAX_WORKERS * 2, max(1, total // 20))
    n_segments = max(1, min(n_segments, 16))  # ogranicz do 16

    segments = _segment_mesh_for_boolean(base_mesh, n_segments)
    if not segments:
        segments = [base_mesh.copy()]

    # Wyznacz oś segmentacji i granice segmentów
    bounds = base_mesh.bounds
    extents = bounds[1] - bounds[0]
    axis = int(np.argmax(extents))
    segment_bounds_list = []
    for seg in segments:
        try:
            segment_bounds_list.append((float(seg.bounds[0, axis]), float(seg.bounds[1, axis])))
        except Exception:
            segment_bounds_list.append((float(bounds[0, axis]), float(bounds[1, axis])))

    segment_stamp_indices = _assign_stamps_to_segments(stamp_copies, segment_bounds_list, axis)

    batch_size = max(1, _boolean_batch_size(base_mesh))

    # Przetwarzaj segmenty równolegle
    seg_results = [None] * len(segments)
    seg_applied = [0] * len(segments)
    seg_errors = [[] for _ in range(len(segments))]
    completed_count = 0

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {}
        for i, (seg, indices) in enumerate(zip(segments, segment_stamp_indices)):
            future = executor.submit(
                _process_segment_with_copies,
                seg, stamp_copies, indices, union_mode, batch_size,
            )
            futures[future] = i

        for future in as_completed(futures):
            seg_idx = futures[future]
            try:
                seg_results[seg_idx], seg_applied[seg_idx], seg_err = future.result()
                seg_errors[seg_idx] = seg_err
            except Exception as exc:
                seg_results[seg_idx] = segments[seg_idx]
                seg_errors[seg_idx] = [f"Segment {seg_idx}: {exc}"]
            completed_count += 1
            if progress_callback:
                # Raportuj postęp proporcjonalnie do liczby segmentów
                progress_callback(completed_count, len(segments))

    applied = sum(seg_applied)
    for seg_err in seg_errors:
        errors.extend(seg_err)

    # Połącz segmenty
    valid_segs = [s for s in seg_results if s is not None and len(s.vertices) > 0]
    if not valid_segs:
        return base_mesh.copy(), 0, errors + ["Wszystkie segmenty zawiodły — zwracam oryginalną bryłę"]

    if len(valid_segs) == 1:
        result = valid_segs[0]
    elif union_mode:
        # Tryb union: segmenty są szczelne, można bezpiecznie użyć boolean union
        try:
            result = trimesh.boolean.union(valid_segs, engine='manifold', check_volume=False)
            if result is None or len(result.vertices) == 0:
                raise ValueError("union zwrócił pustą siatkę")
            result.merge_vertices()
            trimesh.repair.fix_normals(result)
        except Exception as exc:
            errors.append(f"Łączenie segmentów (union) — fallback concatenate: {exc}")
            result = trimesh.util.concatenate(valid_segs)
            result.merge_vertices()
    else:
        # Tryb difference: po wycięciu otworów segmenty są nieszczelne —
        # boolean union na nieszczelnych siatkach zawodzi (pusta siatka).
        # Używamy concatenate + merge_vertices żeby skleić granice segmentów.
        result = trimesh.util.concatenate(valid_segs)
        result.merge_vertices(merge_tex=True, merge_norm=True)
        trimesh.repair.fix_normals(result)

    # Jedna naprawa po wszystkich operacjach
    if result is not None and len(result.vertices) > 0:
        result = repair_mesh_for_boolean(result)

    return result, applied, errors

def resolve_pattern_span(bottom_value, top_value, fallback_height):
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


def remove_path_jump_outliers(points, jump_factor=4.0, min_jump=2.0):
    points_arr = np.asarray(points, dtype=float)
    if points_arr.ndim == 1:
        points_arr = points_arr.reshape(1, -1)
    if len(points_arr) < 4:
        return points_arr
    seg = np.linalg.norm(np.diff(points_arr, axis=0), axis=1)
    seg_valid = seg[np.isfinite(seg) & (seg > 1e-9)]
    if len(seg_valid) == 0:
        return points_arr
    median_len = float(np.median(seg_valid))
    threshold = max(float(min_jump), median_len * float(jump_factor))
    keep_mask = np.ones(len(points_arr), dtype=bool)
    bridge_limit = threshold * 1.6
    for idx in range(1, len(points_arr) - 1):
        prev_len = float(np.linalg.norm(points_arr[idx] - points_arr[idx - 1]))
        next_len = float(np.linalg.norm(points_arr[idx + 1] - points_arr[idx]))
        bridge_len = float(np.linalg.norm(points_arr[idx + 1] - points_arr[idx - 1]))
        if (
            np.isfinite(prev_len)
            and np.isfinite(next_len)
            and np.isfinite(bridge_len)
            and prev_len > threshold
            and next_len > threshold
            and bridge_len <= bridge_limit
        ):
            keep_mask[idx] = False
    cleaned = points_arr[keep_mask]
    if len(cleaned) < 2:
        return points_arr
    return np.asarray(cleaned, dtype=float)


PATH_MAX_TURN_DEG = 75.0
def _path_turn_angle_deg(a, b, c):
    v1 = b - a
    v2 = c - b
    l1 = float(np.linalg.norm(v1))
    l2 = float(np.linalg.norm(v2))
    if l1 < 1e-9 or l2 < 1e-9:
        return 0.0
    cos_ang = float(np.dot(v1, v2) / (l1 * l2))
    cos_ang = max(-1.0, min(1.0, cos_ang))
    return float(np.degrees(np.arccos(cos_ang)))


def sharp_turn_keep_mask(points, max_turn_deg=PATH_MAX_TURN_DEG):
    pts = np.asarray(points, dtype=float)
    if pts.ndim == 1:
        pts = pts.reshape(1, -1)
    n = len(pts)
    keep = np.ones(n, dtype=bool)
    if n < 3:
        return keep
    max_trim_each_side = max(1, min(8, int(n * 0.15)))
    start_idx = 0
    trimmed_start = 0
    while start_idx < n - 2 and trimmed_start < max_trim_each_side:
        if _path_turn_angle_deg(pts[start_idx], pts[start_idx + 1], pts[start_idx + 2]) > max_turn_deg:
            keep[start_idx] = False
            start_idx += 1
            trimmed_start += 1
        else:
            break
    end_idx = n - 1
    trimmed_end = 0
    while end_idx > start_idx + 2 and trimmed_end < max_trim_each_side:
        if _path_turn_angle_deg(pts[end_idx - 2], pts[end_idx - 1], pts[end_idx]) > max_turn_deg:
            keep[end_idx] = False
            end_idx -= 1
            trimmed_end += 1
        else:
            break
    return keep


def trim_path_row_sharp_turns(points, max_turn_deg=PATH_MAX_TURN_DEG):
    pts = np.asarray(points, dtype=float)
    if pts.ndim == 1:
        pts = pts.reshape(1, -1)
    keep = sharp_turn_keep_mask(pts, max_turn_deg=max_turn_deg)
    result = pts[keep]
    if len(result) < 2:
        return pts
    return result


def angle_spike_keep_mask(points, max_turn_deg=PATH_MAX_TURN_DEG):
    pts = np.asarray(points, dtype=float)
    if pts.ndim == 1:
        pts = pts.reshape(1, -1)
    n = len(pts)
    keep = np.ones(n, dtype=bool)
    if n < 3:
        return keep
    for idx in range(1, n - 1):
        if _path_turn_angle_deg(pts[idx - 1], pts[idx], pts[idx + 1]) > max_turn_deg:
            keep[idx] = False
    return keep


def remove_path_angle_spikes(points, max_turn_deg=PATH_MAX_TURN_DEG):
    pts = np.asarray(points, dtype=float)
    if pts.ndim == 1:
        pts = pts.reshape(1, -1)
    if len(pts) < 3:
        return pts
    keep = angle_spike_keep_mask(pts, max_turn_deg=max_turn_deg)
    cleaned = pts[keep]
    if len(cleaned) < 2:
        return pts
    return cleaned


def extract_external_surface_mesh(mesh, strict=True):
    if mesh is None:
        return None
    try:
        face_count = len(mesh.faces)
    except Exception:
        face_count = 0
    if face_count > 500000:
        return mesh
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
    if strict and total_area > 0.0 and outer_area / total_area < 0.95:
        return mesh
    if not outer_components:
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


def _safe_face_count(mesh):
    try:
        return int(len(mesh.faces))
    except Exception:
        return 0


def analyze_filtered_shell_quality(source_mesh, filtered_mesh):
    result = {
        "accept": True,
        "face_ratio": 1.0,
        "bbox_volume_ratio": 1.0,
        "extent_min_ratio": 1.0,
    }
    if source_mesh is None or filtered_mesh is None:
        result["accept"] = False
        return result
    source_faces = _safe_face_count(source_mesh)
    filtered_faces = _safe_face_count(filtered_mesh)
    if source_faces > 0:
        result["face_ratio"] = float(filtered_faces) / float(source_faces)
    elif filtered_faces <= 0:
        result["accept"] = False
        return result
    try:
        sb = np.asarray(source_mesh.bounds, dtype=float)
        fb = np.asarray(filtered_mesh.bounds, dtype=float)
        if sb.shape == (2, 3) and fb.shape == (2, 3):
            src_ext = np.maximum(sb[1] - sb[0], 1e-9)
            flt_ext = np.maximum(fb[1] - fb[0], 0.0)
            extent_ratio = flt_ext / src_ext
            result["extent_min_ratio"] = float(np.min(extent_ratio))
            src_vol = float(src_ext[0] * src_ext[1] * src_ext[2])
            flt_vol = float(flt_ext[0] * flt_ext[1] * flt_ext[2])
            if src_vol > 1e-12:
                result["bbox_volume_ratio"] = flt_vol / src_vol
    except Exception:
        pass
    if (
        result["face_ratio"] < 0.60
        or result["bbox_volume_ratio"] < 0.35
        or result["extent_min_ratio"] < 0.70
    ):
        result["accept"] = False
    return result


def estimate_local_surface_normals(mesh, points, neighborhood_radius):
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
    try:
        vertices = np.asarray(aligned.vertices, dtype=float)
        if vertices.ndim == 2 and vertices.shape[1] == 3 and len(vertices) >= 20:
            z_vals = vertices[:, 2]
            z_min = float(np.min(z_vals))
            z_max = float(np.max(z_vals))
            z_span = z_max - z_min
            if np.isfinite(z_span) and z_span > 1e-6:
                band = max(z_span * 0.2, 1e-6)
                bottom_mask = z_vals <= (z_min + band)
                top_mask = z_vals >= (z_max - band)
                if np.count_nonzero(bottom_mask) >= 8 and np.count_nonzero(top_mask) >= 8:
                    bottom_pts = vertices[bottom_mask][:, :2]
                    top_pts = vertices[top_mask][:, :2]
                    bottom_ctr = np.median(bottom_pts, axis=0)
                    top_ctr = np.median(top_pts, axis=0)
                    bottom_r = np.linalg.norm(bottom_pts - bottom_ctr, axis=1)
                    top_r = np.linalg.norm(top_pts - top_ctr, axis=1)
                    bottom_width = float(np.percentile(bottom_r, 70)) if len(bottom_r) else 0.0
                    top_width = float(np.percentile(top_r, 70)) if len(top_r) else 0.0
                    if np.isfinite(bottom_width) and np.isfinite(top_width) and bottom_width < top_width:
                        flip = np.eye(4)
                        flip[:3, :3] = np.array(
                            [
                                [1.0, 0.0, 0.0],
                                [0.0, -1.0, 0.0],
                                [0.0, 0.0, -1.0],
                            ],
                            dtype=float,
                        )
                        aligned.apply_transform(flip)
    except Exception:
        pass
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
        self._last_placement_meta = []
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
        self._boolean_mesh = None
        self._axis_actor_names = []
        self._active_worker = None
        self._pending_boolean_total = 0
        self._selected_placement_indices = []
        self._selected_placement_primary_index = None
        self._syncing_manual_selection = False
        self._selected_placement_marker_name = "surface_selected_placement_marker"
        self._pending_project_restore_data = None
        self._camera_home_overlay_button = None
        self._camera_home_overlay_parent = None
        self._recalculate_overlay_button = None
        self._preview_mesh_generation_id = 0
        self._preview_busy_count = 0
        self._preview_build_workers = []
        self._mesh_load_worker = None
        self._axis_align_worker = None
        self._path_preview_worker = None
        self._surface_preview_worker = None
        self._path_preview_request_id = 0
        self._axis_align_request_id = 0
        self.chk_union = None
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
        self.chk_center.stateChanged.connect(self._on_center_option_changed)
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
        mesh_action_buttons_row = QWidget()
        mesh_action_buttons_layout = QHBoxLayout(mesh_action_buttons_row)
        mesh_action_buttons_layout.setContentsMargins(0, 0, 0, 0)
        mesh_action_buttons_layout.setSpacing(6)
        mesh_action_buttons_layout.addWidget(self.btn_auto_align_axis)
        f_mesh.addRow(mesh_action_buttons_row)
        self._on_center_option_changed()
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
        self.chk_invert_normal = QCheckBox("Odwróć kierunek normalnej (jeśli stempel jest do góry nogami)")
        self.chk_invert_normal.setChecked(True)
        self.chk_invert_normal.setStyleSheet(f"color: {DARK_TEXT};")
        f_stamp.addRow(self.chk_invert_normal)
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
        self.btn_save_stamp_position = QPushButton("💾 Zapisz pozycję stempla")
        self.btn_save_stamp_position.setStyleSheet(self._button_style(DARK_ACCENT_BLUE))
        self.btn_save_stamp_position.clicked.connect(self.confirm_working_stamp_position)
        _stamp_btn_row = QWidget()
        _stamp_btn_layout = QHBoxLayout(_stamp_btn_row)
        _stamp_btn_layout.setContentsMargins(0, 0, 0, 0)
        _stamp_btn_layout.setSpacing(4)
        _stamp_btn_layout.addWidget(self.btn_activate_stamp_widget)
        _stamp_btn_layout.addWidget(self.btn_save_stamp_position)
        f_stamp.addRow(_stamp_btn_row)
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
        self.btn_place_stamp_middle = QPushButton("⏺ Środek")
        self.btn_place_stamp_middle.setStyleSheet(self._button_style(DARK_ACCENT_BLUE))
        self.btn_place_stamp_middle.clicked.connect(lambda: self.place_working_stamp("middle"))
        self.btn_reset_stamp_pose = QPushButton("↺ Reset")
        self.btn_reset_stamp_pose.setStyleSheet(self._button_style(DARK_ACCENT_RED))
        self.btn_reset_stamp_pose.clicked.connect(self.reset_working_stamp_pose)
        stamp_anchor_buttons_row = QWidget()
        stamp_anchor_buttons_layout = QHBoxLayout(stamp_anchor_buttons_row)
        stamp_anchor_buttons_layout.setContentsMargins(0, 0, 0, 0)
        stamp_anchor_buttons_layout.setSpacing(6)
        stamp_anchor_buttons_layout.addWidget(self.btn_place_stamp_top)
        stamp_anchor_buttons_layout.addWidget(self.btn_place_stamp_middle)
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
        self.chk_scale.setChecked(True)
        self.chk_scale.setStyleSheet(f"color: {DARK_TEXT};")
        f_stamp.addRow(self.chk_scale)
        self.spin_scale_min = CustomDoubleSpinBox()
        self.spin_scale_min.setRange(0.1, 5.0)
        self.spin_scale_min.setValue(0.4)
        f_stamp.addRow("Skala minimalna:", self.spin_scale_min)
        self.spin_scale_max = CustomDoubleSpinBox()
        self.spin_scale_max.setRange(0.1, 5.0)
        self.spin_scale_max.setValue(1.0)
        f_stamp.addRow("Skala maksymalna:", self.spin_scale_max)
        stamp_hint = QLabel(
            f"<span style='color:{DARK_TEXT_DIM};font-size:9px;'>"
            "Po wygenerowaniu ścieżki wybierz rząd, ustaw stempel na górze/środku/dole, popraw ręcznie i zapisz pozycję."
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
        self.chk_aggressive_neck_mode = QCheckBox("Tryb szyjki: agresywne cięcie skoków")
        self.chk_aggressive_neck_mode.setChecked(False)
        self.chk_aggressive_neck_mode.setStyleSheet(f"color: {DARK_TEXT};")
        f_pattern.addRow(self.chk_aggressive_neck_mode)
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
        self.spin_row_z_offset = CustomDoubleSpinBox()
        self.spin_row_z_offset.setRange(-1000.0, 1000.0)
        self.spin_row_z_offset.setValue(6.0)
        self.spin_row_z_offset.setSingleStep(1.0)
        f_pattern.addRow("Offset Z między rzędami (mm):", self.spin_row_z_offset)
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
        
        self.chk_union = QCheckBox("Tryb UNION (dodaj zamiast wycinać)")
        self.chk_union.setChecked(False)
        self.chk_union.setStyleSheet(f"font-size: 11px; color: {DARK_ACCENT_RED}; font-weight: bold;")
        f_actions.addRow(self.chk_union)

        self.sec_manual_placements = CollapsibleSection("Ręczna Korekta Stempli", color=DARK_ACCENT_ORANGE)
        manual_form = QFormLayout()
        manual_form.setSpacing(6)
        self.lst_manual_placements = QListWidget()
        self.lst_manual_placements.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.lst_manual_placements.itemSelectionChanged.connect(self._on_manual_placement_selection_changed)
        self.lst_manual_placements.setMinimumHeight(120)
        self.lst_manual_placements.installEventFilter(self)
        manual_form.addRow("Lista stempli:", self.lst_manual_placements)
        manual_row = QWidget()
        manual_layout = QHBoxLayout(manual_row)
        manual_layout.setContentsMargins(0, 0, 0, 0)
        manual_layout.setSpacing(6)
        self.btn_remove_selected_placements = QPushButton("🗑 Usuń zaznaczone")
        self.btn_remove_selected_placements.setStyleSheet(self._button_style(DARK_ACCENT_ORANGE))
        self.btn_remove_selected_placements.clicked.connect(self.remove_selected_placements)
        self.btn_clear_placement_selection = QPushButton("✖ Wyczyść zaznaczenie")
        self.btn_clear_placement_selection.setStyleSheet(self._button_style(DARK_ACCENT_BLUE))
        self.btn_clear_placement_selection.clicked.connect(self.clear_manual_placement_selection)
        manual_layout.addWidget(self.btn_remove_selected_placements)
        manual_layout.addWidget(self.btn_clear_placement_selection)
        manual_form.addRow(manual_row)
        manual_hint = QLabel(
            f"<span style='color:{DARK_TEXT_DIM};font-size:10px;'>"
            "Lista jest sortowana od góry do dołu (wg osi głównej). Widzisz też numer rzędu i numer stempla w rzędzie."
            "</span>"
        )
        manual_hint.setWordWrap(True)
        manual_form.addRow(manual_hint)
        self.sec_manual_placements.add_layout(manual_form)
        self.sec_manual_placements.set_collapsed(True)
        f_actions.addRow(self.sec_manual_placements)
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
        self._sync_manual_placement_list()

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

        self._setup_step_progress_bar(l_layout)

        scroll.setWidget(left_panel)
        layout.addWidget(scroll)
        self._init_camera_home_overlay_button()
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

    def _setup_step_progress_bar(self, parent_layout):
        self.step_progress_container = QFrame()
        self.step_progress_container.setObjectName("surface_step_progress_container")
        self.step_progress_container.setStyleSheet("""
            #surface_step_progress_container {
                background-color: #16202c;
                border: 1px solid #2b394a;
                border-radius: 6px;
                padding: 1px 4px;
            }
        """)
        h_layout = QHBoxLayout(self.step_progress_container)
        h_layout.setContentsMargins(2, 2, 2, 2)
        h_layout.setSpacing(2)

        self._step_labels = []
        self._step_connectors = []

        steps_info = [
            ("1. Bryła", self.sec_mesh),
            ("2. Szyk", self.sec_pattern),
            ("3. Stempel", self.sec_stamp),
            ("4. Boolean", self.sec_actions),
            ("5. Eksport", self.sec_manage),
        ]

        for idx, (title, section) in enumerate(steps_info):
            lbl = ClickableStepLabel(text=title, on_click=lambda s=section: self.open_section(s))
            lbl.setStyleSheet("font-size: 10px; padding: 1px 2px;")
            self._step_labels.append(lbl)
            h_layout.addWidget(lbl)

            if idx < len(steps_info) - 1:
                connector = QFrame()
                connector.setFrameShape(QFrame.HLine)
                connector.setFixedHeight(2)
                connector.setStyleSheet("background-color: #2b394a; border: none;")
                self._step_connectors.append(connector)
                h_layout.addWidget(connector, 1)

        # Umieść pasek postępu na górze lewego panelu (pod nagłówkiem intro)
        parent_layout.insertWidget(1, self.step_progress_container)

    def _update_step_progress(self):
        if not hasattr(self, '_step_labels') or not self._step_labels:
            return

        step_completed = [
            self.mesh is not None,
            len(self._last_path_rows) > 0 or len(self._last_placements) > 0,
            self.stamp_mesh is not None and self.stamp_position_confirmed,
            self.result_mesh is not None,
            self.result_mesh is not None and getattr(self, '_last_project_path', None) is not None,
        ]

        active_step_idx = 0
        if self.sec_mesh.header.isChecked():
            active_step_idx = 0
        elif self.sec_pattern.header.isChecked():
            active_step_idx = 1
        elif self.sec_stamp.header.isChecked():
            active_step_idx = 2
        elif self.sec_actions.header.isChecked():
            active_step_idx = 3
        elif self.sec_manage.header.isChecked():
            active_step_idx = 4
        else:
            for i, is_done in enumerate(step_completed):
                if not is_done:
                    active_step_idx = i
                    break
            else:
                active_step_idx = 4

        titles = ["1. Bryła", "2. Szyk", "3. Stempel", "4. Boolean", "5. Eksport"]

        for idx, lbl in enumerate(self._step_labels):
            is_done = step_completed[idx]
            is_active = (idx == active_step_idx)
            title = titles[idx]

            if is_done and is_active:
                html = f"<span style='color:#2ecc71; font-weight:bold;'>☑</span> <span style='color:#3498db; font-weight:bold; text-decoration:underline;'><u><b>{title}</b></u></span>"
            elif is_active:
                html = f"<span style='color:#3498db; font-weight:bold; text-decoration:underline;'><u><b>({idx+1}) {title}</b></u></span>"
            elif is_done:
                html = f"<span style='color:#2ecc71; font-weight:bold;'>☑</span> <span style='color:#d5dbdb;'>{title}</span>"
            else:
                html = f"<span style='color:#7f8c8d;'>({idx+1}) {title}</span>"

            lbl.setText(html)

        for idx, connector in enumerate(self._step_connectors):
            if step_completed[idx]:
                connector.setStyleSheet("background-color: #2ecc71; border: none;")
            else:
                connector.setStyleSheet("background-color: #2b394a; border: none;")

    def update_status(self):
        self._update_overlay_button_states()
        self._update_step_progress()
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
                body = "Wybierz rząd ścieżki, ustaw stempel na górze, środku lub dole, użyj 'Aktywuj ręcznie', a potem kliknij '💾 Zapisz pozycję stempla'."
                text = "Krok 3: Wybierz rząd ścieżki, ustaw stempel na górze/środku/dole, użyj 'Aktywuj ręcznie', a potem kliknij '💾 Zapisz pozycję stempla'."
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
                "invert_normal": self.chk_invert_normal.isChecked(),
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
        self.chk_invert_normal.setChecked(bool(stamp_data.get("invert_normal", True)))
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
            self._last_placement_meta = []
            self.log(f"[Tab 2] Wczytano ustawienie stempla z: {path}")
            self._refresh_mesh_preview()
            self.update_status()
        except Exception as exc:
            QMessageBox.critical(self, "Błąd wczytywania ustawienia stempla", str(exc))

    def _serialize_path_rows(self):
        out = []
        for row in self._last_path_rows or []:
            arr = np.asarray(row, dtype=float)
            if arr.ndim == 1:
                arr = arr.reshape(1, -1)
            out.append(arr.tolist())
        return out

    def _serialize_placements(self):
        out = []
        for idx, (anchor, normal, scale) in enumerate(self._last_placements or []):
            meta = {}
            if idx < len(self._last_placement_meta):
                meta = self._last_placement_meta[idx] or {}
            out.append({
                "anchor": np.asarray(anchor, dtype=float).tolist(),
                "normal": np.asarray(normal, dtype=float).tolist(),
                "scale": float(scale),
                "row_number": int(meta.get("row_number", 0)),
                "pattern_number": int(meta.get("pattern_number", 0)),
            })
        return out

    def _restore_project_session_state(self, data):
        rows_raw = data.get("path_rows", [])
        placements_raw = data.get("placements", [])

        restored_rows = []
        for row in rows_raw:
            arr = np.asarray(row, dtype=float)
            if arr.ndim == 1:
                arr = arr.reshape(1, -1)
            if len(arr) >= 2:
                restored_rows.append(arr)

        restored_placements = []
        restored_meta = []
        for item in placements_raw:
            try:
                anchor = np.asarray(item.get("anchor", [0.0, 0.0, 0.0]), dtype=float)
                normal = np.asarray(item.get("normal", [0.0, 0.0, 1.0]), dtype=float)
                scale = float(item.get("scale", 1.0))
                if anchor.shape == (3,) and normal.shape == (3,):
                    restored_placements.append((anchor, normal, scale))
                    restored_meta.append({
                        "row_number": int(item.get("row_number", 0) or 0),
                        "pattern_number": int(item.get("pattern_number", 0) or 0),
                    })
            except Exception:
                continue

        self._last_path_rows = restored_rows
        self._last_placements = restored_placements
        self._last_placement_meta = restored_meta
        self._selected_placement_indices = []
        self._selected_placement_primary_index = None
        self.stamp_position_confirmed = bool(data.get("stamp_position_confirmed", self.stamp_position_confirmed))
        self._working_stamp_anchor_place = data.get("stamp_anchor_place", self._working_stamp_anchor_place)

        if restored_placements:
            self.preview_points = np.array([item[0] for item in restored_placements], dtype=float)
            self.preview_normals = np.array([item[1] for item in restored_placements], dtype=float)
        else:
            self.preview_points = np.zeros((0, 3), dtype=float)
            self.preview_normals = np.zeros((0, 3), dtype=float)

        result_mesh_path = data.get("result_mesh_path")
        if result_mesh_path and os.path.exists(result_mesh_path):
            try:
                self.result_mesh = self._load_trimesh_geometry(result_mesh_path)
                self.log(f"[Tab 2] Przywrócono wynik Boolean z pliku sesji: {result_mesh_path}")
            except Exception as exc:
                self.result_mesh = None
                self.log(f"[Tab 2] Nie udało się przywrócić wyniku sesji: {exc}")

        self._refresh_mesh_preview(reset_camera=True)

    def _try_restore_pending_project_state(self):
        data = self._pending_project_restore_data
        if not isinstance(data, dict):
            return
        mesh_path = data.get("mesh_path")
        if mesh_path and self.mesh is None:
            return
        self._pending_project_restore_data = None
        self._restore_project_session_state(data)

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
            "aggressive_neck_mode": self.chk_aggressive_neck_mode.isChecked(),
            "pattern_bottom": self.spin_pattern_bottom.value(),
            "pattern_top": self.spin_pattern_top.value(),
            "pattern_height": self.spin_pattern_height.value(),
            "pitch": self.spin_pitch.value(),
            "rows": self.spin_rows.value(),
            "count": self.spin_count.value(),
            "row_angle_offset": self.spin_row_angle_offset.value(),
            "row_z_offset": self.spin_row_z_offset.value(),
            "align_normal": self.chk_align_normal.isChecked(),
            "invert_normal": self.chk_invert_normal.isChecked(),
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
            "path_rows": self._serialize_path_rows(),
            "placements": self._serialize_placements(),
            "result_mesh_path": None,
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
        self.chk_aggressive_neck_mode.setChecked(bool(data.get("aggressive_neck_mode", False)))
        self.spin_pattern_bottom.setValue(float(data.get("pattern_bottom", 0.0)))
        self.spin_pattern_top.setValue(float(data.get("pattern_top", 0.0)))
        self.spin_pattern_height.setValue(float(data.get("pattern_height", 100.0)))
        self.spin_pitch.setValue(float(data.get("pitch", 800.0)))
        self.spin_rows.setValue(int(data.get("rows", 3)))
        self.spin_count.setValue(int(data.get("count", 45)))
        self.spin_row_angle_offset.setValue(float(data.get("row_angle_offset", 45.0)))
        self.spin_row_z_offset.setValue(float(data.get("row_z_offset", 6.0)))
        self.chk_align_normal.setChecked(bool(data.get("align_normal", True)))
        self.chk_invert_normal.setChecked(bool(data.get("invert_normal", True)))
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
        self._last_placement_meta = []
        self._selected_placement_indices = []
        self._selected_placement_primary_index = None
        self._pending_project_restore_data = dict(data)

        mesh_path = data.get("mesh_path")
        if mesh_path and os.path.exists(mesh_path):
            self.load_mesh_from_path(mesh_path)
        elif mesh_path:
            self.mesh_path = mesh_path
            self.lbl_mesh_path.setText(f"{mesh_path} (plik nie istnieje)")
        else:
            self._try_restore_pending_project_state()

        stamp_path = data.get("stamp_path")
        if stamp_path and os.path.exists(stamp_path):
            self.load_stamp_from_path(stamp_path)
        elif stamp_path:
            self.stamp_path = stamp_path
            self.lbl_stamp_path.setText(f"{stamp_path} (plik nie istnieje)")
        else:
            self._try_restore_pending_project_state()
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
        self._last_placement_meta = []
        self.project_path = None
        self.mesh_path = None
        self.stamp_path = None
        self._source_mesh = None
        self._boolean_mesh = None
        self._last_project_path = None
        self._pending_project_restore_data = None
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
        self.chk_aggressive_neck_mode.setChecked(False)
        self.spin_pattern_bottom.setValue(0.0)
        self.spin_pattern_top.setValue(0.0)
        self.spin_pattern_height.setValue(100.0)
        self.spin_pitch.setValue(800.0)
        self.spin_rows.setValue(3)
        self.spin_count.setValue(45)
        self.spin_row_angle_offset.setValue(45.0)
        self.chk_min_spacing.setChecked(True)
        self.spin_min_spacing.setValue(5.0)
        self.chk_scale.setChecked(True)
        self.spin_scale_min.setValue(0.4)
        self.spin_scale_max.setValue(1.0)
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
        self.spin_row_z_offset.setValue(6.0)
        self.chk_invert_normal.setChecked(True)
        self._is_busy = False
        self._hide_busy_preview_indicator()
        self.notification_banner.setVisible(False)
        self._cancel_working_stamp_widget()
        self._refresh_mesh_preview()
        self.open_section(self.sec_mesh)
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
            self._position_camera_home_overlay_button()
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
            self._last_placement_meta = []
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

    def _on_center_option_changed(self, _state=None):
        auto_center_enabled = bool(self.chk_center.isChecked())
        if hasattr(self, "btn_auto_align_axis") and self.btn_auto_align_axis is not None:
            self.btn_auto_align_axis.setVisible(not auto_center_enabled)

    def _get_requested_axis_vector(self):
        axis_text = "Z"
        try:
            axis_text = self.combo_axis.currentText()
        except Exception:
            axis_text = "Z"
        if axis_text == "X":
            return np.array([1.0, 0.0, 0.0], dtype=float)
        if axis_text == "Y":
            return np.array([0.0, 1.0, 0.0], dtype=float)
        return np.array([0.0, 0.0, 1.0], dtype=float)

    def _estimate_longest_axis_vector(self, mesh_ref):
        if mesh_ref is None:
            return None
        try:
            vertices = np.asarray(mesh_ref.vertices, dtype=float)
        except Exception:
            return None
        if vertices.ndim != 2 or vertices.shape[0] < 8 or vertices.shape[1] != 3:
            return None
        finite_mask = np.isfinite(vertices).all(axis=1)
        vertices = vertices[finite_mask]
        if len(vertices) < 8:
            return None
        centered = vertices - np.mean(vertices, axis=0, keepdims=True)
        try:
            cov = np.cov(centered, rowvar=False)
            eigvals, eigvecs = np.linalg.eigh(cov)
        except Exception:
            return None
        if eigvecs.ndim != 2 or eigvecs.shape != (3, 3):
            return None
        longest_idx = int(np.argmax(np.asarray(eigvals, dtype=float)))
        vec = np.asarray(eigvecs[:, longest_idx], dtype=float)
        norm = float(np.linalg.norm(vec))
        if not np.isfinite(norm) or norm <= 1e-9:
            return None
        return vec / norm

    def _get_effective_pattern_axis_vector(self, mesh_ref=None):
        requested = self._get_requested_axis_vector()
        requested = requested / max(np.linalg.norm(requested), 1e-9)
        if mesh_ref is None:
            mesh_ref = self.mesh
        longest = self._estimate_longest_axis_vector(mesh_ref)
        if longest is None:
            return requested
        alignment = abs(float(np.dot(requested, longest)))
        if alignment < 0.72:
            return longest
        return requested

    def _init_camera_home_overlay_button(self):
        if self.plotter is None:
            return
        interactor = getattr(self.plotter, "interactor", None)
        if interactor is None:
            return
        if self._recalculate_overlay_button is None:
            recalc_btn = QToolButton(interactor)
            recalc_btn.setText("⟳")
            recalc_btn.setToolTip("Przelicz finalny podgląd stempli")
            recalc_btn.setCursor(Qt.PointingHandCursor)
            recalc_btn.setStyleSheet(
                f"""
                QToolButton {{
                    background-color: rgba(36, 52, 71, 200);
                    color: {DARK_ACCENT_CYAN};
                    border: 2px solid {DARK_ACCENT_CYAN};
                    border-radius: 28px;
                    font-weight: bold;
                    font-size: 26px;
                    min-width: 56px;
                    min-height: 56px;
                    max-width: 56px;
                    max-height: 56px;
                    padding-bottom: 2px;
                }}
                QToolButton:hover {{
                    background-color: rgba(36, 52, 71, 230);
                    border: 2px solid {self._lighter_color(DARK_ACCENT_CYAN)};
                    color: {self._lighter_color(DARK_ACCENT_CYAN)};
                }}
                QToolButton:pressed {{
                    background-color: rgba(20, 35, 50, 240);
                    border: 2px solid {self._darker_color(DARK_ACCENT_CYAN)};
                }}
                QToolButton:disabled {{
                    background-color: rgba(20, 30, 42, 140);
                    color: {DARK_TEXT_DIM};
                    border: 2px solid rgba(60, 80, 100, 120);
                }}
                """
            )
            recalc_btn.clicked.connect(self.recalculate_final_preview)
            recalc_btn.raise_()
            recalc_btn.show()
            self._recalculate_overlay_button = recalc_btn
        if self._camera_home_overlay_button is None:
            btn = QToolButton(interactor)
            btn.setText("⌂")
            btn.setToolTip("Wyśrodkuj kamerę")
            btn.setCursor(Qt.PointingHandCursor)
            btn.setStyleSheet(
                f"""
                QToolButton {{
                    background-color: rgba(36, 52, 71, 200);
                    color: {DARK_ACCENT_PURPLE};
                    border: 2px solid {DARK_ACCENT_PURPLE};
                    border-radius: 28px;
                    font-weight: bold;
                    font-size: 26px;
                    min-width: 56px;
                    min-height: 56px;
                    max-width: 56px;
                    max-height: 56px;
                    padding-bottom: 2px;
                }}
                QToolButton:hover {{
                    background-color: rgba(36, 52, 71, 230);
                    border: 2px solid {self._lighter_color(DARK_ACCENT_PURPLE)};
                    color: {self._lighter_color(DARK_ACCENT_PURPLE)};
                }}
                QToolButton:pressed {{
                    background-color: rgba(20, 35, 50, 240);
                    border: 2px solid {self._darker_color(DARK_ACCENT_PURPLE)};
                }}
                QToolButton:disabled {{
                    background-color: rgba(20, 30, 42, 140);
                    color: {DARK_TEXT_DIM};
                    border: 2px solid rgba(60, 80, 100, 120);
                }}
                """
            )
            btn.clicked.connect(self.center_camera_button)
            btn.raise_()
            btn.show()
            self._camera_home_overlay_button = btn
            self._camera_home_overlay_parent = interactor
            interactor.installEventFilter(self)
        self._update_overlay_button_states()
        self._position_camera_home_overlay_button()

    def _position_camera_home_overlay_button(self):
        btn = self._camera_home_overlay_button
        recalc_btn = self._recalculate_overlay_button
        parent = self._camera_home_overlay_parent
        if parent is None:
            return
        margin = 14
        gap = 10
        if btn is not None:
            x = max(0, parent.width() - btn.width() - margin)
            y = max(0, parent.height() - btn.height() - margin)
            btn.move(x, y)
            btn.raise_()
        if recalc_btn is not None:
            home_w = btn.width() if btn is not None else 0
            recalc_x = max(0, parent.width() - home_w - recalc_btn.width() - margin - gap)
            recalc_y = max(0, parent.height() - recalc_btn.height() - margin)
            recalc_btn.move(recalc_x, recalc_y)
            recalc_btn.raise_()

    def _update_overlay_button_states(self):
        if self._recalculate_overlay_button is None:
            return
        has_minimum_data = self.mesh is not None and self.stamp_mesh is not None and (self._last_path_rows or self._last_placements)
        self._recalculate_overlay_button.setEnabled(bool(has_minimum_data and not self._is_busy))

    def eventFilter(self, obj, event):
        if obj is self._camera_home_overlay_parent and event is not None:
            if event.type() in (QEvent.Resize, QEvent.Show):
                self._position_camera_home_overlay_button()
        if obj is getattr(self, "lst_manual_placements", None) and event is not None:
            if event.type() == QEvent.KeyPress and self.lst_manual_placements.count() > 0:
                if event.key() == Qt.Key_Up:
                    self._navigate_manual_placement_list(-1)
                    return True
                if event.key() == Qt.Key_Down:
                    self._navigate_manual_placement_list(1)
                    return True
        return super().eventFilter(obj, event)

    def _update_pattern_height_default(self):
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
        if self.plotter is None:
            return
        self._init_camera_home_overlay_button()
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
            self._add_selected_placement_marker()
        elif self.stamp_mesh is not None:
            self._add_working_stamp_preview()

        if reset_camera:
            self.plotter.reset_camera()
        self.plotter.render()
        self._position_camera_home_overlay_button()
        self._sync_manual_placement_list()
        self.update_status()

    def _sync_manual_placement_list(self):
        if not hasattr(self, "lst_manual_placements") or self.lst_manual_placements is None:
            return
        if self._syncing_manual_selection:
            return
        placements = self._last_placements if self._last_placements else []
        previous_selected = [idx for idx in self._selected_placement_indices if 0 <= idx < len(placements)]
        previous_primary = None
        if self._selected_placement_primary_index in previous_selected:
            previous_primary = self._selected_placement_primary_index

        axis_idx = 2
        try:
            axis_idx = ["X", "Y", "Z"].index(self.combo_axis.currentText())
        except Exception:
            axis_idx = 2

        sorted_indices = list(range(len(placements)))
        sorted_indices.sort(
            key=lambda i: (
                -float(np.asarray(placements[i][0], dtype=float)[axis_idx]),
                i,
            )
        )

        self._syncing_manual_selection = True
        try:
            self.lst_manual_placements.blockSignals(True)
            self.lst_manual_placements.clear()
            for idx in sorted_indices:
                anchor, _normal, scale = placements[idx]
                row_no = 0
                pattern_no = 0
                if idx < len(self._last_placement_meta):
                    meta = self._last_placement_meta[idx] or {}
                    row_no = int(meta.get("row_number", 0) or 0)
                    pattern_no = int(meta.get("pattern_number", 0) or 0)
                text = (
                    f"Rząd {row_no if row_no > 0 else '?'} / Szyk {pattern_no if pattern_no > 0 else '?'}"
                    f"  |  X={anchor[0]:.1f}  Y={anchor[1]:.1f}  Z={anchor[2]:.1f}"
                    f"  skala={float(scale):.2f}"
                )
                item = QListWidgetItem(text)
                item.setData(Qt.UserRole, idx)
                self.lst_manual_placements.addItem(item)
            for row in range(self.lst_manual_placements.count()):
                item = self.lst_manual_placements.item(row)
                if item is None:
                    continue
                idx = item.data(Qt.UserRole)
                if isinstance(idx, int) and idx in previous_selected:
                    item.setSelected(True)
            self._selected_placement_indices = previous_selected
            self._selected_placement_primary_index = previous_primary

            has_items = len(placements) > 0
            has_selection = len(self._selected_placement_indices) > 0
            self.lst_manual_placements.setEnabled(has_items)
            if has_selection:
                target_row = -1
                for row in range(self.lst_manual_placements.count()):
                    item = self.lst_manual_placements.item(row)
                    if item is None:
                        continue
                    idx = item.data(Qt.UserRole)
                    if idx == self._selected_placement_primary_index:
                        target_row = row
                        break
                if target_row < 0:
                    for row in range(self.lst_manual_placements.count()):
                        item = self.lst_manual_placements.item(row)
                        if item is not None and item.isSelected():
                            target_row = row
                            break
                if target_row >= 0:
                    self.lst_manual_placements.setCurrentRow(target_row)
            self.btn_remove_selected_placements.setEnabled(has_selection)
            self.btn_clear_placement_selection.setEnabled(has_selection)
        finally:
            self.lst_manual_placements.blockSignals(False)
            self._syncing_manual_selection = False

    def _navigate_manual_placement_list(self, delta):
        if not hasattr(self, "lst_manual_placements") or self.lst_manual_placements is None:
            return
        total = self.lst_manual_placements.count()
        if total <= 0:
            return
        current_row = self.lst_manual_placements.currentRow()
        if current_row < 0:
            target_row = 0 if delta >= 0 else total - 1
        else:
            target_row = max(0, min(total - 1, current_row + int(delta)))

        self.lst_manual_placements.blockSignals(True)
        self.lst_manual_placements.clearSelection()
        item = self.lst_manual_placements.item(target_row)
        if item is not None:
            item.setSelected(True)
            self.lst_manual_placements.setCurrentRow(target_row)
            self.lst_manual_placements.scrollToItem(item, QAbstractItemView.PositionAtCenter)
        self.lst_manual_placements.blockSignals(False)
        self._on_manual_placement_selection_changed()

    def _on_manual_placement_selection_changed(self):
        if self._syncing_manual_selection:
            return
        selected = []
        primary = None
        if hasattr(self, "lst_manual_placements") and self.lst_manual_placements is not None:
            for item in self.lst_manual_placements.selectedItems():
                idx = item.data(Qt.UserRole)
                if isinstance(idx, int):
                    selected.append(idx)
            current_item = self.lst_manual_placements.currentItem()
            if current_item is not None:
                current_idx = current_item.data(Qt.UserRole)
                if isinstance(current_idx, int) and current_idx in selected:
                    primary = current_idx
        selected = sorted(set(i for i in selected if 0 <= i < len(self._last_placements)))
        if primary is None:
            if self._selected_placement_primary_index in selected:
                primary = self._selected_placement_primary_index
            elif selected:
                primary = selected[0]

        if selected == self._selected_placement_indices and primary == self._selected_placement_primary_index:
            return
        self._selected_placement_indices = selected
        self._selected_placement_primary_index = primary
        has_selection = len(selected) > 0
        self.btn_remove_selected_placements.setEnabled(has_selection)
        self.btn_clear_placement_selection.setEnabled(has_selection)
        self._refresh_mesh_preview()

    def _add_selected_placement_marker(self):
        if self.plotter is None or not self._last_placements or not self._selected_placement_indices:
            return
        selected_idx = self._selected_placement_primary_index
        if selected_idx not in self._selected_placement_indices:
            selected_idx = int(self._selected_placement_indices[0])
        selected_idx = int(selected_idx)
        if selected_idx < 0 or selected_idx >= len(self._last_placements):
            return
        anchor = np.asarray(self._last_placements[selected_idx][0], dtype=float)
        if not np.isfinite(anchor).all():
            return
        try:
            mesh_ref = self._display_mesh if self._display_mesh is not None else self.mesh
            bounds = np.asarray(mesh_ref.bounds, dtype=float) if mesh_ref is not None else None
            diag = float(np.linalg.norm(bounds[1] - bounds[0])) if bounds is not None and bounds.shape == (2, 3) else 100.0
        except Exception:
            diag = 100.0
        radius = max(1.0, min(8.0, diag * 0.012))
        marker = pv.Sphere(radius=radius, center=anchor)
        self.plotter.add_mesh(marker, color=(1.0, 0.2, 0.1), opacity=0.95, show_edges=False, name=self._selected_placement_marker_name)
        self._preview_actor_names.append(self._selected_placement_marker_name)

    def clear_manual_placement_selection(self):
        self._selected_placement_indices = []
        self._selected_placement_primary_index = None
        if hasattr(self, "lst_manual_placements") and self.lst_manual_placements is not None:
            self.lst_manual_placements.blockSignals(True)
            self.lst_manual_placements.clearSelection()
            self.lst_manual_placements.blockSignals(False)
        self.btn_remove_selected_placements.setEnabled(False)
        self.btn_clear_placement_selection.setEnabled(False)
        self._refresh_mesh_preview()

    def remove_selected_placements(self):
        if not self._last_placements or not self._selected_placement_indices:
            return
        remove_idx = sorted(set(int(i) for i in self._selected_placement_indices if 0 <= int(i) < len(self._last_placements)), reverse=True)
        if not remove_idx:
            return
        for idx in remove_idx:
            self._last_placements.pop(idx)
            if idx < len(self._last_placement_meta):
                self._last_placement_meta.pop(idx)

        self._selected_placement_indices = []
        self._selected_placement_primary_index = None
        if self._last_placements:
            self.preview_points = np.array([item[0] for item in self._last_placements], dtype=float)
            self.preview_normals = np.array([item[1] for item in self._last_placements], dtype=float)
        else:
            self.preview_points = np.zeros((0, 3), dtype=float)
            self.preview_normals = np.zeros((0, 3), dtype=float)

        self.log(f"[Tab 2] Usunięto ręcznie {len(remove_idx)} stempli z podglądu. Pozostało: {len(self._last_placements)}.")
        self._refresh_mesh_preview()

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
        self.log(f"[Tab 2] Generuję podgląd ścieżki: gęstość {density_percent:.0f}%.")

        def _compute():
            self.log("[Tab 2] Projekcja punktów na skorupę roboczą...")
            projected_points, _normals, row_ids, _raw_points = self._generate_surface_projection_data(for_preview=True)
            self.log(f"[Tab 2] Buduję rzędy ścieżki ({len(projected_points)} punktów).")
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
            self._last_placement_meta = []
            self._selected_placement_indices = []
            self._last_path_rows = rows
            self._selected_path_row_ids = [int(row_id) for row_id in sorted(set(np.asarray(row_ids, dtype=int).tolist()))]
            self._populate_path_row_selector(self._selected_path_row_ids)
            self.stamp_position_confirmed = False
            self._cancel_working_stamp_widget()
            self.preview_points = np.array(projected_points, dtype=float)
            self.preview_normals = np.zeros((0, 3), dtype=float)
            self._selected_placement_primary_index = None
            self._refresh_mesh_preview()
            self.log(
                f"[Tab 2] Wygenerowano podgląd ścieżki dla {len(projected_points)} punktów "
                f"w {len(self._last_path_rows)} rzędach."
            )
            self._path_preview_worker = None
            self._is_busy = False
            self._hide_busy_preview_indicator()
            self.open_section(self.sec_stamp)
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
        self.preview_surface_with_mode(force_recalculate=False)

    def recalculate_final_preview(self):
        self.preview_surface_with_mode(force_recalculate=True)

    def preview_surface_with_mode(self, force_recalculate=False):
        if self.mesh is None:
            QMessageBox.warning(self, "Brak bryły", "Najpierw wczytaj bryłę.")
            return
        if self.stamp_mesh is None:
            QMessageBox.warning(self, "Brak stempla", "Najpierw wczytaj plik ze stemplem.")
            return
        if not self._last_path_rows and not force_recalculate:
            QMessageBox.warning(self, "Brak ścieżki szyku", "Najpierw wygeneruj podgląd ścieżki szyku w sekcji '2. Szyk i Ścieżka na Powierzchni'.")
            return
        if not self.stamp_position_confirmed and not force_recalculate:
            QMessageBox.warning(self, "Brak zapisanej pozycji stempla", "Najpierw ustaw stempel ręcznie i kliknij '💾 Zapisz pozycję stempla'.")
            return

        if self._surface_preview_worker is not None or self._is_busy:
            return

        self._is_busy = True
        self._show_busy_preview_indicator("Generuję finalny podgląd stempli...")
        self.update_status()
        if force_recalculate:
            self.log("[Tab 2] Przeliczam finalny podgląd stempli (bez wymuszania ponownego zapisu pozycji bazowej).")
        else:
            self.log("[Tab 2] Generuję finalny podgląd stempli na podstawie ścieżki.")

        def _compute():
            self.log("[Tab 2] Liczę pozycje, normalne i skale stempli.")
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
            self._selected_placement_indices = []
            self._selected_placement_primary_index = None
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
        if not self._last_path_rows and not self._last_placements:
            QMessageBox.warning(self, "Brak ścieżki szyku", "Najpierw wygeneruj podgląd ścieżki szyku lub finalny podgląd stempli.")
            return
        if not self.stamp_position_confirmed:
            QMessageBox.warning(self, "Brak zapisanej pozycji stempla", "Najpierw ustaw i zapisz pozycję bazową stempla.")
            return

        self._is_busy = True
        self.btn_boolean.setEnabled(False)
        self._show_busy_preview_indicator("Obliczam rozmieszczenie stempli do Boolean...")
        self.update_status()
        self.log("[Tab 2] Przygotowuję rozmieszczenie do operacji Boolean.")
        union_mode = self.chk_union.isChecked()

        def _compute():
            placements = list(self._last_placements) if self._last_placements else self._generate_surface_layout()
            if not placements:
                return {"placements": [], "stamp_copies": []}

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

            # Dodatkowa naprawa: upewnij się, że siatka jest szczelna przed Boolean
            if not mesh_snapshot.is_watertight:
                mesh_snapshot = repair_mesh_for_boolean(mesh_snapshot)
                self.log("[Tab 2] Siatka nie była szczelna (watertight) — zastosowano naprawę przed Boolean.")
                # Jeśli nadal nie szczelna, spróbuj wyciągnąć największy szczelny komponent
                if not mesh_snapshot.is_watertight:
                    try:
                        components = mesh_snapshot.split(only_watertight=True)
                        if components:
                            best = max(components, key=lambda c: len(c.faces))
                            if len(best.faces) > 0:
                                mesh_snapshot = best
                                self.log(f"[Tab 2] Wyodrębniono największy szczelny komponent ({len(best.faces)} trójkątów) do operacji Boolean.")
                    except Exception:
                        pass

            def _compute(progress_callback=None):
                return apply_stamps_batched(mesh_snapshot, stamp_copies, union_mode=union_mode, progress_callback=progress_callback)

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
        self._hide_busy_preview_indicator()
        result, applied, errors = result_data
        total = getattr(self, "_pending_boolean_total", applied)
        if result is None or len(result.vertices) == 0:
            self.update_status()
            QMessageBox.critical(self, "Błąd Boolean", "Operacja Boolean nie wygenerowała poprawnej bryły.")
            return

        self.result_mesh = result
        self._last_placements = []
        self._last_placement_meta = []
        self._refresh_mesh_preview()
        self.log(f"[Tab 2] Przygotowano {total} miejsc, zastosowano {applied} stempli.")
        for err in errors[:20]:
            self.log(f"[Tab 2] {err}")
        if len(errors) > 20:
            self.log(f"[Tab 2] ... oraz {len(errors) - 20} kolejnych błędów (pominięto w logu).")
        self.update_status()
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
            if self.result_mesh is not None:
                result_name = f"{os.path.splitext(os.path.basename(path))[0]}__result.stl"
                result_path = os.path.join(os.path.dirname(path), result_name)
                try:
                    self.result_mesh.export(result_path)
                    data["result_mesh_path"] = result_path
                    self.log(f"[Tab 2] Zapisano plik wyniku sesji: {result_path}")
                except Exception as exc:
                    data["result_mesh_path"] = None
                    self.log(f"[Tab 2] Nie udało się zapisać pliku wyniku sesji: {exc}")
            else:
                data["result_mesh_path"] = None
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
        projected_points, normals, row_ids, _raw_points = self._generate_surface_projection_data(for_preview=True)
        if len(projected_points) == 0:
            self._last_placement_meta = []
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
        placement_meta = []
        row_counter = {}
        for point, normal, row_id in zip(projected_points, normals, row_ids):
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
            row_no = int(row_id) + 1
            row_counter[row_no] = row_counter.get(row_no, 0) + 1
            placement_meta.append({
                "row_number": row_no,
                "pattern_number": int(row_counter[row_no]),
            })
        self._last_placement_meta = placement_meta
        return placements

    def _generate_surface_projection_data(self, for_preview=False):
        source_mesh = self._get_projection_mesh(for_preview=for_preview)
        if source_mesh is None:
            return np.zeros((0, 3)), np.zeros((0, 3)), np.zeros(0, dtype=int), np.zeros((0, 3), dtype=float)
        axis_vec = self._get_effective_pattern_axis_vector(source_mesh)
        axis_vec = np.asarray(axis_vec, dtype=float)
        axis_norm = float(np.linalg.norm(axis_vec))
        if not np.isfinite(axis_norm) or axis_norm <= 1e-9:
            axis_vec = np.array([0.0, 0.0, 1.0], dtype=float)
        else:
            axis_vec = axis_vec / axis_norm
        axis_idx = int(np.argmax(np.abs(axis_vec)))

        extents = source_mesh.bounding_box.extents
        max_extent = max(extents[0], extents[1], extents[2])
        if axis_idx == 0:
            radial_extent = max(extents[1], extents[2])
        elif axis_idx == 1:
            radial_extent = max(extents[0], extents[2])
        else:
            radial_extent = max(extents[0], extents[1])
        radius = max(1.0, min(self.spin_work_radius.value(), radial_extent * 0.5))
        try:
            mesh_vertices = np.asarray(source_mesh.vertices, dtype=float)
            mesh_axis_vals = mesh_vertices @ axis_vec
            axis_min = float(np.min(mesh_axis_vals))
        except Exception:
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
            row_z_offset=self.spin_row_z_offset.value(),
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
        if projected_points is None or len(projected_points) == 0:
            return np.zeros((0, 3)), np.zeros((0, 3)), np.zeros(0, dtype=int), np.zeros((0, 3), dtype=float)
        valid_mask = np.isfinite(projected_points).all(axis=1)
        if not np.all(valid_mask):
            dropped = int(np.count_nonzero(~valid_mask))
            self.log(f"[Tab 2] Odrzucam {dropped} punktów szyku bez stabilnej projekcji na powierzchnię.")
            projected_points = projected_points[valid_mask]
            if normals is not None and len(normals) == len(valid_mask):
                normals = np.asarray(normals, dtype=float)[valid_mask]
            else:
                normals = np.zeros((len(projected_points), 3), dtype=float)
            row_ids = row_ids[valid_mask]
            raw_points = raw_points[valid_mask]
        if self.spin_normal_smoothing.value() > 0.0:
            normals = estimate_local_surface_normals(source_mesh, projected_points, self.spin_normal_smoothing.value())

        if len(projected_points) > 0 and len(normals) == len(projected_points):
            axis_unit = np.asarray(axis_vec, dtype=float)
            axis_norm = np.linalg.norm(axis_unit)
            if axis_norm > 1e-9:
                axis_unit = axis_unit / axis_norm
                axis_component = projected_points @ axis_unit
                axis_points = np.outer(axis_component, axis_unit)
                radial = np.linalg.norm(projected_points - axis_points, axis=1)
                radial_valid = radial[np.isfinite(radial) & (radial > 1e-9)]
                median_radial = float(np.median(radial_valid)) if len(radial_valid) > 0 else 0.0

                normal_arr = np.asarray(normals, dtype=float)
                normal_norm = np.linalg.norm(normal_arr, axis=1, keepdims=True)
                normal_arr = normal_arr / np.where(normal_norm > 1e-9, normal_norm, 1.0)
                axis_alignment = np.abs(normal_arr @ axis_unit)

                axis_min_val = float(np.min(axis_component))
                axis_max_val = float(np.max(axis_component))
                axis_span = max(1e-9, axis_max_val - axis_min_val)
                edge_band = max(axis_span * 0.05, 8.0)
                near_axis_ends = (
                    (axis_component <= (axis_min_val + edge_band))
                    | (axis_component >= (axis_max_val - edge_band))
                )

                cap_like_mask = (
                    np.isfinite(axis_alignment)
                    & np.isfinite(radial)
                    & (axis_alignment > 0.85)
                    & (radial < max(1.5, median_radial * 0.25))
                    & near_axis_ends
                )
                if np.any(cap_like_mask):
                    dropped_cap = int(np.count_nonzero(cap_like_mask))
                    self.log(
                        f"[Tab 2] Odrzucam {dropped_cap} punktów cap-like przy końcach modelu "
                        "(denko/czubek), aby uniknąć dodatkowych stempli poza szykiem bocznym."
                    )
                    keep_mask = ~cap_like_mask
                    projected_points = projected_points[keep_mask]
                    normals = normal_arr[keep_mask]
                    row_ids = row_ids[keep_mask]
                    raw_points = raw_points[keep_mask]

        if len(projected_points) >= 4:
            pts = np.asarray(projected_points, dtype=float)
            row_ids_arr = np.asarray(row_ids, dtype=int)
            nearest_dist = None
            try:
                from scipy.spatial import cKDTree
                tree = cKDTree(pts)
                query_k = min(2, len(pts))
                dists, _ = tree.query(pts, k=query_k)
                nearest_dist = dists[:, 1] if dists.ndim == 2 and dists.shape[1] >= 2 else np.full(len(pts), np.inf)
            except Exception:
                if len(pts) <= 4000:
                    diff = pts[:, None, :] - pts[None, :, :]
                    dist = np.linalg.norm(diff, axis=2)
                    np.fill_diagonal(dist, np.inf)
                    nearest_dist = np.min(dist, axis=1)
                else:
                    nearest_dist = np.full(len(pts), np.inf)
            valid_nearest = nearest_dist[np.isfinite(nearest_dist)]
            if len(valid_nearest) > 0:
                nearest_median = float(np.median(valid_nearest))
                isolate_threshold = max(15.0, nearest_median * 2.0)
                isolated_mask = np.isfinite(nearest_dist) & (nearest_dist > isolate_threshold)
                if np.any(isolated_mask):
                    isolated_indices = np.where(isolated_mask)[0]
                    for idx in isolated_indices:
                        row_sel = np.where(row_ids_arr == row_ids_arr[idx])[0]
                        pos_in_row = int(np.searchsorted(row_sel, idx))
                        neighbor_dists = []
                        if pos_in_row > 0:
                            prev_idx = row_sel[pos_in_row - 1]
                            neighbor_dists.append(float(np.linalg.norm(pts[idx] - pts[prev_idx])))
                        if pos_in_row < len(row_sel) - 1:
                            next_idx = row_sel[pos_in_row + 1]
                            neighbor_dists.append(float(np.linalg.norm(pts[idx] - pts[next_idx])))
                        if neighbor_dists and min(neighbor_dists) <= isolate_threshold * 2.5:
                            isolated_mask[idx] = False
                if np.any(isolated_mask):
                    dropped_iso = int(np.count_nonzero(isolated_mask))
                    self.log(
                        f"[Tab 2] Odrzucam {dropped_iso} odizolowanych punktów szyku (outliers), "
                        "aby usunąć pojedyncze stemple poza główną ścieżką."
                    )
                    keep_mask = ~isolated_mask
                    projected_points = projected_points[keep_mask]
                    normals = normals[keep_mask]
                    row_ids = row_ids[keep_mask]
                    raw_points = raw_points[keep_mask]

        if len(projected_points) >= 3:
            row_ids_arr = np.asarray(row_ids, dtype=int)
            turn_keep_mask = np.ones(len(projected_points), dtype=bool)
            for rid in np.unique(row_ids_arr):
                row_sel = np.where(row_ids_arr == rid)[0]
                if len(row_sel) < 3:
                    continue
                row_pts = projected_points[row_sel]
                row_keep = sharp_turn_keep_mask(row_pts) & angle_spike_keep_mask(row_pts)
                if not np.all(row_keep):
                    turn_keep_mask[row_sel[~row_keep]] = False
            if not np.all(turn_keep_mask):
                dropped_turn = int(np.count_nonzero(~turn_keep_mask))
                self.log(
                    f"[Tab 2] Odrzucam {dropped_turn} punktów z ostrym zawrotem ścieżki na końcach rzędów "
                    "(np. zawinięcie na denku/kopule), aby zatrzymać szyk zamiast go zawijać."
                )
                projected_points = projected_points[turn_keep_mask]
                normals = normals[turn_keep_mask]
                row_ids = row_ids[turn_keep_mask]
                raw_points = raw_points[turn_keep_mask]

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
        valid_points_mask = np.isfinite(points_arr).all(axis=1)
        if not np.all(valid_points_mask):
            points_arr = points_arr[valid_points_mask]
            row_ids_arr = row_ids_arr[valid_points_mask]
        raw_points_arr = None if raw_points is None else np.asarray(raw_points, dtype=float)
        if raw_points_arr is not None and len(raw_points_arr) > 0 and len(raw_points_arr) == len(valid_points_mask):
            raw_points_arr = raw_points_arr[valid_points_mask]
        preview_mesh = None
        axis_vec = None
        if fast_preview:
            preview_mesh = self._get_projection_mesh(for_preview=True)
            axis_vec = self._get_effective_pattern_axis_vector(preview_mesh)
        for row_id in np.unique(row_ids_arr):
            row_points = points_arr[row_ids_arr == row_id]
            if len(row_points) >= 2:
                if fast_preview:
                    row_fast = self._decimate_row_for_preview(row_points, preview_density)
                    if preview_mesh is not None and len(row_fast) > 0:
                        snapped, _snapped_normals = self._project_points_to_surface(
                            row_fast,
                            mesh_override=preview_mesh,
                            axis_vec=axis_vec,
                        )
                        if snapped is not None and len(snapped) == len(row_fast):
                            row_fast = np.asarray(snapped, dtype=float)
                    rows.append(trim_path_row_sharp_turns(row_fast))
                elif raw_points_arr is not None and len(raw_points_arr) == len(points_arr):
                    row_raw_points = raw_points_arr[row_ids_arr == row_id]
                    rows.append(self._build_smooth_path_row(row_raw_points, row_points))
                else:
                    rows.append(trim_path_row_sharp_turns(row_points))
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
        axis_vec = self._get_effective_pattern_axis_vector(source_mesh)
        dense_projected, _dense_normals = self._project_points_to_surface(dense_raw_points, mesh_override=source_mesh, axis_vec=axis_vec)
        if dense_projected is None or len(dense_projected) < 2:
            return projected_row_points
        dense_projected = np.asarray(dense_projected, dtype=float)
        dense_valid = np.isfinite(dense_projected).all(axis=1)
        if not np.any(dense_valid):
            return projected_row_points
        dense_projected = dense_projected[dense_valid]
        if len(dense_projected) < 2:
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
            dense_projected = remove_path_jump_outliers(dense_projected)
            dense_projected = remove_path_angle_spikes(dense_projected)
            dense_projected = trim_path_row_sharp_turns(dense_projected)
        return dense_projected

    def _smooth_and_resnap_row(self, points, mesh_ref, window=7):
        points = np.asarray(points, dtype=float)
        smoothed = smooth_path_points(points, window=window)
        if mesh_ref is None:
            return smoothed
        axis_vec = self._get_effective_pattern_axis_vector(mesh_ref)
        snapped, _normals = self._project_points_to_surface(smoothed, mesh_override=mesh_ref, axis_vec=axis_vec)
        if snapped is None or len(snapped) == 0:
            return smoothed
        valid = np.isfinite(snapped).all(axis=1)
        if not np.any(valid):
            return smoothed
        return np.asarray(snapped[valid], dtype=float)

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

    def _schedule_preview_mesh_build(self, mesh, target_faces, kind, force=False, reset_camera=False):
        if mesh is None:
            return
        generation_id = self._preview_mesh_generation_id
        self._show_busy_preview_indicator("Przygotowuję uproszczoną siatkę podglądu...")
        self.log(f"[Tab 2] Przygotowuję siatkę podglądu ({kind}, cel: ~{target_faces} trójkątów)...")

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
            self.log(f"[Tab 2] Gotowa siatka podglądu ({kind}).")
            self._refresh_mesh_preview(reset_camera=reset_camera)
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
            self.log("[Tab 2] Etap 1: wczytuję geometrię bryły.")
            source_mesh = self._load_trimesh_geometry(path)
            auto_axis_applied = False
            if center_enabled:
                self.log("[Tab 2] Etap 2: Auto-centruj aktywne - automatycznie wyszukuję oś Z i centruję model.")
                source_mesh = align_mesh_to_longest_extent(source_mesh)
                source_mesh = prepare_mesh_for_surface_work(source_mesh, auto_align=False, center_on_bbox_center=True)
                auto_axis_applied = True
            try:
                source_faces = int(len(source_mesh.faces))
            except Exception:
                source_faces = 0
            
            # Wyodrębnij skorupę zewnętrzną
            candidate_shell = extract_external_surface_mesh(source_mesh, strict=False)
            quality = analyze_filtered_shell_quality(source_mesh, candidate_shell)
            
            # Do WYŚWIETLANIA: użyj skorupy TYLKO jeśli jakość jest akceptowalna
            # (nie ucina za dużo geometrii). Inaczej zachowaj pełny model.
            if quality.get("accept", True) and candidate_shell is not None and _safe_face_count(candidate_shell) > 0:
                working_mesh = candidate_shell
                self.log(
                    f"[Tab 2] Skorupa zewnętrzna zaakceptowana do wyświetlania (face_ratio={quality.get('face_ratio', 0.0):.2f})."
                )
            else:
                working_mesh = source_mesh.copy()
                self.log(
                    f"[Tab 2] Filtr skorupy odrzucony (face_ratio={quality.get('face_ratio', 0.0):.2f}), "
                    f"zachowuję pełną bryłę do wyświetlania."
                )

            preprocessed = False
            working_faces = 0
            reduced_faces = 0
            try:
                working_faces = int(len(working_mesh.faces))
            except Exception:
                working_faces = 0
            if working_faces > 350000:
                target_faces = 180000 if working_faces > 900000 else 240000
                self.log(f"[Tab 2] Etap 4: upraszczam skorupę roboczą ({working_faces} -> ~{target_faces} trójkątów).")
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
            self.log("[Tab 2] Etap 5: przygotowuję wynik do wyświetlenia i projekcji.")
            # Przygotuj dedykowaną siatkę do Boolean: niezależna od display mesh
            # Użyj source_mesh z naprawą - NIE uciętej skorupy
            boolean_candidate = source_mesh.copy()
            boolean_candidate = repair_mesh_for_boolean(boolean_candidate)
            # Spróbuj wyciągnąć największy komponent (usuwa drobne śmieci wewnętrzne)
            try:
                components = boolean_candidate.split(only_watertight=False)
                if components and len(components) > 1:
                    # Weź największy komponent wg objętości bounding box
                    def _bbox_volume(c):
                        try:
                            b = np.asarray(c.bounds, dtype=float)
                            e = np.maximum(b[1] - b[0], 0.0)
                            return float(e[0] * e[1] * e[2])
                        except Exception:
                            return 0.0
                    largest = max(components, key=_bbox_volume)
                    # Użyj największego komponentu tylko jeśli jest wystarczająco duży
                    largest_ratio = _safe_face_count(largest) / max(1, _safe_face_count(boolean_candidate))
                    if largest_ratio >= 0.15:  # co najmniej 15% oryginalnej siatki
                        boolean_candidate = largest
                        self.log(f"[Tab 2] Boolean: wyodrębniono największy komponent ({_safe_face_count(boolean_candidate)} trójkątów, {largest_ratio:.0%} oryginału).")
            except Exception:
                pass
            boolean_candidate = repair_mesh_for_boolean(boolean_candidate)
            boolean_mesh = boolean_candidate
            return {
                "source_mesh": source_mesh,
                "working_mesh": working_mesh,
                "boolean_mesh": boolean_mesh,
                "source_faces": source_faces,
                "working_faces": working_faces,
                "preprocessed": preprocessed,
                "reduced_faces": reduced_faces,
                "auto_axis_applied": auto_axis_applied,
            }

        def _on_done(payload):
            source_mesh = payload["source_mesh"]
            working_mesh = payload["working_mesh"]
            self._source_mesh = source_mesh
            self._boolean_mesh = payload.get("boolean_mesh")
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
            self._last_placement_meta = []
            self.stamp_position_confirmed = False
            self.lbl_mesh_path.setText(path)
            self.combo_axis.setCurrentText("Z")
            self._update_pattern_height_default()
            self.log(f"[Tab 2] Wczytano bryłę: {path}")
            if payload.get("auto_axis_applied"):
                self.log("[Tab 2] Auto-centruj aktywne: oś Z została wyznaczona automatycznie przy wczytywaniu modelu (przycisk ukryty).")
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
            self.log("[Tab 2] Etap 6: odświeżam widok i buduję cache podglądu.")
            self._refresh_mesh_preview(reset_camera=True)
            self._schedule_preview_mesh_build(working_mesh, target_faces=70000, kind="display", reset_camera=True)
            self._try_restore_pending_project_state()
            self._mesh_load_worker = None
            self._is_busy = False
            self._hide_busy_preview_indicator()
            self.open_section(self.sec_pattern)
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
            self._last_placement_meta = []
            self.stamp_position_confirmed = False
            pose_is_default = all(
                abs(value) < 1e-9 for value in (
                    self.spin_stamp_x.value(), self.spin_stamp_y.value(), self.spin_stamp_z.value(),
                    self.spin_stamp_rx.value(), self.spin_stamp_ry.value(), self.spin_stamp_rz.value(),
                )
            )
            if self.mesh is not None and pose_is_default:
                if not self._auto_anchor_stamp_to_pattern_endpoint():
                    self.log("[Tab 2] Nie udało się automatycznie zaczepić stempla do końca szyku (top/bottom).")
            self.lbl_stamp_path.setText(path)
            self.log(f"[Tab 2] Wczytano stempel: {path}")
            self._refresh_mesh_preview()
            self._try_restore_pending_project_state()
            self.update_status()
        except Exception as exc:
            QMessageBox.critical(self, "Błąd wczytywania stempla", str(exc))

    def _auto_anchor_stamp_to_pattern_endpoint(self):
        if self.mesh is None or self.stamp_mesh is None:
            return False

        if not self._last_path_rows:
            projected_points, _normals, row_ids, raw_points = self._generate_surface_projection_data(for_preview=True)
            if projected_points is None or len(projected_points) == 0:
                return False
            rows = self._build_path_rows(projected_points, row_ids, raw_points=raw_points, fast_preview=False)
            if not rows:
                return False
            self._last_path_rows = rows
            self._selected_path_row_ids = [int(row_id) for row_id in sorted(set(np.asarray(row_ids, dtype=int).tolist()))]
            self._populate_path_row_selector(self._selected_path_row_ids)

        preferred = self._working_stamp_anchor_place if self._working_stamp_anchor_place in ("top", "middle", "bottom") else "top"
        fallback_order = ["top", "middle", "bottom"]
        places_to_try = [preferred] + [p for p in fallback_order if p != preferred]
        for place in places_to_try:
            point, normal = self._get_selected_path_endpoint(place)
            if point is None or normal is None:
                continue
            self._working_stamp_anchor_place = place
            anchor_transform = self._build_anchor_transform(
                point + np.asarray(normal, dtype=float) * self.spin_normal_offset.value(),
                normal,
            )
            x, y, z, rx, ry, rz = self._decompose_transform(anchor_transform)
            self._set_working_stamp_pose_fields(x, y, z, rx, ry, rz)
            self.stamp_position_confirmed = False
            self._cancel_working_stamp_widget()
            return True

        return False

    def _project_points_to_surface(self, points, mesh_override=None, axis_vec=None):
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
        hit_source = np.zeros(len(points), dtype=np.int8)
        axis_points = None
        radial_dirs = None
        axis_vec_arr = None
        outside_dist = 100.0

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
                valid_all = radial_len > 1e-10
                if np.any(valid_all):
                    radial_dirs[valid_all] = radial_vec[valid_all] / radial_len[valid_all, None]
                for i in range(len(radial_dirs)):
                    if radial_len[i] < 1e-9:
                        radial_dirs[i] = np.array([1.0, 0.0, 0.0])
                valid = radial_len > 1e-10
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
                            hit_source[orig_idx] = 1
                            try:
                                face_normal = mesh_ref.face_normals[int(index_tri[local_idx])]
                                face_norm_len = np.linalg.norm(face_normal)
                                if face_norm_len > 1e-9:
                                    normals[orig_idx] = face_normal / face_norm_len
                            except Exception:
                                pass

        remaining_idx = np.where(~hit_mask)[0]
        if len(remaining_idx) > 0 and axis_points is not None and radial_dirs is not None:
            valid_second = np.linalg.norm(radial_dirs[remaining_idx], axis=1) > 1e-12
            if np.any(valid_second):
                local_idx = remaining_idx[valid_second]
                try:
                    ray_origins2 = axis_points[local_idx]
                    ray_dirs2 = radial_dirs[local_idx]
                    dir_norm = np.linalg.norm(ray_dirs2, axis=1)
                    for i in range(len(ray_dirs2)):
                        if dir_norm[i] < 1e-9:
                            ray_dirs2[i] = np.array([1.0, 0.0, 0.0])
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
                        hit_source[orig_idx] = 1
                        try:
                            face_normal = mesh_ref.face_normals[int(index_tri2[local_i])]
                            face_norm_len = np.linalg.norm(face_normal)
                            if face_norm_len > 1e-9:
                                normals[orig_idx] = face_normal / face_norm_len
                        except Exception:
                            pass

        remaining_idx = np.where(~hit_mask)[0]
        if len(remaining_idx) > 0:
            nearest_mesh = mesh_ref
            nearest_face_count = _safe_face_count(nearest_mesh)
            if nearest_face_count > 300000:
                candidates = []
                if self._projection_mesh_fast is not None:
                    candidates.append(self._projection_mesh_fast)
                if self._projection_mesh is not None:
                    candidates.append(self._projection_mesh)
                if self._display_mesh is not None:
                    candidates.append(self._display_mesh)
                for cand in candidates:
                    cand_faces = _safe_face_count(cand)
                    if cand_faces > 0 and cand_faces < nearest_face_count:
                        nearest_mesh = cand
                        nearest_face_count = cand_faces
            if nearest_face_count > 500000:
                self.log(
                    f"[Tab 2] Pomijam nearest fallback na bardzo dużej siatce ({nearest_face_count} trójkątów), aby uniknąć błędu pamięci."
                )
                result = None
            else:
                try:
                    result = nearest_mesh.nearest.on_surface(points[remaining_idx])
                except Exception as exc:
                    self.log(f"[Tab 2] Rzut na powierzchnię nie powiódł się: {exc}")
                    result = None
            if result is not None:
                nearest_points = points[remaining_idx]
                face_indices = None
                if isinstance(result, tuple):
                    if len(result) >= 1:
                        nearest_points = np.asarray(result[0], dtype=float)
                    if len(result) >= 3:
                        face_indices = np.asarray(result[2])
                else:
                    nearest_points = np.asarray(result, dtype=float)
                if nearest_points.ndim == 1:
                    nearest_points = nearest_points.reshape(1, -1)
                projected[remaining_idx] = nearest_points
                hit_mask[remaining_idx] = True
                hit_source[remaining_idx] = 2
                if face_indices is not None and len(face_indices) > 0:
                    face_indices = face_indices.astype(int)
                    if len(face_indices) != len(remaining_idx):
                        face_indices = np.resize(face_indices, len(remaining_idx))
                    nrm = nearest_mesh.face_normals[face_indices]
                    if nrm.ndim == 1:
                        nrm = nrm.reshape(1, -1)
                    norm = np.linalg.norm(nrm, axis=1, keepdims=True)
                    nrm = nrm / np.where(norm > 1e-9, norm, 1.0)
                    normals[remaining_idx] = nrm

            unresolved_idx = np.where(~hit_mask)[0]
            if len(unresolved_idx) > 0:
                projected[unresolved_idx] = np.nan
                normals[unresolved_idx] = 0.0

        if axis_vec_arr is not None and radial_dirs is not None and np.any(hit_mask):
            projected_axis_component = projected @ axis_vec_arr
            projected_axis_points = np.outer(projected_axis_component, axis_vec_arr)
            projected_radial = projected - projected_axis_points
            projected_radial_len = np.linalg.norm(projected_radial, axis=1)
            projected_radial_dirs = np.zeros_like(projected_radial)
            projected_valid = projected_radial_len > 1e-6
            if np.any(projected_valid):
                projected_radial_dirs[projected_valid] = projected_radial[projected_valid] / projected_radial_len[projected_valid, None]
            radial_valid = np.linalg.norm(radial_dirs, axis=1) > 1e-9
            ray_sourced = hit_source == 1
            orientation_valid = hit_mask & projected_valid & radial_valid & ray_sourced & np.isfinite(projected).all(axis=1)
            if np.any(orientation_valid):
                side_dot = np.einsum("ij,ij->i", projected_radial_dirs, radial_dirs)
                wrong_side_mask = orientation_valid & (side_dot < -0.15)
                normal_norm = np.linalg.norm(normals, axis=1)
                normal_valid = normal_norm > 1e-9
                ray_dirs = -radial_dirs
                back_hit_mask = orientation_valid & normal_valid & (np.einsum("ij,ij->i", normals, ray_dirs) > 0.15)
                reject_mask = wrong_side_mask | back_hit_mask
                if np.any(reject_mask):
                    reject_idx = np.where(reject_mask)[0]
                    recovered = False
                    try:
                        nearest_result = mesh_ref.nearest.on_surface(points[reject_idx])
                    except Exception:
                        nearest_result = None

                    if nearest_result is not None:
                        nearest_points = points[reject_idx]
                        nearest_faces = None
                        if isinstance(nearest_result, tuple):
                            if len(nearest_result) >= 1:
                                nearest_points = np.asarray(nearest_result[0], dtype=float)
                            if len(nearest_result) >= 2:
                                nearest_dist = np.asarray(nearest_result[1], dtype=float).reshape(-1)
                            else:
                                nearest_dist = np.full(len(reject_idx), np.inf, dtype=float)
                            if len(nearest_result) >= 3:
                                nearest_faces = np.asarray(nearest_result[2], dtype=int)
                        else:
                            nearest_points = np.asarray(nearest_result, dtype=float)
                            nearest_dist = np.linalg.norm(nearest_points - points[reject_idx], axis=1)

                        if nearest_points.ndim == 1:
                            nearest_points = nearest_points.reshape(1, -1)
                        if len(nearest_points) == len(reject_idx):
                            dist_limit = max(35.0, outside_dist * 0.12)
                            accept_mask = np.isfinite(nearest_dist) & (nearest_dist <= dist_limit)
                            if np.any(accept_mask):
                                accept_idx = reject_idx[accept_mask]
                                projected[accept_idx] = nearest_points[accept_mask]
                                hit_mask[accept_idx] = True
                                if nearest_faces is not None and len(nearest_faces) == len(reject_idx):
                                    face_sel = nearest_faces[accept_mask].astype(int)
                                    try:
                                        nrm = np.asarray(mesh_ref.face_normals[face_sel], dtype=float)
                                        if nrm.ndim == 1:
                                            nrm = nrm.reshape(1, -1)
                                        nrm_norm = np.linalg.norm(nrm, axis=1, keepdims=True)
                                        nrm = nrm / np.where(nrm_norm > 1e-9, nrm_norm, 1.0)
                                        normals[accept_idx] = nrm
                                    except Exception:
                                        pass
                                recovered = True

                    remaining_reject = reject_mask.copy()
                    if recovered:
                        remaining_reject = reject_mask & (~hit_mask)
                    if np.any(remaining_reject):
                        projected[remaining_reject] = np.nan
                        normals[remaining_reject] = 0.0
                        hit_mask[remaining_reject] = False

        return projected, normals

    def _get_projection_mesh(self, for_preview=False):
        if self.mesh is None:
            return None
        if for_preview and self._projection_mesh_fast is not None:
            return self._projection_mesh_fast
        if for_preview and self._display_mesh is not None:
            display_faces = _safe_face_count(self._display_mesh)
            if 0 < display_faces <= 300000:
                self._projection_mesh_fast = self._display_mesh
                return self._projection_mesh_fast
            self.log(f"[Tab 2] Siatka display jest zbyt duża do projekcji ({display_faces} trójkątów) - buduję lżejszą kopię.")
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
        if face_count > 300000:
            target_faces = min(target_faces, 90000)
        if face_count > 150000:
            self.log(f"[Tab 2] Upraszczam siatkę do rzutowania promieni ({face_count} -> ~{target_faces} trójkątów), aby uniknąć zawieszenia.")
        projection_mesh = self._build_preview_mesh(self.mesh, target_faces=target_faces, force=True)
        if face_count > 300000 and _safe_face_count(projection_mesh) > 90000:
            try:
                mesh_pv = pv.wrap(projection_mesh)
                if not mesh_pv.is_all_triangles:
                    mesh_pv = mesh_pv.triangulate()
                current_faces = max(1, _safe_face_count(projection_mesh))
                reduction = 1.0 - min(0.99, 90000.0 / float(current_faces))
                reduced_pv = mesh_pv.decimate_pro(reduction, preserve_topology=True)
                faces_arr = np.asarray(reduced_pv.faces)
                if faces_arr.size >= 4:
                    faces_tri = faces_arr.reshape(-1, 4)[:, 1:4]
                    reduced_tm = trimesh.Trimesh(
                        vertices=np.asarray(reduced_pv.points),
                        faces=faces_tri,
                        process=False,
                    )
                    if _safe_face_count(reduced_tm) > 0:
                        projection_mesh = reduced_tm
            except Exception as exc:
                self.log(f"[Tab 2] Dodatkowa decymacja siatki projekcyjnej do <=90000 trójkątów nie powiodła się: {exc}")
        projection_mesh = self._prepare_projection_mesh_surface(projection_mesh, fast_mode=for_preview)
        if for_preview and _safe_face_count(projection_mesh) > 300000:
            self.log("[Tab 2] Ostrzeżenie: siatka projekcyjna nadal jest duża; wyłączam nearest fallback dla bezpieczeństwa pamięci.")
        if for_preview:
            self._projection_mesh_fast = projection_mesh
            return self._projection_mesh_fast
        self._projection_mesh = projection_mesh
        return self._projection_mesh

    def _get_boolean_source_mesh(self):
        # Priorytet: oczyszczona skorupa dedykowana do Boolean (bez wewnętrznych śmieci)
        if getattr(self, '_boolean_mesh', None) is not None:
            return self._boolean_mesh
        # Fallback: oryginalna siatka źródłowa
        if self._source_mesh is not None:
            return self._source_mesh
        return self.mesh

    def _prepare_projection_mesh_surface(self, mesh, fast_mode=False):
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
        combined = np.array(user_matrix, dtype=float)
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
        user_matrix = np.array(user_matrix)
        combined = user_matrix
        x, y, z, rx, ry, rz = self._decompose_transform(combined)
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
        self._cancel_working_stamp_widget()
        # Usuń statyczny podgląd stempla (z _add_working_stamp_preview) żeby nie
        # było widać dwóch stempli jednocześnie podczas ręcznego pozycjonowania.
        static_stamp_names = [n for n in self._preview_actor_names if n.startswith("surface_working_stamp_")]
        for name in static_stamp_names:
            try:
                self.plotter.remove_actor(name, render=False)
            except Exception:
                pass
            self._preview_actor_names.remove(name)
        self._working_stamp_actor = self.plotter.add_mesh(pv.wrap(preview_mesh), color=(0.98, 0.72, 0.18), name=self._working_stamp_live_name)
        self._working_stamp_actor.user_matrix = np.array(self._working_stamp_base_transform, dtype=float)
        halo_mesh = self._build_working_stamp_halo_mesh()
        if halo_mesh is not None:
            self._working_stamp_halo_actor = self.plotter.add_mesh(halo_mesh, style='wireframe', color=(0.98, 0.72, 0.18), opacity=0.25, line_width=1, name=self._working_stamp_halo_name)
            self._working_stamp_halo_actor.user_matrix = np.array(self._working_stamp_base_transform, dtype=float)
        axes_meshes = self._build_working_stamp_axes_meshes()
        axes_colors = ['red', 'green', 'blue']
        for mesh, color, name in zip(axes_meshes, axes_colors, self._working_stamp_axes_names):
            actor = self.plotter.add_mesh(mesh, color=color, opacity=0.5, line_width=4, name=name)
            actor.user_matrix = np.array(self._working_stamp_base_transform, dtype=float)
            self._working_stamp_axes_actors.append(actor)
        self._update_working_stamp_helpers(self._working_stamp_base_transform)
        self._working_stamp_widget = self.plotter.add_affine_transform_widget(
            self._working_stamp_actor,
            scale=2.0,
            interact_callback=self._on_working_stamp_widget_interact,
            release_callback=self._on_working_stamp_widget_release,
        )
        if self._working_stamp_widget is not None:
            for act in getattr(self._working_stamp_widget, '_arrows', []) + getattr(self._working_stamp_widget, '_circles', []):
                try:
                    act.prop.opacity = 0.5
                except Exception:
                    pass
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
                self._working_stamp_base_transform = np.array(extra, dtype=float)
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
        axis_vec = self._get_effective_pattern_axis_vector(self._get_projection_mesh())
        axis_vals = row_points @ axis_vec
        if place == 'bottom':
            point = row_points[int(np.argmin(axis_vals))]
        elif place == 'middle':
            mid = 0.5 * (float(np.min(axis_vals)) + float(np.max(axis_vals)))
            point = row_points[int(np.argmin(np.abs(axis_vals - mid)))]
        else:
            point = row_points[int(np.argmax(axis_vals))]
        projected, normals = self._project_points_to_surface(np.asarray(point, dtype=float).reshape(1, 3), mesh_override=self._get_projection_mesh())
        if len(projected) == 0:
            return None, None
        return np.asarray(projected[0], dtype=float), np.asarray(normals[0], dtype=float)

    def _build_anchor_transform(self, point, normal):
        transform = np.eye(4)
        if self.chk_align_normal.isChecked():
            normal = np.array(normal, dtype=float)
            norm_len = np.linalg.norm(normal)
            if norm_len > 1e-9:
                normal = normal / norm_len
            else:
                normal = np.array([0.0, 0.0, 1.0])
            # Opcjonalne odwrócenie normalnej — gdy stempel wychodzi do góry nogami
            if self.chk_invert_normal.isChecked():
                normal = -normal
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
        finite_mask = np.isfinite(points_arr).all(axis=1)
        points_arr = points_arr[finite_mask]
        if len(points_arr) < 2:
            return

        try:
            mesh_ref = self._display_mesh if self._display_mesh is not None else self.mesh
            bounds = np.asarray(mesh_ref.bounds, dtype=float) if mesh_ref is not None else None
            model_diag = float(np.linalg.norm(bounds[1] - bounds[0])) if bounds is not None and bounds.shape == (2, 3) else 0.0
        except Exception:
            model_diag = 0.0

        seg_lengths = np.linalg.norm(np.diff(points_arr, axis=0), axis=1)
        valid_seg = seg_lengths[np.isfinite(seg_lengths) & (seg_lengths > 1e-9)]
        seg_median = float(np.median(valid_seg)) if len(valid_seg) > 0 else 0.0
        if len(valid_seg) > 0:
            seg_p75 = float(np.percentile(valid_seg, 75))
            seg_p90 = float(np.percentile(valid_seg, 90))
        else:
            seg_p75 = 0.0
            seg_p90 = 0.0

        neck_like_profile = (
            model_diag > 1e-6
            and seg_median > 0.0
            and (seg_median / model_diag) < 0.025
        )
        aggressive_neck_mode = bool(getattr(self, "chk_aggressive_neck_mode", None) and self.chk_aggressive_neck_mode.isChecked())
        if aggressive_neck_mode:
            diag_factor = 0.12
            median_factor = 3.4
            p75_factor = 2.5
            p90_factor = 1.7
        else:
            diag_factor = 0.16 if neck_like_profile else 0.24
            median_factor = 4.2
            p75_factor = 3.0
            p90_factor = 2.0

        jump_threshold = max(
            16.0,
            seg_median * median_factor,
            seg_p75 * p75_factor,
            seg_p90 * p90_factor,
            model_diag * diag_factor,
        )

        split_after = np.where(seg_lengths > jump_threshold)[0]
        starts = [0] + [int(i + 1) for i in split_after]
        ends = [int(i + 1) for i in split_after] + [len(points_arr)]

        for seg_idx, (start, end) in enumerate(zip(starts, ends)):
            segment = points_arr[start:end]
            if len(segment) < 2:
                continue
            try:
                path_poly = pv.lines_from_points(segment, close=False)
            except Exception:
                continue
            name = f"surface_path_{row_idx}_{seg_idx}_{len(self._preview_actor_names)}"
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