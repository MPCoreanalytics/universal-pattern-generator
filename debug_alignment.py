#!/usr/bin/env python3
"""Debug test to understand alignment issue"""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import trimesh
from core.deform import align_mesh

print("=" * 70)
print("DEBUG: Detailed cone alignment analysis")
print("=" * 70)

# Create simple cone
cone = trimesh.creation.cone(radius=20.0, height=60.0, sections=64)
print(f"\n[Original Cone]")
print(f"  Radius: {cone.bounds[1][0] - cone.bounds[0][0]:.1f} mm")
print(f"  Height: {cone.bounds[1][2] - cone.bounds[0][2]:.1f} mm")
z_vals = cone.vertices[:, 2]
print(f"  Z range: [{z_vals.min():.1f}, {z_vals.max():.1f}]")

# Test 1: Direct alignment without rotation
print(f"\n[Test 1: Align original cone (no rotation)]")
aligned1 = align_mesh(cone)
z1 = aligned1.vertices[:, 2]
print(f"  Z range: [{z1.min():.1f}, {z1.max():.1f}]")
r2_at_z_min = (aligned1.vertices[z1 <= z1.min() + 0.01 * (z1.max() - z1.min())][:, :2] ** 2).sum(axis=1)
r2_at_z_max = (aligned1.vertices[z1 >= z1.max() - 0.01 * (z1.max() - z1.min())][:, :2] ** 2).sum(axis=1)
print(f"  Radius at Z≈0: {np.sqrt(r2_at_z_min.max()):.1f} mm (should be 20)")
print(f"  Radius at Z≈60: {np.sqrt(r2_at_z_max.max()):.1f} mm (should be 0)")

# Test 2: With small rotation
print(f"\n[Test 2: Align cone after small rotation]")
cone2 = trimesh.creation.cone(radius=20.0, height=60.0, sections=64)
cone2.apply_transform(trimesh.transformations.rotation_matrix(np.pi/6, [1, 0, 0]))
aligned2 = align_mesh(cone2)
z2 = aligned2.vertices[:, 2]
print(f"  Z range: [{z2.min():.1f}, {z2.max():.1f}]")
r2_at_z_min = (aligned2.vertices[z2 <= z2.min() + 0.01 * (z2.max() - z2.min())][:, :2] ** 2).sum(axis=1)
r2_at_z_max = (aligned2.vertices[z2 >= z2.max() - 0.01 * (z2.max() - z2.min())][:, :2] ** 2).sum(axis=1)
print(f"  Radius at Z≈0: {np.sqrt(r2_at_z_min.max()):.1f} mm")
print(f"  Radius at Z≈60: {np.sqrt(r2_at_z_max.max()):.1f} mm")

# Test 3: Check PCA axes
print(f"\n[Test 3: Check PCA axis detection]")
cone3 = trimesh.creation.cone(radius=20.0, height=60.0, sections=64)
verts = np.asarray(cone3.vertices, dtype=float)
centered = verts - verts.mean(axis=0)
cov = centered.T @ centered
eigvals, eigvecs = np.linalg.eigh(cov)
order = np.argsort(eigvals)[::-1]
print(f"  Eigenvalues (sorted): {eigvals[order]}")
print(f"  Longest axis direction: {eigvecs[:, order[0]]}")
print(f"  (Should be along Z, approximately [0, 0, 1])")

# Test 4: Check what happens with inverted cone (tip down)
print(f"\n[Test 4: Inverted cone (tip at Z=0)]")
cone4 = trimesh.creation.cone(radius=20.0, height=60.0, sections=64)
cone4.apply_transform(trimesh.transformations.rotation_matrix(np.pi, [1.0, 0.0, 0.0]))
aligned4 = align_mesh(cone4)
z4 = aligned4.vertices[:, 2]
print(f"  Z range: [{z4.min():.1f}, {z4.max():.1f}]")
r2_at_z_min = (aligned4.vertices[z4 <= z4.min() + 0.01 * (z4.max() - z4.min())][:, :2] ** 2).sum(axis=1)
r2_at_z_max = (aligned4.vertices[z4 >= z4.max() - 0.01 * (z4.max() - z4.min())][:, :2] ** 2).sum(axis=1)
print(f"  Radius at Z≈0: {np.sqrt(r2_at_z_min.max()):.1f} mm (should flip to 20)")
print(f"  Radius at Z≈60: {np.sqrt(r2_at_z_max.max()):.1f} mm (should flip to 0)")

print("\n" + "=" * 70)
