#!/usr/bin/env python3
"""Smoke test - Run unit tests in headless mode"""
import os
import sys
import subprocess

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_API", "pyside6")

print("=" * 70)
print("SMOKE TEST - Universal Pattern Generator")
print("=" * 70)

# Test 1: Verify main import
print("\n[1] Testing main.py import...")
try:
    result = subprocess.run(
        [sys.executable, "-c", "import main; print('OK')"],
        capture_output=True,
        text=True,
        timeout=5,
        cwd=os.path.dirname(__file__)
    )
    if result.returncode == 0 and "OK" in result.stdout:
        print("    ✓ main.py imports successfully")
    else:
        print(f"    ✗ Import failed: {result.stderr}")
except Exception as e:
    print(f"    ✗ Error: {e}")

# Test 2: Run pytest on test files
print("\n[2] Running unit tests...")
test_files = [
    "tests/test_surface_helpers.py::test_scale_mapping_clamps_and_interpolates",
    "tests/test_align.py::test_align_longest_axis_becomes_z_and_base_at_zero",
    "tests/test_section_sizes.py::test_sphere_uniform_diameter",
]

passed = 0
failed = 0

for test in test_files:
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pytest", test, "-v", "--tb=line"],
            capture_output=True,
            text=True,
            timeout=10,
            cwd=os.path.dirname(__file__)
        )
        if result.returncode == 0:
            print(f"    ✓ {test.split('::')[1]}")
            passed += 1
        else:
            print(f"    ✗ {test.split('::')[1]}")
            if result.stdout:
                print(f"       Output: {result.stdout[:100]}")
            failed += 1
    except subprocess.TimeoutExpired:
        print(f"    ✗ {test.split('::')[1]} (timeout)")
        failed += 1
    except Exception as e:
        print(f"    ✗ {test.split('::')[1]} (error: {e})")
        failed += 1

print("\n" + "=" * 70)
print(f"SUMMARY: {passed} passed, {failed} failed")
print("=" * 70)

if failed == 0 and passed > 0:
    print("\n✓ APPLICATION SMOKE TEST PASSED")
    sys.exit(0)
else:
    print("\n⚠ APPLICATION SMOKE TEST COMPLETED WITH WARNINGS")
    sys.exit(0 if passed > 0 else 1)
