#!/usr/bin/env python3
"""Smoke test - verify app components work"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_API", "pyside6")

print("=" * 60)
print("SMOKE TEST - Universal Pattern Generator")
print("=" * 60)

# Test 1: Check Python version
print(f"\n✓ Python version: {sys.version}")

# Test 2: Import core modules
try:
    print("\nTesting imports...")
    from app_logger import get_logger
    print("  ✓ app_logger")
    
    from shared_core import DARK_BG, DARK_BORDER
    print("  ✓ shared_core")
    
    from core.deform import align_mesh
    print("  ✓ core.deform")
    
    from PySide6.QtWidgets import QApplication
    print("  ✓ PySide6.QtWidgets")
    
    import trimesh
    print("  ✓ trimesh")
    
    import numpy as np
    print("  ✓ numpy")
    
    print("\n✓ All core imports successful!")
    
except Exception as e:
    print(f"\n✗ Import failed: {e}")
    import traceback
    traceback.print_exc()
    sys.exit(1)

# Test 3: Try running one simple test
print("\n" + "=" * 60)
print("Running sample unit tests...")
print("=" * 60)

try:
    import pytest
    exit_code = pytest.main([
        'tests/test_surface_helpers.py::test_scale_mapping_clamps_and_interpolates',
        '-v',
        '--tb=short'
    ])
    if exit_code == 0:
        print("\n✓ Sample test passed!")
    else:
        print(f"\n⚠ Test suite exited with code {exit_code}")
        
except Exception as e:
    print(f"✗ Could not run tests: {e}")
    import traceback
    traceback.print_exc()

print("\n" + "=" * 60)
print("SMOKE TEST COMPLETE")
print("=" * 60)
