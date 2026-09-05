#!/usr/bin/env python3
"""Smoke test - write results to file"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_API", "pyside6")

output = []

def log(msg):
    output.append(msg)
    print(msg, flush=True)

log("=" * 60)
log("SMOKE TEST - Universal Pattern Generator")
log("=" * 60)

# Test 1: Check Python version
log(f"\nPython version: {sys.version}")

# Test 2: Import core modules
try:
    log("\nTesting imports...")
    from app_logger import get_logger
    log("  ✓ app_logger")
    
    from shared_core import DARK_BG, DARK_BORDER
    log("  ✓ shared_core")
    
    from core.deform import align_mesh, NUM_POINTS
    log("  ✓ core.deform")
    
    from PySide6.QtWidgets import QApplication
    log("  ✓ PySide6.QtWidgets")
    
    import trimesh
    log("  ✓ trimesh")
    
    import numpy as np
    log("  ✓ numpy")
    
    log("\n✓ All core imports successful!")
    
    # Test 3: Run a simple function
    log("\nTesting functions...")
    from universal_pattern_generator import compute_scale_for_radius
    result = compute_scale_for_radius(50.0, 0.0, 100.0, 0.5, 1.5)
    log(f"  compute_scale_for_radius(50.0, 0.0, 100.0, 0.5, 1.5) = {result}")
    assert result == 1.0, f"Expected 1.0, got {result}"
    log("  ✓ Function test passed!")
    
except Exception as e:
    log(f"\n✗ Error: {e}")
    import traceback
    traceback.print_exc()

log("\n" + "=" * 60)
log("SMOKE TEST COMPLETE")
log("=" * 60)

# Write to file
with open("smoke_test_results.txt", "w", encoding="utf-8") as f:
    f.write("\n".join(output))

sys.exit(0)
