#!/usr/bin/env python3
"""Repro scenariusza uzytkownika: stempel przeciagniety w INNE miejsce bryly,
lekko obrocony, zapisany - wygenerowany pattern MUSI zostac na powierzchni.

Model mentalny: wybijanie liter na dzbanku - kazdy stempel prostopadly do
lokalnej powierzchni + manualna korekta pozy z pierwszego stempla.

Sprawdza:
1. kazdy wygenerowany stempel lezy NA powierzchni (srodek blisko anchoru),
2. stempel najblizszy pozycji manualnej odtwarza zapisana poze.
"""
import os
import sys
import math

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_API", "pyside6")

import numpy as np
import trimesh
from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication(sys.argv)

from universal_pattern_generator import (
    SurfaceModeTab,
    align_mesh_to_longest_extent,
    prepare_mesh_for_surface_work,
)

BASE = r"D:\MIREK\DRUKI 3D\Lampa Andrzeja MOLD\Groszek Wulkan do lampy 6"
BODY = os.path.join(BASE, "LAMPA  6 SOLID.stl")
STAMP = os.path.join(BASE, "GROSZEK WULKAN FINAL 21 08 2026.stl")

tab = SurfaceModeTab(None, lambda msg: None)

# --- Bryla jak w aplikacji (auto-centrowanie + wyrownanie osi) ---
mesh = trimesh.load(BODY)
mesh = align_mesh_to_longest_extent(mesh)
mesh = prepare_mesh_for_surface_work(mesh, auto_align=False, center_on_bbox_center=True)
tab.mesh = mesh
tab._display_mesh = mesh
print("bryla: faces=%d" % len(mesh.faces))

tab.stamp_mesh = trimesh.load(STAMP)
print("stempel: faces=%d" % len(tab.stamp_mesh.faces))

# Parametry szyku z projektu uzytkownika
tab.spin_pattern_bottom.setValue(0.0)
tab.spin_pattern_top.setValue(0.0)
tab.spin_pattern_height.setValue(350.0)
tab.spin_pitch.setValue(800.0)
tab.spin_rows.setValue(3)
tab.spin_count.setValue(7)
tab.spin_row_angle_offset.setValue(45.0)
tab.spin_row_z_offset.setValue(6.0)
tab.spin_normal_offset.setValue(0.0)
tab.chk_scale.setChecked(False)
tab.chk_invert_normal.setChecked(False)
tab.chk_align_normal.setChecked(True)

# --- 1) Szyk + auto-umieszczenie stempla na koncu rzedu ---
rows, row_ids, _, _ = tab._generate_parametric_spiral_rows()
tab._last_path_rows = rows
tab._selected_path_row_ids = [int(r) for r in sorted(set(np.asarray(row_ids).tolist()))]
tab._populate_path_row_selector(tab._selected_path_row_ids)
print("rzedow sciezki:", len(rows))

tab.place_working_stamp("top")

# --- 2) Uzytkownik PRZECIAGA stempel w inne miejsce bryly (srodek rzedu 2)
#        i lekko go obraca / wglebia, potem zapisuje pozycje ---
target_row = rows[min(1, len(rows) - 1)]
mid = np.asarray(target_row[len(target_row) // 2], dtype=float)
proj, nrms = tab._project_points_to_surface(mid.reshape(1, 3), mesh_override=tab._get_projection_mesh())
p_ref, n_ref = np.asarray(proj[0], dtype=float), np.asarray(nrms[0], dtype=float)
manual_anchor = tab._build_anchor_transform(p_ref, n_ref)

twist = trimesh.transformations.rotation_matrix(math.radians(37.0), [0, 0, 1])
sink = trimesh.transformations.translation_matrix([0, 0, -2.0])
manual_pose = manual_anchor @ twist @ sink

x, y, z, rx, ry, rz = tab._decompose_transform(manual_pose)
tab._set_working_stamp_pose_fields(x, y, z, rx, ry, rz)
tab.confirm_working_stamp_position()
print("pozycja zapisana:", tab.stamp_position_confirmed)

delta = tab._compute_manual_pose_delta()
assert delta is not None, "delta is None!"
print("delta: |t|=%.3f mm (powinno byc male - tylko lokalna korekta)" % float(np.linalg.norm(delta[:3, 3])))

# --- 3) Generowanie patternu + kopie stempli ---
placements = tab._generate_surface_layout()
tab._last_path_rows = []  # dokladnie to robi _on_done finalnego podgladu
tab._last_placements = placements
print("pozycji w patternie: %d" % len(placements))

delta2 = tab._compute_manual_pose_delta()
assert delta2 is not None, "delta zniknela po wygenerowaniu patternu!"

bounds = np.asarray(tab.stamp_mesh.bounds, dtype=float)
c_local = tab.stamp_mesh.centroid - bounds.mean(axis=0)
stamp_size = float(np.max(tab.stamp_mesh.bounding_box.extents))

fails = 0
for i, (p, n, s) in enumerate(placements):
    copy = tab._build_stamp_copy(p, n, s, manual_delta=delta2)
    d_anchor = float(np.linalg.norm(np.asarray(copy.center_mass) - np.asarray(p)))
    if d_anchor > stamp_size:
        fails += 1
        if fails <= 5:
            print("  stempel %d: |srodek-anchor|=%.1f mm  <-- POZA POWIERZCHNIA" % (i, d_anchor))
print("stempli oderwanych od powierzchni: %d/%d (prog %.1f mm)" % (fails, len(placements), stamp_size))

# --- 4) Stempel najblizszy pozycji manualnej musi odtwarzac zapisana poze ---
manual_t = manual_pose[:3, 3]
dists = [float(np.linalg.norm(np.asarray(p) - manual_t)) for p, _, _ in placements]
j = int(np.argmin(dists))
copy = tab._build_stamp_copy(*placements[j], manual_delta=delta2)
expected_cm = (manual_pose @ np.append(c_local, 1.0))[:3]
err = float(np.linalg.norm(np.asarray(copy.center_mass) - expected_cm))
print("stempel #%d najblizszy pozycji manualnej: blad pozy=%.2f mm (anchor %.2f mm od pkt. manualnego)" % (j, err, dists[j]))

if fails:
    print("=> BLAD: stemple nie leza na powierzchni")
    sys.exit(1)
if err > 15.0:
    print("=> BLAD: stempel nie odtwarza zapisanej pozy")
    sys.exit(1)
print("=> OK: wszystkie stemple na powierzchni, prostopadle + manualna korekta")
