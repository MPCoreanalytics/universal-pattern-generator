#!/usr/bin/env python3
"""Repro: recznie ustawiona poza stempla ginie po wygenerowaniu finalnego podgladu.

Scenariusz uzytkownika (Tab 2):
1. Wczytaj bryle + stempel, wygeneruj szyk (zielone linie) - OK
2. Ustaw stempel recznie i zapisz pozycje - OK
3. Generuj pattern / Boolean - stempel NIE jest powielany tak jak zapisano

Podejrzenie: _on_done finalnego podgladu czysci _last_path_rows, a
_compute_manual_pose_delta() bez _last_path_rows zwraca None -> delta pozy
jest po cichu odrzucana i stemple dostaja domyslna orientacje anchoru.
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

# --- 1) Bryla jak w aplikacji (auto-centrowanie + wyrownanie osi) ---
mesh = trimesh.load(BODY)
mesh = align_mesh_to_longest_extent(mesh)
mesh = prepare_mesh_for_surface_work(mesh, auto_align=False, center_on_bbox_center=True)
tab.mesh = mesh
tab._display_mesh = mesh
tab._projection_mesh_fast = None
print("bryla: faces=%d bounds=%s" % (len(mesh.faces), np.round(mesh.bounds, 1).tolist()))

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

# --- 2) Szyk + zapis pozycji stempla z reczna korekta ---
rows, row_ids, _, _ = tab._generate_parametric_spiral_rows()
tab._last_path_rows = rows
tab._selected_path_row_ids = [int(r) for r in sorted(set(row_ids.tolist()))] if len(row_ids) else list(range(len(rows)))
tab._populate_path_row_selector(tab._selected_path_row_ids)
print("rzedow sciezki:", len(rows))

tab.place_working_stamp("top")
print("po place_working_stamp: x=%.1f y=%.1f z=%.1f rx=%.1f ry=%.1f rz=%.1f" % (
    tab.spin_stamp_x.value(), tab.spin_stamp_y.value(), tab.spin_stamp_z.value(),
    tab.spin_stamp_rx.value(), tab.spin_stamp_ry.value(), tab.spin_stamp_rz.value()))

# Uzytkownik recznie dokreca stempel: obrot 37 deg wokol osi stempla + wglebienie
tab.spin_stamp_rz.setValue(tab.spin_stamp_rz.value() + 37.0)
tab.spin_stamp_z.setValue(tab.spin_stamp_z.value() - 2.0)
tab.confirm_working_stamp_position()
print("pozycja zapisana:", tab.stamp_position_confirmed)

delta_before = tab._compute_manual_pose_delta()
print("delta PRZED finalnym podgladem: %s" % ("OK (4x4)" if delta_before is not None else "None"))

# --- 3) Finalny podglad: symulacja _on_done (czysci _last_path_rows!) ---
placements = tab._generate_surface_layout()
tab._last_path_rows = []          # dokladnie to robi _on_done
tab._last_placements = placements
print("wygenerowano %d pozycji" % len(placements))

delta_after = tab._compute_manual_pose_delta()
print("delta PO finalnym podgladzie: %s" % ("OK (4x4)" if delta_after is not None else "None <-- BUG"))

# --- 4) Porownanie orientacji kopii stempla: z delta vs bez ---
if placements:
    pt, nrm, scale = placements[0]
    ref_anchor = tab._build_anchor_transform(pt, nrm)

    good = tab._build_stamp_copy(pt, nrm, scale, manual_delta=delta_before)
    bad = tab._build_stamp_copy(pt, nrm, scale, manual_delta=delta_after)
    if good is not None and bad is not None:
        # porownaj srodki i orientacje (przez moment bezwladnosci / rozrzut wierzcholkow)
        cg = good.center_mass
        cb = bad.center_mass
        dist = float(np.linalg.norm(cg - cb))
        vg = good.vertices - cg
        vb = bad.vertices - cb
        orient_diff = float(np.abs(np.cov(vg.T) - np.cov(vb.T)).max())
        print("roznica polozenia srodka stempla: %.3f mm" % dist)
        print("roznica orientacji (max elem. kowariancji): %.3f" % orient_diff)
        if dist > 0.01 or orient_diff > 0.01:
            print("=> BLAD: finalny pattern NIE powiela zapisanej pozy stempla")
            sys.exit(1)
        else:
            print("=> OK: poza powielona identycznie przed i po wygenerowaniu patternu")

# --- 5) Delta po podgladzie musi byc identyczna jak przed ---
if delta_before is None or delta_after is None:
    print("=> BLAD: delta zniknela po wygenerowaniu patternu")
    sys.exit(1)
dd = float(np.abs(delta_before - delta_after).max())
print("max roznica delta przed/po: %.6f" % dd)
if dd > 1e-9:
    print("=> BLAD: delta zmienila sie po wygenerowaniu patternu")
    sys.exit(1)
print("=> OK: delta stabilna, zapisana poza stempla jest powielana w calym szyku")
