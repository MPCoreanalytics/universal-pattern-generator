#!/usr/bin/env python3
"""Inspect cone mesh structure"""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import trimesh

cone = trimesh.creation.cone(radius=20.0, height=60.0, sections=64)

print("Cone bounds:", cone.bounds)
print("Cone extents:", cone.extents)
print("Cone vertices shape:", cone.vertices.shape)
print("Cone Z range:", cone.vertices[:, 2].min(), "to", cone.vertices[:, 2].max())
print("Cone X range:", cone.vertices[:, 0].min(), "to", cone.vertices[:, 0].max())
print("Cone Y range:", cone.vertices[:, 1].min(), "to", cone.vertices[:, 1].max())

# Check which dimension has most variance
verts = cone.vertices
print("\nVariances:")
print("  X variance:", np.var(verts[:, 0]))
print("  Y variance:", np.var(verts[:, 1]))
print("  Z variance:", np.var(verts[:, 2]))

# Check the actual extents
print("\nExtents (max - min):")
print("  X extent:", verts[:, 0].max() - verts[:, 0].min())
print("  Y extent:", verts[:, 1].max() - verts[:, 1].min())
print("  Z extent:", verts[:, 2].max() - verts[:, 2].min())
