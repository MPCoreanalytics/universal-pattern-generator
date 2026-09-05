"""Test: pusta w srodku bryla (rura) po Boolean partiami NIE moze miec
wewnetrznych dekel na plaszczyznach ciecia segmentow.

Regresja dla: "finalny mesh jest podzielony na sekcje i tam gdzie jest
podzielenie tworzy dekle wewnatrz - nawet jak oryginalna bryla byla pusta
w srodku".
"""
import numpy as np
import trimesh

from universal_pattern_generator import (
    apply_stamps_batched,
    _segment_mesh_for_boolean,
    _remove_segment_cap_faces,
)


def _make_hollow_pipe(outer_r=20.0, inner_r=16.0, height=200.0, sections=64):
    """Pusta rura: zewnetrzny walec minus wewnetrzny walec."""
    outer = trimesh.creation.cylinder(radius=outer_r, height=height, sections=sections)
    inner = trimesh.creation.cylinder(radius=inner_r, height=height + 10.0, sections=sections)
    pipe = trimesh.boolean.difference([outer, inner], engine="manifold", check_volume=False)
    assert pipe is not None and len(pipe.vertices) > 0
    return pipe


def _wall_ray_hits(mesh, radius=18.0, angle_deg=15.0):
    """Liczba scian przecietych promieniem wzdluz osi przez SCIANKE rury
    (r=18, miedzy r_wewn=16 a r_zewn=20). Dekiel pierscieniowy z plaszczyzny
    ciecia lezy wlasnie w materiale scianki -> promien go przecina.
    Czysta rura -> 2 (legitne denka na koncach rury, z=-100 i z=+100).
    Kazda granica segmentow doklada kolejne trafienia (dekle z obu stron
    granicy, bo cutter-y maja zakladke SEGMENT_OVERLAP).
    Kat 15 stopni omija stemple testowe (rozstaw co 30 stopni)."""
    a = np.radians(angle_deg)
    ray_o = np.array([[radius * np.cos(a), radius * np.sin(a), -150.0]])
    ray_d = np.array([[0.0, 0.0, 1.0]])
    locs, _, _ = mesh.ray.intersects_location(ray_o, ray_d, multiple_hits=True)
    return len(locs)


def test_segmentation_leaves_no_internal_caps():
    pipe = _make_hollow_pipe()
    assert _wall_ray_hits(pipe) == 2, "rura testowa: tylko 2 legitne denka na koncach"

    # stemple: 60 waleczkow rozlozonych po spirali na powierzchni
    stamps = []
    height = 200.0
    for i in range(60):
        z = -height / 2 + 10.0 + (height - 20.0) * i / 59.0
        ang = 2.0 * np.pi * (i % 12) / 12.0
        r = 20.0
        stamp = trimesh.creation.cylinder(radius=1.5, height=6.0, sections=12)
        stamp.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [0, 1, 0]))
        stamp.apply_transform(trimesh.transformations.rotation_matrix(ang, [0, 0, 1]))
        stamp.apply_translation([r * np.cos(ang), r * np.sin(ang), z])
        stamps.append(stamp)

    result, applied, errors = apply_stamps_batched(pipe, stamps, union_mode=False)
    assert result is not None and len(result.vertices) > 0
    assert applied > 0

    # KLUCZOWE: scianka rury nie moze miec wewnetrznych dekel z ciec
    # (zostaja tylko 2 legitne denka koncowe, jak w oryginale)
    assert _wall_ray_hits(result) == 2, (
        "Po Boolean w sciance pustej rury pojawily sie wewnetrzne dekle "
        "(scianki z plaszczyzn ciecia segmentow)."
    )


def test_cap_removal_on_raw_concat():
    """Bezposredni test funkcji czyszczacej na surowym sklejeniu segmentow."""
    pipe = _make_hollow_pipe()
    n_seg = 8
    segs = _segment_mesh_for_boolean(pipe, n_seg)
    assert len(segs) == n_seg

    joined = trimesh.util.concatenate(segs)
    joined.merge_vertices(merge_tex=True, merge_norm=True)
    trimesh.repair.fix_normals(joined)

    # surowe sklejenie zawiera dekle -> promien przez scianke przecina scianki
    hits_before = _wall_ray_hits(joined)
    assert hits_before > 2, "surowe sklejenie segmentow powinno miec wewnetrzne dekle"

    cleaned, removed = _remove_segment_cap_faces(joined, pipe, n_seg, axis=2)
    assert removed > 0, "funkcja powinna wykryc i usunac wewnetrzne dekle"
    assert _wall_ray_hits(cleaned) == 2, "po czyszczeniu zostaja tylko denka koncowe"
