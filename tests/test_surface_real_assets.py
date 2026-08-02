import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import trimesh
from PySide6.QtWidgets import QApplication

from universal_pattern_generator import SurfaceModeTab


MESH_PATH = r"C:\Users\mirek\OneDrive\Desktop\Nowy folder\Butelka na Wino RAW 31_07_2026.stl"
STAMP_PATH = r"C:\Users\mirek\OneDrive\Desktop\Nowy folder\Fasolka PEŁNA Płaska.stl"


class _DummyPlotter:
    def add_text(self, *args, **kwargs):
        return object()

    def add_mesh(self, *args, **kwargs):
        return object()

    def remove_actor(self, *args, **kwargs):
        pass

    def render(self):
        pass


def test_surface_pipeline_handles_user_bottle_scan_and_flat_stamp():
    if not (os.path.exists(MESH_PATH) and os.path.exists(STAMP_PATH)):
        return

    app = QApplication.instance() or QApplication([])
    _ = app
    tab = SurfaceModeTab(plotter=_DummyPlotter(), log_fn=lambda *args, **kwargs: None)
    mesh = tab._load_trimesh_geometry(MESH_PATH)
    stamp = tab._load_trimesh_geometry(STAMP_PATH)

    tab.mesh = mesh
    tab.stamp_mesh = stamp
    tab.combo_axis.setCurrentText("Z")
    tab.spin_pattern_bottom.setValue(0.0)
    tab.spin_pattern_top.setValue(0.0)
    tab.spin_pattern_height.setValue(0.0)
    tab.spin_work_radius.setValue(12.0)
    tab.spin_pitch.setValue(10.0)
    tab.spin_rows.setValue(3)
    tab.spin_count.setValue(12)
    tab.spin_row_angle_offset.setValue(45.0)
    tab.spin_normal_smoothing.setValue(0.0)
    tab.chk_scale.setChecked(False)
    tab.chk_align_normal.setChecked(False)

    projected_points, normals, row_ids, raw_points = tab._generate_surface_projection_data(for_preview=True)
    assert len(projected_points) > 0
    assert len(normals) == len(projected_points)
    assert len(row_ids) == len(projected_points)
    assert len(raw_points) == len(projected_points)
    assert np.isfinite(projected_points).all()

    preview_rows = tab._build_path_rows(projected_points, row_ids, raw_points=raw_points, fast_preview=False)
    assert len(preview_rows) > 0
    assert all(len(row) >= 2 for row in preview_rows)

    placements = tab._generate_surface_layout()
    assert len(placements) > 0
    assert all(np.isfinite(anchor).all() and np.isfinite(normal).all() for anchor, normal, _scale in placements)
