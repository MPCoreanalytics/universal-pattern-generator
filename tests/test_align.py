# -*- coding: utf-8 -*-
"""Testy auto-wyrównania align_mesh (zakładka 3. Deformacja)."""

import numpy as np
import trimesh

from core.deform import align_mesh


def _extents(mesh) -> np.ndarray:
    bounds = np.asarray(mesh.bounds, dtype=float)
    return bounds[1] - bounds[0]


def test_align_longest_axis_becomes_z_and_base_at_zero():
    # prostopadłościan 10 x 30 x 80 -> najdłuższa oś (Z=80) po wyrównaniu
    mesh = trimesh.creation.box(extents=(10.0, 30.0, 80.0))
    # obrót, żeby najdłuższa oś nie była Z na starcie
    mesh.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [1.0, 0.0, 0.0]))
    aligned = align_mesh(mesh)
    ext = _extents(aligned)
    assert ext[2] == max(ext)
    assert abs(ext[2] - 80.0) < 1e-6
    # podstawa na Z=0
    assert abs(float(aligned.bounds[0][2])) < 1e-6
    # X/Y wycentrowane
    center_xy = (aligned.bounds[0][:2] + aligned.bounds[1][:2]) / 2.0
    assert np.allclose(center_xy, [0.0, 0.0], atol=1e-6)


def test_align_wider_end_goes_to_base():
    # stożek: szerszy koniec (podstawa) powinien trafić na Z=0
    mesh = trimesh.creation.cone(radius=20.0, height=60.0, sections=64)
    # obrót do góry nogami — szerszy koniec na górze
    mesh.apply_transform(trimesh.transformations.rotation_matrix(np.pi, [1.0, 0.0, 0.0]))
    aligned = align_mesh(mesh)
    bounds = np.asarray(aligned.bounds, dtype=float)
    assert abs(float(bounds[0][2])) < 1e-6
    z = np.asarray(aligned.vertices)[:, 2]
    z_lo, z_hi = float(z.min()), float(z.max())
    span = z_hi - z_lo
    bottom = z <= z_lo + 0.05 * span
    top = z >= z_hi - 0.05 * span
    verts = np.asarray(aligned.vertices)
    r_bottom = float(np.max(verts[bottom][:, 0] ** 2 + verts[bottom][:, 1] ** 2))
    r_top = float(np.max(verts[top][:, 0] ** 2 + verts[top][:, 1] ** 2))
    assert r_bottom > r_top


def test_align_dominant_plane_faces_x():
    # płaski pręt 100 x 10 x 4: najdłuższa oś -> Z, duża ściana -> normalna +X
    mesh = trimesh.creation.box(extents=(100.0, 10.0, 4.0))
    aligned = align_mesh(mesh)
    ext = _extents(aligned)
    assert abs(ext[2] - 100.0) < 1e-6
    # po obrocie wokół Z krótszy wymiar poziomy powinien być przy X (normalna +X)
    assert ext[0] <= ext[1] + 1e-9
    assert abs(float(aligned.bounds[0][2])) < 1e-6


def test_align_returns_copy_for_degenerate():
    mesh = trimesh.Trimesh(vertices=[[0, 0, 0], [1, 0, 0]], faces=[[0, 0, 0]], process=False)
    aligned = align_mesh(mesh)
    assert aligned is not mesh
    assert len(aligned.vertices) == 2
