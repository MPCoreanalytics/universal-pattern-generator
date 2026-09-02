#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
shared_core.py
===============
Wspolny rdzen aplikacji "Universal Pattern Generator", uzywany zarowno przez
Tryb Rury (pipe_mode.py) jak i przyszly Tryb Powierzchni / Lampy
(universal_pattern_generator.py).

Zawiera:
- paleta kolorow (dark mode) i stale bezpieczenstwa / wydajnosciowe,
- widgety UI wspolne dla obu trybow (CollapsibleSection, custom spinboxy),
- watek obliczeniowy (ComputeWorker),
- generyczny "slot stempla" (StampSlot),
- caly silnik operacji boolean, ktory jest mesh-agnostyczny (nie wie nic o tym,
  czy operuje na rurze, czy na dowolnej innej bryle).

Wydzielone z pipe_perforation_app.py w ramach Fazy 1 planu rozbudowy
(zobacz PLAN_ROZBUDOWY.md) - czysty refaktor, bez zmiany zachowania.
"""
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed

import trimesh
import numpy as np

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QDoubleSpinBox, QSpinBox, QFrame, QToolButton,
    QSizePolicy
)
from PySide6.QtCore import Qt, QThread, Signal

from app_logger import get_logger
_log = get_logger(__name__)

# ----------------------------------------------------------------------
# STALE
# ----------------------------------------------------------------------
BOOL_SECTIONS = 32
PREVIEW_SECTIONS = 64
MAX_WORKERS = 4
SEGMENT_OVERLAP = 2.0

MAX_PIPE_LENGTH_MM = 2000
MAX_STAMPS_PER_ROW = 1000
MAX_TOTAL_STAMPS_WARN = 5000
MAX_TOTAL_STAMPS_HARD = 20000

# ----------------------------------------------------------------------
# DARK MODE PALETA
# ----------------------------------------------------------------------
DARK_BG = "#1e1e2e"
DARK_PANEL = "#252535"
DARK_CARD = "#2a2a3a"
DARK_BORDER = "#3a3a4a"
DARK_TEXT = "#cdd6f4"
DARK_TEXT_DIM = "#6c7086"
DARK_ACCENT_RED = "#f38ba8"
DARK_ACCENT_GREEN = "#a6e3a1"
DARK_ACCENT_BLUE = "#89b4fa"
DARK_ACCENT_PURPLE = "#cba6f7"
DARK_ACCENT_ORANGE = "#fab387"
DARK_ACCENT_CYAN = "#89dceb"
DARK_ACCENT_YELLOW = "#f9e2af"
DARK_INPUT_BG = "#313244"
DARK_LOG_BG = "#11111b"
DARK_LOG_TEXT = "#a6e3a1"

# ----------------------------------------------------------------------
# CUSTOM WIDGETS (BLOKADA SCROLLOWANIA)
# ----------------------------------------------------------------------
class CustomDoubleSpinBox(QDoubleSpinBox):
    def wheelEvent(self, event):
        event.ignore()

class CustomSpinBox(QSpinBox):
    def wheelEvent(self, event):
        event.ignore()

# ----------------------------------------------------------------------
# WIDGET: ROZWIJANA SEKCJA (Collapsible Section)
# ----------------------------------------------------------------------
class CollapsibleSection(QWidget):
    toggled_signal = Signal(object, bool)

    def __init__(self, title, color=DARK_ACCENT_BLUE, parent=None):
        super().__init__(parent)
        self._is_collapsed = True
        self._color = color
        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(0, 0, 0, 0)
        self.main_layout.setSpacing(2)

        self.header = QToolButton()
        self.header.setStyleSheet(f"""
            QToolButton {{
                background-color: {color};
                color: {DARK_BG};
                border: none;
                border-radius: 4px;
                padding: 8px 10px;
                font-weight: bold;
                font-size: 13px;
                text-align: left;
            }}
            QToolButton:hover {{
                background-color: {self._lighter(color)};
            }}
        """)
        self.header.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.header.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.header.setArrowType(Qt.RightArrow)
        self.header.setText(f"  {title}")
        self.header.setCheckable(True)
        self.header.setChecked(False)
        self.header.clicked.connect(self.toggle)
        self.main_layout.addWidget(self.header)

        self.content_frame = QFrame()
        self.content_frame.setStyleSheet(f"""
            QFrame {{
                background-color: {DARK_CARD};
                border: 1px solid {DARK_BORDER};
                border-top: none;
                border-radius: 0 0 4px 4px;
            }}
        """)
        self.content_layout = QVBoxLayout(self.content_frame)
        self.content_layout.setContentsMargins(8, 8, 8, 8)
        self.content_layout.setSpacing(6)
        self.main_layout.addWidget(self.content_frame)
        self.content_frame.setVisible(False)

    def _lighter(self, hex_color, factor=1.15):
        hex_color = hex_color.lstrip('#')
        r = min(255, int(int(hex_color[0:2], 16) * factor))
        g = min(255, int(int(hex_color[2:4], 16) * factor))
        b = min(255, int(int(hex_color[4:6], 16) * factor))
        return f"#{r:02x}{g:02x}{b:02x}"

    def toggle(self):
        self._is_collapsed = not self.header.isChecked()
        self.content_frame.setVisible(self.header.isChecked())
        self.header.setArrowType(Qt.DownArrow if self.header.isChecked() else Qt.RightArrow)
        self.toggled_signal.emit(self, self.header.isChecked())

    def add_widget(self, widget):
        self.content_layout.addWidget(widget)

    def add_layout(self, layout):
        container = QWidget()
        container.setLayout(layout)
        self.content_layout.addWidget(container)

    def set_collapsed(self, collapsed):
        self._is_collapsed = collapsed
        self.header.setChecked(not collapsed)
        self.content_frame.setVisible(not collapsed)
        self.header.setArrowType(Qt.DownArrow if not collapsed else Qt.RightArrow)

# ----------------------------------------------------------------------
# SILNIK: NAPRAWA I POMOCNICZE FUNKCJE MESH-AGNOSTYCZNE
# ----------------------------------------------------------------------
def repair_mesh_for_boolean(mesh):
    try:
        mesh.remove_infinite_values()
        mesh.merge_vertices()
        mesh.remove_duplicate_faces()
        mesh.remove_degenerate_faces()
        mesh.remove_unreferenced_vertices()
        trimesh.repair.fix_normals(mesh)
        trimesh.repair.fix_winding(mesh)
        if not mesh.is_watertight:
            trimesh.repair.fill_holes(mesh)
    except Exception as exc:
        _log.warning("repair_mesh_for_boolean: wyjątek podczas naprawy siatki: %s", exc)
    return mesh

def get_stamp_extents(stamp_mesh):
    bounds = stamp_mesh.bounds
    return bounds[0, 2], bounds[1, 2]

# ----------------------------------------------------------------------
# SILNIK: SEGMENTACJA I OPERACJE BOOLEAN (dowolny mesh, nie tylko rura)
# ----------------------------------------------------------------------
def segment_pipe(pipe_mesh, segment_count):
    if segment_count <= 1:
        return [pipe_mesh]
    bounds = pipe_mesh.bounds
    z_min, z_max = bounds[0, 2], bounds[1, 2]
    z_range = z_max - z_min
    seg_height = z_range / segment_count
    x_extent = bounds[1, 0] - bounds[0, 0] + 10
    y_extent = bounds[1, 1] - bounds[0, 1] + 10
    segments = []
    for i in range(segment_count):
        z_low = z_min + i * seg_height - SEGMENT_OVERLAP / 2
        z_high = z_min + (i + 1) * seg_height + SEGMENT_OVERLAP / 2
        bbox = trimesh.creation.box(extents=[x_extent, y_extent, z_high - z_low])
        bbox.apply_translation([0, 0, (z_low + z_high) / 2])
        try:
            # Zmiana z blender na manifold
            seg = pipe_mesh.intersection(bbox, engine='manifold', check_volume=False)
            if seg is not None and len(seg.vertices) > 0:
                segments.append(seg)
        except Exception:
            seg = pipe_mesh.copy()
            mask = (seg.vertices[:, 2] >= z_low) & (seg.vertices[:, 2] <= z_high)
            if np.any(mask):
                seg.update_vertices(mask)
            segments.append(seg)
    return segments

def assign_stamps_to_segments(transforms, stamp_z_extent, segment_bounds):
    segment_stamps = [[] for _ in range(len(segment_bounds))]
    if not transforms:
        return segment_stamps
    for idx, T in enumerate(transforms):
        z_pos = T[2, 3]
        z_min = z_pos + stamp_z_extent[0]
        z_max = z_pos + stamp_z_extent[1]
        for seg_idx, (seg_z_min, seg_z_max) in enumerate(segment_bounds):
            if z_min <= seg_z_max and z_max >= seg_z_min:
                segment_stamps[seg_idx].append(idx)
    return segment_stamps

def _adaptive_batch_size(mesh):
    try:
        n_faces = len(mesh.faces)
    except Exception:
        return 150
    if n_faces < 100_000:
        return 300
    elif n_faces < 500_000:
        return 150
    else:
        return 50

def process_segment(pipe_segment, stamp_mesh, transforms, stamp_indices, union_mode=False, batch_size=None, stats=None, stats_lock=None):
    if pipe_segment is None or len(pipe_segment.vertices) == 0:
        return None
    if not stamp_indices:
        return pipe_segment
    if batch_size is None:
        batch_size = _adaptive_batch_size(pipe_segment) * 2

    seg_bounds = pipe_segment.bounds
    seg_z_min, seg_z_max = seg_bounds[0, 2], seg_bounds[1, 2]
    seg_x_min, seg_x_max = seg_bounds[0, 0], seg_bounds[1, 0]
    seg_y_min, seg_y_max = seg_bounds[0, 1], seg_bounds[1, 1]
    stamp_bounds = stamp_mesh.bounds
    stamp_dx = stamp_bounds[1, 0] - stamp_bounds[0, 0]
    stamp_dy = stamp_bounds[1, 1] - stamp_bounds[0, 1]
    stamp_dz = stamp_bounds[1, 2] - stamp_bounds[0, 2]

    valid_indices = []
    for idx in stamp_indices:
        T = transforms[idx]
        stamp_center = stamp_mesh.bounding_box.centroid
        stamp_world_center = T[:3, :3] @ stamp_center + T[:3, 3]
        half_extents = [stamp_dx/2, stamp_dy/2, stamp_dz/2]
        rot_matrix = np.abs(T[:3, :3])
        world_extents = rot_matrix @ np.array(half_extents)
        stamp_world_min = stamp_world_center - world_extents
        stamp_world_max = stamp_world_center + world_extents
        overlap_z = (stamp_world_min[2] <= seg_z_max) and (stamp_world_max[2] >= seg_z_min)
        overlap_x = (stamp_world_min[0] <= seg_x_max) and (stamp_world_max[0] >= seg_x_min)
        overlap_y = (stamp_world_min[1] <= seg_y_max) and (stamp_world_max[1] >= seg_y_min)
        if overlap_x and overlap_y and overlap_z:
            valid_indices.append(idx)

    if not valid_indices:
        if stats is not None:
            if stats_lock is not None:
                with stats_lock:
                    stats['total'] += len(stamp_indices)
                    stats['noop'] += len(stamp_indices)
            else:
                stats['total'] += len(stamp_indices)
                stats['noop'] += len(stamp_indices)
        return pipe_segment

    stamp_indices = valid_indices
    stamp_copies = []
    for idx in stamp_indices:
        stamp_copy = stamp_mesh.copy()
        stamp_copy.apply_transform(transforms[idx])
        stamp_copies.append(stamp_copy)

    def _record(n_total, n_noop=0, n_failed=0, err_msg=None):
        if stats is None:
            return
        if stats_lock is not None:
            with stats_lock:
                stats['total'] += n_total
                stats['noop'] += n_noop
                stats['failed'] += n_failed
                if err_msg is not None:
                    samples = stats.setdefault('error_samples', [])
                    if len(samples) < 5:
                        samples.append(err_msg)
        else:
            stats['total'] += n_total
            stats['noop'] += n_noop
            stats['failed'] += n_failed
            if err_msg is not None:
                samples = stats.setdefault('error_samples', [])
                if len(samples) < 5:
                    samples.append(err_msg)

    result = pipe_segment
    chunks = [stamp_copies[i:i + batch_size] for i in range(0, len(stamp_copies), batch_size)]
    for chunk in chunks:
        before_count = len(result.vertices)
        try:
            if len(chunk) > 1:
                try:
                    # Zmiana z blender na manifold
                    combined_chunk = trimesh.boolean.union(chunk, engine='manifold', check_volume=False)
                    if combined_chunk is not None and len(combined_chunk.vertices) > 0:
                        chunk_to_apply = [combined_chunk]
                    else:
                        chunk_to_apply = chunk
                except Exception:
                    chunk_to_apply = chunk
            else:
                chunk_to_apply = chunk

            # Zmiana z blender na manifold
            if union_mode:
                new_result = trimesh.boolean.union([result] + chunk_to_apply, engine='manifold', check_volume=False)
            else:
                new_result = trimesh.boolean.difference([result] + chunk_to_apply, engine='manifold', check_volume=False)
            if new_result is None or len(new_result.vertices) == 0:
                return None
            _record(len(chunk), n_noop=(len(chunk) if len(new_result.vertices) == before_count else 0))
            result = new_result
        except Exception:
            for stamp_copy in chunk:
                before = len(result.vertices)
                try:
                    # Zmiana z blender na manifold
                    if union_mode:
                        new_result = result.union(stamp_copy, engine='manifold', check_volume=False)
                    else:
                        new_result = result.difference(stamp_copy, engine='manifold', check_volume=False)
                    if new_result is None or len(new_result.vertices) == 0:
                        return None
                    _record(1, n_noop=(1 if len(new_result.vertices) == before else 0))
                    result = new_result
                except Exception as e_single:
                    _record(1, n_failed=1, err_msg=f"{type(e_single).__name__}: {e_single}")
                    continue
    return result

def process_segments_parallel(pipe_segments, stamp_mesh, transforms, segment_stamps, union_mode=False, progress_callback=None, stats=None, stats_lock=None):
    results = [None] * len(pipe_segments)
    total = len(pipe_segments)
    completed = 0
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {}
        for i, (seg, indices) in enumerate(zip(pipe_segments, segment_stamps)):
            if seg is not None:
                future = executor.submit(process_segment, seg, stamp_mesh, transforms, indices, union_mode, None, stats, stats_lock)
                futures[future] = i
        for future in as_completed(futures):
            idx = futures[future]
            try:
                results[idx] = future.result()
            except Exception as e:
                msg = f"Blad segmentu {idx}: {e}"
                _log.error("process_segments_parallel: %s", msg, exc_info=True)
                if stats is not None:
                    if stats_lock is not None:
                        with stats_lock:
                            stats.setdefault('segment_errors', []).append(msg)
                    else:
                        stats.setdefault('segment_errors', []).append(msg)
                results[idx] = None
            completed += 1
            if progress_callback:
                progress_callback(completed, total)
    return results

def combine_segments(segments):
    valid = [s for s in segments if s is not None and len(s.vertices) > 0]
    if not valid:
        return None

    if len(valid) == 1:
        return valid[0]

    # Zmiana: uzywamy boolean union zamiast zwyklego concatenate, aby zlikwidowac
    # wewnetrzne sciany (dekle) powstale przez nalozenie segmentow (SEGMENT_OVERLAP).
    try:
        combined = trimesh.boolean.union(valid, engine='manifold', check_volume=False)
        if combined is not None and len(combined.vertices) > 0:
            # Optymalizacja po laczeniu - scalenie ewentualnych mikroszczelin
            combined.merge_vertices()
            trimesh.repair.fix_normals(combined)
            return combined
    except Exception as e:
        _log.error("combine_segments: błąd union segmentów: %s", e, exc_info=True)

    # Awaryjny fallback, jesli silnik zawiedzie
    fallback = trimesh.util.concatenate(valid)
    fallback.merge_vertices()
    return fallback

def perforate_pipe_with_stamp(pipe_mesh, stamp_mesh, transforms, stamp_z_extent, segment_count, union_mode=False, progress_callback=None, stats=None, stats_lock=None):
    if pipe_mesh is None:
        return None
    if not transforms:
        return pipe_mesh
    pipe_bounds = pipe_mesh.bounds
    pipe_z_min, pipe_z_max = pipe_bounds[0, 2], pipe_bounds[1, 2]
    valid_transforms = []
    skipped_count = 0
    for T in transforms:
        stamp_z_pos = T[2, 3]
        stamp_z_min_world = stamp_z_pos + stamp_z_extent[0]
        stamp_z_max_world = stamp_z_pos + stamp_z_extent[1]
        if stamp_z_max_world >= pipe_z_min and stamp_z_min_world <= pipe_z_max:
            valid_transforms.append(T)
        else:
            skipped_count += 1
    if skipped_count > 0 and stats is not None:
        if stats_lock is not None:
            with stats_lock:
                stats['total'] = stats.get('total', 0) + skipped_count
                stats['noop'] = stats.get('noop', 0) + skipped_count
        else:
            stats['total'] = stats.get('total', 0) + skipped_count
            stats['noop'] = stats.get('noop', 0) + skipped_count
    if not valid_transforms:
        return pipe_mesh
    transforms = valid_transforms
    segments = segment_pipe(pipe_mesh, segment_count)
    segment_bounds = [(s.bounds[0, 2], s.bounds[1, 2]) if s else (0, 0) for s in segments]
    segment_stamps = assign_stamps_to_segments(transforms, stamp_z_extent, segment_bounds)
    if stats is not None:
        stats['total_assigned'] = stats.get('total_assigned', 0) + sum(len(s) for s in segment_stamps)
    results = process_segments_parallel(
        segments, stamp_mesh, transforms, segment_stamps, union_mode, progress_callback, stats, stats_lock
    )
    return combine_segments(results)

# ----------------------------------------------------------------------
# WATEK OBLICZENIOWY
# ----------------------------------------------------------------------
class ComputeWorker(QThread):
    finished_ok = Signal(object)
    finished_err = Signal(str)
    progress = Signal(int, int)

    def __init__(self, fn, *args, **kwargs):
        super().__init__()
        self.fn = fn
        self.args = args
        self.kwargs = kwargs

    def run(self):
        try:
            def progress_cb(c, t):
                self.progress.emit(c, t)
            import inspect
            try:
                sig = inspect.signature(self.fn)
                accepts = "progress_callback" in sig.parameters or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            except:
                accepts = False
            if accepts:
                result = self.fn(*self.args, **self.kwargs, progress_callback=progress_cb)
            else:
                result = self.fn(*self.args, **self.kwargs)
            self.finished_ok.emit(result)
        except Exception as e:
            tb = traceback.format_exc()
            self.finished_err.emit(f"{e}\n{tb}")

# ----------------------------------------------------------------------
# GENERYCZNY SLOT STEMPLA (wspolny dla Pipe Mode i Any Model Perforation)
# ----------------------------------------------------------------------
class StampSlot:
    def __init__(self, key, name, color):
        self.key = key
        self.name = name
        self.color = color
        self.mesh = None
        self.base_transform = None
        self.anchor_z = None
        self.anchor_angle_deg = None
        self.z_extent = (0, 0)
        self.transforms = []
        self.positions = []
        self.preview_geom_cache = None
        self.preview_geom_cache_key = None
        self.actor = None
        self.widget = None
        self.live_name = f"stamp_live_{key}"
        self.preview_name = f"preview_{key}"
        self.halo_actor = None
        self.axes_actors = []
        self.halo_name = f"stamp_halo_{key}"
        self.axes_names = [f"stamp_axes_{key}_x", f"stamp_axes_{key}_y", f"stamp_axes_{key}_z"]
        self.spin_x = None
        self.spin_y = None
        self.spin_z = None
        self.spin_r = None
        self.spin_rx = None
        self.spin_ry = None
        self.spin_rz = None
        self.chk_union = None
        self.lbl_info = None
        self.lbl_file = None
        self.file_path = None
        self.position_confirmed = True
