#!/usr/bin/env python3
"""Debug repro: porownuje pozycje stempli z parametrami sciezki spiralnej."""
import os
import sys
import math

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_API", "pyside6")

import numpy as np
import trimesh
from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication(sys.argv)

from universal_pattern_generator import SurfaceModeTab

tab = SurfaceModeTab(None, lambda msg: None)

# Prosty cylinder jak na screenshocie uzytkownika: r=48mm, h=350mm
cyl = trimesh.creation.cylinder(radius=48.0, height=350.0, sections=128)
tab.mesh = cyl
tab._display_mesh = cyl
tab._projection_mesh_fast = None

# Parametry z projektu uzytkownika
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

# 1) Linie sciezki (zielone linie w podgladzie)
rows, row_ids, all_pts, all_normals = tab._generate_parametric_spiral_rows()
print("=== SCIEZKI (zielone linie) ===")
print("liczba rzedow:", len(rows))
for i, r in enumerate(rows):
    zs = r[:, 2]
    angs = np.degrees(np.unwrap(np.arctan2(r[:, 1], r[:, 0])))
    print(f"rzed {i}: n={len(r)} z=[{zs.min():.1f}..{zs.max():.1f}] "
          f"kat=[{angs.min():.1f}..{angs.max():.1f}] "
          f"start=(z={zs[0]:.1f}, ang={angs[0]:.1f}) end=(z={zs[-1]:.1f}, ang={angs[-1]:.1f})")

# 2) Pozycje stempli
placements = tab._generate_surface_layout()
meta = tab._last_placement_meta
print()
print("=== POZYCJE STEMPLI ===")
print("liczba stempli:", len(placements))
by_row = {}
for (anchor, nrm, scale), m in zip(placements, meta):
    by_row.setdefault(m["row_number"], []).append((anchor, nrm, m))
for rn in sorted(by_row):
    print(f"--- rzed {rn} ({len(by_row[rn])} stempli)")
    prev_ang = None
    for anchor, nrm, m in by_row[rn]:
        a = anchor
        ang = math.degrees(math.atan2(a[1], a[0]))
        r = math.hypot(a[0], a[1])
        d_ang = "" if prev_ang is None else f" d_ang={ang - prev_ang:6.1f}"
        prev_ang = ang
        print("  #%2d z=%7.1f ang=%7.1f r=%5.1f nrm=(%4.2f,%4.2f,%4.2f)%s"
              % (m["pattern_number"], a[2], ang, r, nrm[0], nrm[1], nrm[2], d_ang))

# 3) Czy stemple leza na liniach sciezki?
print()
print("=== ODLEGLOSC STEMPLA OD JEGO LINII SCIEZKI ===")
for rn in sorted(by_row):
    row_idx = rn - 1
    if row_idx >= len(rows):
        continue
    poly = rows[row_idx]
    dists = []
    for anchor, nrm, m in by_row[rn]:
        # min odleglosc punkt-lamana (uproszczona: min do punktow lamanej)
        d = np.linalg.norm(poly - anchor, axis=1).min()
        dists.append(d)
    print(f"rzed {rn}: max dist = {max(dists):.2f} mm, mean = {np.mean(dists):.2f} mm")
