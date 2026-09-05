# -*- coding: utf-8 -*-
"""Panel zakładki 3. Deformacja."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QCheckBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from gui.equalizer import AxisEqualizer
from shared_core import DARK_ACCENT_BLUE, DARK_ACCENT_GREEN, DARK_ACCENT_ORANGE, DARK_BG, DARK_BORDER, DARK_CARD, DARK_INPUT_BG, DARK_PANEL, DARK_TEXT, DARK_TEXT_DIM


class DeformPanel(QGroupBox):
    deformationChanged = Signal()
    deformationFinished = Signal()
    requestOpen = Signal()
    requestAlign = Signal()
    requestExport = Signal()
    resetRequested = Signal()
    requestSaveParams = Signal()
    requestLoadParams = Signal()
    viewChanged = Signal()

    def __init__(self, parent=None):
        super().__init__("3. Deformacja", parent)
        self.setStyleSheet(
            f"QGroupBox {{ background-color: {DARK_PANEL}; color: {DARK_TEXT}; border: 1px solid {DARK_BORDER}; border-radius: 8px; margin-top: 12px; }}"
            f"QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; color: {DARK_TEXT}; }}"
        )
        self._lock_state = False
        self._heatmap_enabled = False

        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(10, 14, 10, 10)
        self.main_layout.setSpacing(10)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet(f"QScrollArea {{ background: {DARK_PANEL}; border: none; }}")
        self.main_layout.addWidget(self.scroll)

        self.content = QWidget()
        self.content.setStyleSheet(f"background-color: {DARK_PANEL};")
        self.content_layout = QVBoxLayout(self.content)
        self.content_layout.setContentsMargins(0, 0, 0, 0)
        self.content_layout.setSpacing(10)
        self.scroll.setWidget(self.content)

        self.file_row = QHBoxLayout()
        self.file_row.setSpacing(8)
        self.open_btn = QPushButton("Wczytaj plik STL")
        self.open_btn.setStyleSheet(
            f"QPushButton {{ background-color: {DARK_ACCENT_BLUE}; color: {DARK_BG}; border: none; border-radius: 6px; padding: 8px 12px; font-weight: bold; }}"
            f"QPushButton:hover {{ background-color: #7cb9ff; }}"
        )
        self.open_btn.clicked.connect(self.requestOpen.emit)
        self.file_label = QLabel("Brak pliku")
        self.file_label.setStyleSheet(f"color: {DARK_TEXT_DIM}; font-size: 10px;")
        self.file_row.addWidget(self.open_btn)
        self.file_row.addWidget(self.file_label, 1)
        self.content_layout.addLayout(self.file_row)

        align_row = QHBoxLayout()
        align_row.setSpacing(8)
        self.btn_align = QPushButton("Wyrównaj oś → Z")
        self.btn_align.setToolTip(
            "Najdłuższa oś modelu staje się osią Z, szersza podstawa trafia do Z=0,\n"
            "a duża płaszczyzna boczna (jeśli jest) ustawia się prostopadle do osi X."
        )
        self.btn_align.setStyleSheet(
            f"QPushButton {{ background-color: {DARK_CARD}; color: {DARK_TEXT}; border: 1px solid {DARK_BORDER}; border-radius: 6px; padding: 6px 10px; }}"
            f"QPushButton:hover {{ border-color: {DARK_ACCENT_BLUE}; }}"
        )
        self.btn_align.clicked.connect(self.requestAlign.emit)
        self.chk_align_auto = QCheckBox("Auto przy wczytaniu")
        self.chk_align_auto.setStyleSheet(f"color: {DARK_TEXT};")
        align_row.addWidget(self.btn_align)
        align_row.addWidget(self.chk_align_auto)
        align_row.addStretch()
        self.content_layout.addLayout(align_row)

        self.axis_x = AxisEqualizer("X")
        self.axis_y = AxisEqualizer("Y")
        self.axis_z = AxisEqualizer("Z")
        self.axes = {"X": self.axis_x, "Y": self.axis_y, "Z": self.axis_z}

        for axis_name, axis in self.axes.items():
            axis.valueChanged.connect(lambda idx, pct, name=axis_name: self._on_axis_changed(name, idx, pct))
            axis.editFinished.connect(self.deformationFinished.emit)
            self.content_layout.addWidget(axis)

        self.chk_lock = QCheckBox("Połącz osie")
        self.chk_lock.setStyleSheet(f"color: {DARK_TEXT};")
        self.chk_lock.toggled.connect(self._on_lock_toggled)
        self.content_layout.addWidget(self.chk_lock)

        self.chk_heatmap = QCheckBox("Mapa naprężeń")
        self.chk_heatmap.setStyleSheet(f"color: {DARK_TEXT};")
        self.chk_heatmap.toggled.connect(self._on_heatmap_toggled)
        self.content_layout.addWidget(self.chk_heatmap)

        self.chk_edges = QCheckBox("Krawędzie siatki trójkątów")
        self.chk_edges.setStyleSheet(f"color: {DARK_TEXT};")
        self.chk_edges.toggled.connect(self.viewChanged.emit)
        self.content_layout.addWidget(self.chk_edges)

        self.chk_axes = QCheckBox("Pokaż osie X / Y / Z")
        self.chk_axes.setChecked(True)
        self.chk_axes.setStyleSheet(f"color: {DARK_TEXT};")
        self.chk_axes.toggled.connect(self.viewChanged.emit)
        self.content_layout.addWidget(self.chk_axes)

        self.chk_sector_grid = QCheckBox("Pokaż siatkę sektorów XYZ")
        self.chk_sector_grid.setStyleSheet(f"color: {DARK_TEXT};")
        self.chk_sector_grid.toggled.connect(self.viewChanged.emit)
        self.content_layout.addWidget(self.chk_sector_grid)

        taper_row = QHBoxLayout()
        self.chk_taper = QCheckBox("Tryb stożka")
        self.chk_taper.setStyleSheet(f"color: {DARK_TEXT};")
        self.chk_taper.toggled.connect(self.deformationChanged.emit)
        self.taper_axis = QComboBox()
        self.taper_axis.addItems(["Oś X", "Oś Y", "Oś Z"])
        self.taper_axis.currentIndexChanged.connect(self.deformationChanged.emit)
        taper_row.addWidget(self.chk_taper)
        taper_row.addWidget(self.taper_axis)
        self.content_layout.addLayout(taper_row)

        action_row = QHBoxLayout()
        action_row.setSpacing(8)
        self.btn_export = QPushButton("Eksport STL")
        self.btn_export.setEnabled(False)
        self.btn_export.clicked.connect(self.requestExport.emit)
        self.btn_export.setStyleSheet(
            f"QPushButton {{ background-color: {DARK_ACCENT_GREEN}; color: {DARK_BG}; border: none; border-radius: 6px; padding: 8px 12px; font-weight: bold; }}"
            f"QPushButton:disabled {{ background-color: {DARK_INPUT_BG}; color: {DARK_TEXT_DIM}; }}"
        )
        self.btn_save = QPushButton("Zapisz parametry")
        self.btn_save.clicked.connect(self.requestSaveParams.emit)
        self.btn_save.setStyleSheet(
            f"QPushButton {{ background-color: {DARK_CARD}; color: {DARK_TEXT}; border: 1px solid {DARK_BORDER}; border-radius: 6px; padding: 8px 10px; }}"
        )
        self.btn_load = QPushButton("Wczytaj parametry")
        self.btn_load.clicked.connect(self.requestLoadParams.emit)
        self.btn_load.setStyleSheet(
            f"QPushButton {{ background-color: {DARK_CARD}; color: {DARK_TEXT}; border: 1px solid {DARK_BORDER}; border-radius: 6px; padding: 8px 10px; }}"
        )
        self.btn_reset = QPushButton("Domyślne / Reset")
        self.btn_reset.clicked.connect(self._on_reset_clicked)
        self.btn_reset.setStyleSheet(
            f"QPushButton {{ background-color: {DARK_ACCENT_ORANGE}; color: {DARK_BG}; border: none; border-radius: 6px; padding: 8px 10px; font-weight: bold; }}"
        )
        action_row.addWidget(self.btn_export)
        action_row.addWidget(self.btn_save)
        action_row.addWidget(self.btn_load)
        action_row.addWidget(self.btn_reset)
        self.content_layout.addLayout(action_row)

        self.content_layout.addStretch()
        self.setMinimumWidth(300)

    def _on_lock_toggled(self, checked: bool) -> None:
        self._lock_state = checked

    def _on_heatmap_toggled(self, checked: bool) -> None:
        self._heatmap_enabled = checked
        self.deformationChanged.emit()

    def _on_reset_clicked(self) -> None:
        self.resetRequested.emit()

    def _on_axis_changed(self, axis_name: str, idx: int, pct: int) -> None:
        if self._lock_state:
            for other_name, axis in self.axes.items():
                if other_name == axis_name:
                    continue
                values = axis.percentages()
                values[idx] = pct
                axis.set_percentages(values, emit=False)
        self.deformationChanged.emit()

    def profiles(self) -> dict[str, list[float]]:
        return {name: axis.profile() for name, axis in self.axes.items()}

    def is_locked(self) -> bool:
        return bool(self._lock_state)

    def heatmap_enabled(self) -> bool:
        return bool(self._heatmap_enabled)

    def edges_enabled(self) -> bool:
        return self.chk_edges.isChecked()

    def axes_enabled(self) -> bool:
        return self.chk_axes.isChecked()

    def sector_grid_enabled(self) -> bool:
        return self.chk_sector_grid.isChecked()

    def taper_enabled(self) -> bool:
        return self.chk_taper.isChecked()

    def taper_axis_name(self) -> str:
        return ("X", "Y", "Z")[self.taper_axis.currentIndex()]

    def align_auto_enabled(self) -> bool:
        return self.chk_align_auto.isChecked()

    def set_can_export(self, enabled: bool) -> None:
        self.btn_export.setEnabled(bool(enabled))

    def reset_all(self, emit: bool = True) -> None:
        for axis in self.axes.values():
            axis.reset(emit=False)
        self.chk_taper.setChecked(False)
        self.taper_axis.setCurrentIndex(2)
        if emit:
            self.deformationChanged.emit()

    def to_dict(self) -> dict:
        return {
            "profiles": {name: axis.percentages() for name, axis in self.axes.items()},
            "locked": self._lock_state,
            "heatmap": self._heatmap_enabled,
            "edges": self.edges_enabled(),
            "axes": self.axes_enabled(),
            "sector_grid": self.sector_grid_enabled(),
            "taper": self.taper_enabled(),
            "taper_axis": self.taper_axis_name(),
            "align_auto": self.align_auto_enabled(),
        }

    def from_dict(self, payload: dict) -> None:
        profiles = payload.get("profiles", {}) if isinstance(payload, dict) else {}
        for name, axis in self.axes.items():
            values = profiles.get(name, [100] * axis.n_bars)
            axis.set_percentages(values, emit=False)
        self._lock_state = bool(payload.get("locked", False))
        self.chk_lock.setChecked(self._lock_state)
        self._heatmap_enabled = bool(payload.get("heatmap", False))
        self.chk_heatmap.setChecked(self._heatmap_enabled)
        self.chk_edges.setChecked(bool(payload.get("edges", False)))
        self.chk_axes.setChecked(bool(payload.get("axes", True)))
        self.chk_sector_grid.setChecked(bool(payload.get("sector_grid", False)))
        self.chk_taper.setChecked(bool(payload.get("taper", False)))
        axis_name = payload.get("taper_axis", "Z")
        self.taper_axis.setCurrentIndex(("X", "Y", "Z").index(axis_name) if axis_name in ("X", "Y", "Z") else 2)
        self.chk_align_auto.setChecked(bool(payload.get("align_auto", False)))
        self.deformationChanged.emit()

    def set_file_label(self, text: str) -> None:
        self.file_label.setText(text)

    def set_section_sizes(self, sizes: dict[str, list[float]] | None) -> None:
        """Przekazuje rozmiary przekrojów (mm) do equalizerów osi."""
        sizes = sizes or {}
        for name, axis in self.axes.items():
            axis.set_section_sizes(sizes.get(name))


__all__ = ["DeformPanel"]
