# -*- coding: utf-8 -*-
"""Zakładka 3: Deformacja — equalizer 3D i podgląd siatki."""

from __future__ import annotations

import json
import os

import numpy as np
import pyvista as pv
import trimesh
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QFileDialog, QMessageBox, QWidget, QVBoxLayout

from core.deform import NUM_POINTS, align_mesh, deform_mesh, identity_profiles, section_diameters, stretch_field
from gui.panels.deform_panel import DeformPanel
from shared_core import ComputeWorker, DARK_ACCENT_BLUE, DARK_BG, DARK_PANEL, DARK_TEXT


class DeformModeTab(QWidget):
    DEBOUNCE_MS = 120
    MAX_DEFORM_FACES = 750_000

    def __init__(self, plotter, log_fn, parent=None):
        super().__init__(parent)
        self.plotter = plotter
        self.log_fn = log_fn or (lambda *args, **kwargs: None)
        self._deform_source = None
        self._deform_result = None
        self._source_path = None
        self._active_worker = None
        self._pending_profiles = None
        self._setup_timer()
        self.panel = DeformPanel()
        self.panel.deformationChanged.connect(self._on_deformation_changed)
        self.panel.deformationFinished.connect(self._on_deformation_finished)
        self.panel.viewChanged.connect(self._on_view_changed)
        self.panel.requestOpen.connect(self._on_open_file)
        self.panel.requestAlign.connect(self._on_align)
        self.panel.requestExport.connect(self._on_export)
        self.panel.resetRequested.connect(self._on_reset)
        self.panel.requestSaveParams.connect(self._on_save_params)
        self.panel.requestLoadParams.connect(self._on_load_params)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.panel)

    def _setup_timer(self) -> None:
        self._debounce_timer = QTimer(self)
        self._debounce_timer.setSingleShot(True)
        self._debounce_timer.setInterval(self.DEBOUNCE_MS)
        self._debounce_timer.timeout.connect(self._schedule_preview)

    def on_tab_activated(self) -> None:
        self.log_fn("Tab 3 Deformacja aktywowany")
        if self._deform_source is not None:
            self._schedule_preview()
        else:
            self._clear_scene()

    def on_tab_deactivated(self) -> None:
        self._clear_scene()

    def _on_deformation_changed(self) -> None:
        self._debounce_timer.start(self.DEBOUNCE_MS)

    def _on_deformation_finished(self) -> None:
        self._schedule_preview()

    def _on_view_changed(self) -> None:
        if self._deform_source is not None:
            mesh = self._deform_result if self._deform_result is not None else self._deform_source
            self._render_mesh(mesh, self.panel.profiles())

    def _schedule_preview(self) -> None:
        if self._deform_source is None:
            self._clear_scene()
            return
        profiles = self.panel.profiles()
        if all(np.allclose(np.asarray(v), np.asarray(identity_profiles()[axis])) for axis, v in profiles.items()):
            if self._active_worker is not None and self._active_worker.isRunning():
                # Unieważnij wynik starego, kosztownego obliczenia bez przerywania
                # QThread. Po jego zakończeniu pokażemy model źródłowy.
                self._pending_profiles = identity_profiles()
                return
            self._pending_profiles = None
            self._deform_result = self._deform_source
            self._render_mesh(self._deform_source, profiles)
            return
        self._run_deform_worker(profiles)

    def _run_deform_worker(self, profiles: dict[str, list[float]]) -> None:
        if self._active_worker is not None and self._active_worker.isRunning():
            # Nie przerywamy QThread w trakcie kopiowania milionów wierzchołków.
            # Zapamiętujemy wyłącznie najnowszy profil i wykonamy go po zakończeniu.
            self._pending_profiles = profiles
            return
        self._pending_profiles = None
        taper_axis = self.panel.taper_axis_name() if self.panel.taper_enabled() else None
        self._active_worker = ComputeWorker(deform_mesh, self._deform_source, profiles, taper_axis)
        self._active_worker.finished_ok.connect(self._on_compute_done)
        self._active_worker.finished_err.connect(self._on_compute_error)
        self._active_worker.start()

    def _on_compute_done(self, result) -> None:
        if self.sender() is not self._active_worker:
            return
        worker = self._active_worker
        self._active_worker = None
        self._deform_result = result
        if self._pending_profiles is not None:
            pending_profiles = self._pending_profiles
            self._pending_profiles = None
            if all(np.allclose(np.asarray(v), np.asarray(identity_profiles()[axis])) for axis, v in pending_profiles.items()):
                self._deform_result = self._deform_source
                self._render_mesh(self._deform_source, pending_profiles)
            else:
                self._run_deform_worker(pending_profiles)
        else:
            self._render_mesh(result, self.panel.profiles())
        worker.deleteLater()

    def _on_compute_error(self, message: str) -> None:
        if self.sender() is not self._active_worker:
            return
        self._active_worker = None
        pending_profiles = self._pending_profiles
        self._pending_profiles = None
        self.log_fn(f"[Deformacja] błąd obliczeń: {message}")
        QMessageBox.warning(self, "Błąd deformacji", message[:500])
        if pending_profiles is not None:
            self._run_deform_worker(pending_profiles)

    def _clear_scene(self) -> None:
        for actor_name in [
            "deform_mesh", "deform_stats", "deform_axis_x", "deform_axis_y", "deform_axis_z",
            *[f"deform_grid_{axis}_{index}" for axis in ("x", "y", "z") for index in range(NUM_POINTS)],
        ]:
            try:
                self.plotter.remove_actor(actor_name, render=False)
            except Exception:
                pass
        try:
            self.plotter.remove_scalar_bar("stretch", render=False)
        except Exception:
            pass
        try:
            self.plotter.remove_axes()
        except Exception:
            pass
        try:
            self.plotter.render()
        except Exception:
            pass

    def _render_mesh(self, mesh, profiles=None) -> None:
        self._clear_scene()
        if mesh is None:
            return
        if self.panel.axes_enabled():
            try:
                self.plotter.add_axes(interactive=False, line_width=2, labels_off=False)
            except Exception:
                pass
            self._show_origin_axes(mesh)
        profiles = profiles or self.panel.profiles()
        poly = pv.wrap(mesh)
        color = DARK_ACCENT_BLUE
        if self.panel.heatmap_enabled():
            scalars = stretch_field(mesh, profiles)
            clim = [float(np.min(scalars)), float(np.max(scalars))]
            if np.isclose(clim[0], clim[1]):
                clim = [clim[0] - 0.01, clim[1] + 0.01]
            self.plotter.add_mesh(
                poly,
                scalars=scalars,
                cmap="coolwarm",
                clim=clim,
                show_edges=self.panel.edges_enabled(),
                edge_color="#364152",
                line_width=0.35,
                scalar_bar_args={"title": "Stretch", "position_x": 0.88, "position_y": 0.1},
                name="deform_mesh",
            )
            self.plotter.add_scalar_bar("Stretch", title_font_size=12, label_font_size=10, color=DARK_TEXT, position_x=0.88, position_y=0.1)
        else:
            self.plotter.add_mesh(
                poly,
                color=color,
                opacity=0.95,
                smooth_shading=not self.panel.edges_enabled(),
                show_edges=self.panel.edges_enabled(),
                edge_color="#364152",
                line_width=0.35,
                name="deform_mesh",
            )
        if self.panel.sector_grid_enabled():
            self._show_sector_grid(mesh)
        self._show_stats(mesh)
        self.plotter.render()

    def _show_sector_grid(self, mesh) -> None:
        bounds = np.asarray(mesh.bounds, dtype=float)
        axis_colors = ("#ef5350", "#66bb6a", "#42a5f5")
        for axis_idx, (axis_name, color) in enumerate(zip(("x", "y", "z"), axis_colors)):
            lo, hi = bounds[:, axis_idx]
            if hi - lo < 1e-9:
                continue
            edges = np.linspace(lo, hi, NUM_POINTS + 1)
            for index, (start, end) in enumerate(zip(edges[:-1], edges[1:])):
                box_bounds = bounds.copy()
                box_bounds[0, axis_idx] = start
                box_bounds[1, axis_idx] = end
                try:
                    self.plotter.add_mesh(
                        pv.Box(bounds=box_bounds.ravel(order="F")),
                        color=color,
                        opacity=0.12,
                        show_edges=True,
                        edge_color=color,
                        line_width=1.0,
                        name=f"deform_grid_{axis_name}_{index}",
                    )
                except Exception:
                    pass

    def _show_origin_axes(self, mesh) -> None:
        bounds = np.asarray(mesh.bounds, dtype=float)
        length = max(float(np.max(bounds[1] - bounds[0])) * 0.22, 10.0)
        origin = np.zeros(3, dtype=float)
        for axis_idx, (color, name) in enumerate(
            (("red", "deform_axis_x"), ("green", "deform_axis_y"), ("blue", "deform_axis_z"))
        ):
            end = origin.copy()
            end[axis_idx] += length
            try:
                self.plotter.add_mesh(
                    pv.Line(origin, end), color=color, line_width=4, name=name,
                )
            except Exception:
                pass

    def _show_stats(self, mesh) -> None:
        if mesh is None:
            return
        bbox = mesh.bounds
        extents = bbox[1] - bbox[0]
        volume = float(mesh.volume) if hasattr(mesh, "is_watertight") and mesh.is_watertight else 0.0
        text = (
            f"Verts: {len(mesh.vertices):,}\n"
            f"Faces: {len(mesh.faces):,}\n"
            f"Extents: {extents[0]:.1f} x {extents[1]:.1f} x {extents[2]:.1f} mm\n"
            f"Volume: {volume:.1f} mm^3"
        )
        try:
            self.plotter.add_text(text, position="upper_left", font_size=12, color=DARK_TEXT, name="deform_stats")
        except Exception:
            pass

    def _on_open_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Wczytaj model STL", "", "STL (*.stl)")
        if not path:
            return
        try:
            mesh = trimesh.load(path, force='scene')
            if isinstance(mesh, trimesh.Scene):
                mesh = mesh.dump(concatenate=True)
            if mesh is None:
                raise ValueError("Pusty model")
            mesh = self._ask_and_reduce_large_mesh(mesh)
            if self.panel.align_auto_enabled():
                mesh = align_mesh(mesh)
                self.log_fn("[Deformacja] auto-wyrównanie: najdłuższa oś → Z, podstawa na Z=0")
            self._deform_source = mesh
            self._source_path = path
            self.panel.set_file_label(os.path.basename(path))
            self.panel.reset_all(emit=False)
            self.panel.set_can_export(True)
            self.log_fn(f"[Deformacja] wczytano model: {path}")
            self._update_section_sizes()
            self._schedule_preview()
        except Exception as exc:
            self.log_fn(f"[Deformacja] błąd wczytania: {exc}")
            QMessageBox.warning(self, "Błąd wczytania", str(exc))

    def _on_export(self) -> None:
        if self._deform_result is None:
            self._deform_result = self._deform_source
        if self._deform_result is None:
            QMessageBox.warning(self, "Brak danych", "Najpierw wczytaj model lub wygeneruj podgląd deformacji.")
            return
        default_name = self._make_default_export_name()
        save_path, _ = QFileDialog.getSaveFileName(self, "Eksportuj STL", default_name, "STL (*.stl)")
        if not save_path:
            return
        try:
            self._deform_result.export(save_path)
            self.log_fn(f"[Deformacja] eksport do: {save_path}")
        except Exception as exc:
            self.log_fn(f"[Deformacja] błąd eksportu: {exc}")
            QMessageBox.warning(self, "Błąd eksportu", str(exc))

    def _on_align(self) -> None:
        if self._deform_source is None:
            QMessageBox.information(self, "Brak modelu", "Najpierw wczytaj model STL.")
            return
        try:
            self._deform_source = align_mesh(self._deform_source)
            self._deform_result = None
            self.log_fn("[Deformacja] wyrównano model: najdłuższa oś → Z, podstawa na Z=0")
            self._update_section_sizes()
            self._schedule_preview()
        except Exception as exc:
            self.log_fn(f"[Deformacja] błąd wyrównania: {exc}")
            QMessageBox.warning(self, "Błąd wyrównania", str(exc))

    def _update_section_sizes(self) -> None:
        if self._deform_source is None:
            self.panel.set_section_sizes(None)
            return
        try:
            sizes = {ax: section_diameters(self._deform_source, ax, NUM_POINTS) for ax in ("X", "Y", "Z")}
        except Exception as exc:
            self.log_fn(f"[Deformacja] nie udało się obliczyć rozmiarów sekcji: {exc}")
            self.panel.set_section_sizes(None)
            return
        self.panel.set_section_sizes(sizes)

    def _make_default_export_name(self) -> str:
        if not self._source_path:
            return "deformed_model.stl"
        base_name, ext = os.path.splitext(os.path.basename(self._source_path))
        return f"{base_name}_deformed{ext or '.stl'}"

    def _on_reset(self) -> None:
        self.panel.reset_all(emit=True)

    def _ask_and_reduce_large_mesh(self, mesh):
        face_count = len(mesh.faces)
        if face_count <= 250_000:
            return mesh
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Duży model")
        dialog.setText(f"Model ma {face_count:,} trójkątów. Czy zmniejszyć go przed pracą?")
        dialog.setInformativeText("Redukcja przyspieszy podgląd i deformację, ale zmniejszy szczegółowość siatki.")
        button_25 = dialog.addButton("Zmniejsz o 25%", QMessageBox.AcceptRole)
        button_50 = dialog.addButton("Zmniejsz o 50%", QMessageBox.DestructiveRole)
        button_keep = dialog.addButton("Pozostaw bez zmian", QMessageBox.RejectRole)
        dialog.exec()
        clicked = dialog.clickedButton()
        if clicked is None or clicked is button_keep:
            return mesh
        reduction = 0.25 if clicked is button_25 else 0.50
        target_faces = max(10_000, min(
            int(face_count * (1.0 - reduction)),
            self.MAX_DEFORM_FACES,
        ))
        try:
            reduced = mesh.simplify_quadric_decimation(face_count=target_faces)
            if reduced is not None and len(reduced.faces) < face_count:
                self.log_fn(f"[Deformacja] zredukowano siatkę: {face_count:,} -> {len(reduced.faces):,} trójkątów")
                return reduced
        except Exception as exc:
            self.log_fn(f"[Deformacja] redukcja siatki nieudana: {exc}")
            QMessageBox.warning(self, "Redukcja niedostępna", f"Nie udało się zmniejszyć modelu:\n{exc}")
        return mesh

    def _on_save_params(self) -> None:
        payload = self.panel.to_dict()
        save_path, _ = QFileDialog.getSaveFileName(self, "Zapisz parametry deformacji", "deform_params.json", "JSON (*.json)")
        if not save_path:
            return
        try:
            with open(save_path, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2)
            self.log_fn(f"[Deformacja] zapis parametrów: {save_path}")
        except Exception as exc:
            QMessageBox.warning(self, "Błąd zapisu", str(exc))

    def _on_load_params(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Wczytaj parametry deformacji", "", "JSON (*.json)")
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            self.panel.from_dict(data)
            self.log_fn(f"[Deformacja] wczytano parametry: {path}")
            self._schedule_preview()
        except Exception as exc:
            QMessageBox.warning(self, "Błąd odczytu", str(exc))


__all__ = ["DeformModeTab"]
