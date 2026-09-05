#!/usr/bin/env python3
"""Quick smoke test - focused on key functionality"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_API", "pyside6")

results = []

def test(name, func):
    try:
        func()
        results.append((name, True, None))
        print(f"✓ {name}")
        return True
    except Exception as e:
        results.append((name, False, str(e)))
        print(f"✗ {name}: {e}")
        return False

# Test 1: Core imports
def test_imports():
    from app_logger import get_logger
    from shared_core import DARK_BG
    from core.deform import align_mesh, NUM_POINTS
    from universal_pattern_generator import compute_scale_for_radius
    from pipe_mode import generate_hole_positions
    import trimesh
    import numpy as np

# Test 2: Scale computation
def test_scale_computation():
    from universal_pattern_generator import compute_scale_for_radius
    assert compute_scale_for_radius(0.0, 0.0, 100.0, 0.5, 1.5) == 0.5
    assert compute_scale_for_radius(50.0, 0.0, 100.0, 0.5, 1.5) == 1.0
    assert compute_scale_for_radius(100.0, 0.0, 100.0, 0.5, 1.5) == 1.5

# Test 3: Pattern span resolution
def test_pattern_span():
    from universal_pattern_generator import resolve_pattern_span
    start, end, height = resolve_pattern_span(-20.0, 40.0, 100.0)
    assert start == -20.0
    assert end == 40.0
    assert height == 60.0

# Test 4: Surface normal estimation
def test_surface_normals():
    import numpy as np
    import trimesh
    from universal_pattern_generator import estimate_local_surface_normals
    mesh = trimesh.creation.box()
    point = np.array([0.0, 0.0, 0.5], dtype=float)
    normals = estimate_local_surface_normals(mesh, [point], 0.0)
    assert normals.shape == (1, 3)

# Test 5: Mesh deformation
def test_mesh_deformation():
    import numpy as np
    import trimesh
    from core.deform import deform_mesh
    mesh = trimesh.creation.box()
    profiles = {
        "X": [1.0] * 15,
        "Y": [1.0] * 15,
        "Z": [1.0] * 15
    }
    result = deform_mesh(mesh, profiles)
    assert isinstance(result, trimesh.Trimesh)

# Test 6: Mesh alignment
def test_mesh_align():
    import numpy as np
    import trimesh
    from core.deform import align_mesh
    mesh = trimesh.creation.box(extents=(10.0, 30.0, 80.0))
    aligned = align_mesh(mesh)
    assert isinstance(aligned, trimesh.Trimesh)

print("=" * 70)
print("UNIVERSAL PATTERN GENERATOR - SMOKE TEST")
print("=" * 70)
print()

test("Core module imports", test_imports)
test("Scale computation", test_scale_computation)
test("Pattern span resolution", test_pattern_span)
test("Surface normal estimation", test_surface_normals)
test("Mesh deformation algorithm", test_mesh_deformation)
test("Mesh alignment", test_mesh_align)

print()
print("=" * 70)
passed = sum(1 for _, result, _ in results if result)
failed = sum(1 for _, result, _ in results if not result)
print(f"RESULTS: {passed}/{len(results)} tests passed")
print("=" * 70)

if failed > 0:
    print("\nFailed tests:")
    for name, result, error in results:
        if not result:
            print(f"  ✗ {name}")
            print(f"    {error}")

sys.exit(0 if failed == 0 else 1)
