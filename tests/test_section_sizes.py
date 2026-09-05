# -*- coding: utf-8 -*-
"""Testy pomiaru rozmiarów sekcji section_diameters (zakładka 3. Deformacja)."""

import numpy as np
import trimesh

from core.deform import NUM_POINTS, section_diameters


def test_sphere_uniform_diameter():
    mesh = trimesh.creation.icosphere(subdivisions=3, radius=10.0)
    sizes = section_diameters(mesh, "Z", NUM_POINTS)
    assert len(sizes) == NUM_POINTS
    assert all(s > 0.0 for s in sizes)
    # najszerszy sektor (równik) ≈ średnica 20 mm
    assert 19.0 <= max(sizes) <= 20.5


def test_scaled_sphere_cross_section_along_x():
    mesh = trimesh.creation.icosphere(subdivisions=3, radius=10.0)
    mesh.apply_scale([1.0, 1.0, 2.0])  # elipsoida: przekrój YZ to elipsa 20 x 40
    sizes = section_diameters(mesh, "X", NUM_POINTS)
    assert 38.5 <= max(sizes) <= 40.5
    # wzdłuż Z przekrój XY pozostaje kołem Ø 20
    sizes_z = section_diameters(mesh, "Z", NUM_POINTS)
    assert 19.0 <= max(sizes_z) <= 20.5


def test_cone_diameter_decreases_towards_tip():
    mesh = trimesh.creation.cone(radius=20.0, height=60.0, sections=64)
    mesh = mesh.subdivide().subdivide()  # gęstsze wierzchołki wzdłuż wysokości
    sizes = section_diameters(mesh, "Z", NUM_POINTS)
    assert sizes[0] > 30.0          # podstawa Ø 40
    assert sizes[0] > sizes[-2]     # zwężenie ku górze


def test_empty_mesh_returns_zeros():
    mesh = trimesh.Trimesh(vertices=np.zeros((0, 3)), faces=np.zeros((0, 3), dtype=int), process=False)
    assert section_diameters(mesh, "Z", 5) == [0.0] * 5
