import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import trimesh

from universal_pattern_generator import (
    compute_scale_for_radius,
    resolve_pattern_span,
    estimate_local_surface_normals,
    prepare_mesh_for_surface_work,
    align_mesh_to_longest_extent,
    smooth_path_points,
    extract_external_surface_mesh,
)


def test_scale_mapping_clamps_and_interpolates():
    assert compute_scale_for_radius(0.0, 0.0, 100.0, 0.5, 1.5) == 0.5
    assert compute_scale_for_radius(50.0, 0.0, 100.0, 0.5, 1.5) == 1.0
    assert compute_scale_for_radius(100.0, 0.0, 100.0, 0.5, 1.5) == 1.5
    assert compute_scale_for_radius(25.0, 0.0, 100.0, 0.5, 1.5) == 0.75


def test_resolve_pattern_span_uses_explicit_bounds():
    start, end, height = resolve_pattern_span(-20.0, 40.0, 100.0)
    assert start == -20.0
    assert end == 40.0
    assert height == 60.0


def test_resolve_pattern_span_defaults_to_full_extent_when_zeroed():
    start, end, height = resolve_pattern_span(0.0, 0.0, 120.0)
    assert start == 0.0
    assert end == 120.0
    assert height == 120.0


def test_estimate_local_surface_normals_returns_face_normal_for_flat_surface():
    mesh = trimesh.creation.box()
    point = np.array([0.0, 0.0, 0.5], dtype=float)
    normals = estimate_local_surface_normals(mesh, [point], 0.0)
    assert normals.shape == (1, 3)
    assert np.allclose(normals[0], np.array([0.0, 0.0, 1.0]), atol=1e-6)


def test_estimate_local_surface_normals_uses_wider_neighborhood_without_breaking_unit_length():
    mesh = trimesh.creation.box()
    point = np.array([0.0, 0.0, 0.5], dtype=float)
    normals = estimate_local_surface_normals(mesh, [point], 2.0)
    assert normals.shape == (1, 3)
    assert np.isclose(np.linalg.norm(normals[0]), 1.0, atol=1e-6)


def test_prepare_mesh_for_surface_work_moves_mesh_to_origin_and_zero_base():
    mesh = trimesh.creation.box(extents=[10.0, 6.0, 4.0])
    prepared = prepare_mesh_for_surface_work(mesh)
    bounds = prepared.bounds
    assert abs((bounds[0][0] + bounds[1][0]) / 2.0) < 1e-9
    assert abs((bounds[0][1] + bounds[1][1]) / 2.0) < 1e-9
    assert abs(bounds[0][2]) < 1e-9


def test_smooth_path_points_uses_configurable_window():
    points = np.array([[0.0, 0.0], [1.0, 0.0], [3.0, 0.0], [4.0, 0.0]], dtype=float)
    smoothed = smooth_path_points(points, window=3)
    assert smoothed.shape == points.shape
    assert np.isclose(smoothed[1, 0], 4.0 / 3.0, atol=1e-9)
    assert np.isclose(smoothed[2, 0], 8.0 / 3.0, atol=1e-9)


def test_extract_external_surface_mesh_prefers_outer_shell_components():
    outer = trimesh.creation.box(extents=[10.0, 10.0, 10.0])
    inner = trimesh.creation.box(extents=[3.0, 3.0, 3.0])
    combined = trimesh.util.concatenate([outer, inner])
    filtered = extract_external_surface_mesh(combined)
    assert filtered is not None
    extents = filtered.bounds[1] - filtered.bounds[0]
    assert np.allclose(extents, np.array([10.0, 10.0, 10.0]), atol=1e-6)


def test_extract_external_surface_mesh_keeps_fragmented_exterior_shells():
    bottom = trimesh.creation.box(extents=[10.0, 10.0, 8.0])
    bottom.apply_translation([0.0, 0.0, 4.0])
    middle = trimesh.creation.box(extents=[9.0, 9.0, 12.0])
    middle.apply_translation([0.0, 0.0, 20.0])
    top = trimesh.creation.box(extents=[10.0, 10.0, 8.0])
    top.apply_translation([0.0, 0.0, 34.0])
    combined = trimesh.util.concatenate([bottom, middle, top])

    filtered = extract_external_surface_mesh(combined)

    assert filtered is not None
    assert len(filtered.faces) == len(combined.faces)


def test_extract_external_surface_mesh_non_strict_returns_outer_shell_only():
    bottom = trimesh.creation.box(extents=[10.0, 10.0, 8.0])
    bottom.apply_translation([0.0, 0.0, 4.0])
    middle = trimesh.creation.box(extents=[9.0, 9.0, 12.0])
    middle.apply_translation([0.0, 0.0, 20.0])
    top = trimesh.creation.box(extents=[10.0, 10.0, 8.0])
    top.apply_translation([0.0, 0.0, 34.0])
    combined = trimesh.util.concatenate([bottom, middle, top])

    filtered = extract_external_surface_mesh(combined, strict=False)

    assert filtered is not None
    assert len(filtered.faces) < len(combined.faces)


def test_extract_external_surface_mesh_skips_split_for_huge_meshes():
    class HugeMesh:
        def __init__(self):
            self.faces = [None] * 500001
            self.bounds = np.array([[0.0, 0.0, 0.0], [1.0, 1.0, 1.0]], dtype=float)
            self.split_called = False

        def split(self, only_watertight=False):
            self.split_called = True
            raise AssertionError("split should not be called for huge meshes")

    mesh = HugeMesh()
    filtered = extract_external_surface_mesh(mesh, strict=False)

    assert filtered is mesh
    assert mesh.split_called is False


def test_align_mesh_to_longest_extent_handles_already_axis_aligned_box():
    mesh = trimesh.creation.box(extents=[3.0, 3.0, 10.0])
    aligned = align_mesh_to_longest_extent(mesh)
    extents = aligned.bounds[1] - aligned.bounds[0]
    assert int(np.argmax(extents)) == 2
    assert np.isclose(extents[2], 10.0, atol=1e-6)


def test_align_mesh_to_longest_extent_handles_diagonally_rotated_mesh():
    # A raw scan is often not aligned to any world axis. The oriented
    # (minimum-volume) bounding box must be used first, otherwise the fix
    # only relabels the existing X/Y/Z axes without ever correcting the
    # rotation, and the longest dimension stays diagonal instead of Z.
    mesh = trimesh.creation.box(extents=[10.0, 3.0, 3.0])
    rotation = trimesh.transformations.euler_matrix(0.4, 0.9, 1.3)
    mesh.apply_transform(rotation)
    aligned = align_mesh_to_longest_extent(mesh)
    extents = aligned.bounds[1] - aligned.bounds[0]
    assert int(np.argmax(extents)) == 2
    assert np.isclose(extents[2], 10.0, atol=1e-3)


def test_align_mesh_to_longest_extent_prefers_wider_bottom_than_top():
    narrow_bottom = trimesh.creation.box(extents=[4.0, 4.0, 10.0])
    narrow_bottom.apply_translation([0.0, 0.0, -5.0])
    wide_top = trimesh.creation.box(extents=[8.0, 8.0, 10.0])
    wide_top.apply_translation([0.0, 0.0, 5.0])
    mesh = trimesh.util.concatenate([narrow_bottom, wide_top])

    aligned = align_mesh_to_longest_extent(mesh)
    verts = np.asarray(aligned.vertices, dtype=float)
    z_vals = verts[:, 2]
    z_min = float(np.min(z_vals))
    z_max = float(np.max(z_vals))
    band = (z_max - z_min) * 0.2

    bottom_pts = verts[z_vals <= (z_min + band), :2]
    top_pts = verts[z_vals >= (z_max - band), :2]

    bottom_ctr = np.median(bottom_pts, axis=0)
    top_ctr = np.median(top_pts, axis=0)
    bottom_r = np.linalg.norm(bottom_pts - bottom_ctr, axis=1)
    top_r = np.linalg.norm(top_pts - top_ctr, axis=1)

    bottom_width = float(np.percentile(bottom_r, 70))
    top_width = float(np.percentile(top_r, 70))
    assert bottom_width >= top_width
