#!/usr/bin/env python3
"""Test alignment without Unicode"""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import trimesh
from core.deform import align_mesh

print("CONE ALIGNMENT TEST")
print("=" * 60)

# Test: Simple cone
cone = trimesh.creation.cone(radius=20.0, height=60.0, sections=64)
print(f"Original: radius=20mm, height=60mm")

aligned = align_mesh(cone)
z = aligned.vertices[:, 2]
z_min = float(z.min())
z_max = float(z.max())

# Measure radius at bottom 5% and top 5%
bottom_5pct = z <= z_min + 0.05 * (z_max - z_min)
top_5pct = z >= z_max - 0.05 * (z_max - z_min)

r_bottom = float(np.sqrt((aligned.vertices[bottom_5pct][:, :2] ** 2).sum(axis=1).max()))
r_top = float(np.sqrt((aligned.vertices[top_5pct][:, :2] ** 2).sum(axis=1).max()))

print(f"After alignment:")
print(f"  Z range: [{z_min:.1f}, {z_max:.1f}]")
print(f"  Radius at base (Z~0): {r_bottom:.1f} mm (want 20)")
print(f"  Radius at top (Z~60): {r_top:.1f} mm (want 0)")
print(f"  Result: {'PASS' if r_bottom > r_top and z_min < 0.1 else 'FAIL'}")
