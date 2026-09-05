#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
main.py - Universal Pattern Generator (punkt wejscia)
============================================
Cienkie okno glowne. Trzyma wspolny widok 3D (plotter) i konsole logu,
dzielone przez wszystkie zakladki:
  - Tab 1: Pipe Perforation (pipe_mode.PipeModeTab)
    - Tab 2: Any Model Perforation

Wydzielone z pipe_perforation_app.py w ramach Fazy 2 planu rozbudowy
(zobacz PLAN_ROZBUDOWY.md).
"""
import sys
import os
os.environ.setdefault("QT_API", "pyside6")  # Wymuszenie uzycia PySide6 dla pyvistaqt

from app_logger import get_logger
_log = get_logger(__name__)

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QHBoxLayout, QVBoxLayout,
    QSplitter, QTextEdit, QTabWidget, QLabel
)
from PySide6.QtCore import Qt
from pyvistaqt import QtInteractor

from shared_core import DARK_BG, DARK_BORDER, DARK_LOG_BG, DARK_LOG_TEXT, DARK_TEXT_DIM
from pipe_mode import PipeModeTab
from universal_pattern_generator import SurfaceModeTab
from deform_mode import DeformModeTab

sys.setswitchinterval(0.001)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Universal Pattern Generator")
        self.setMinimumSize(1400, 950)
        self.setup_ui()

    def setup_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QHBoxLayout(central)
        layout.setContentsMargins(4, 4, 4, 4)
        splitter = QSplitter(Qt.Horizontal)

        # ---- Wspolny plotter 3D (tworzony najpierw, bo Tab 1 go potrzebuje) ----
        self.plotter = QtInteractor()
        self.plotter.set_background("white")

        # ---- Lewa strona: zakladki trybow ----
        self.mode_tabs = QTabWidget()

        self.pipe_mode_tab = PipeModeTab(plotter=self.plotter, log_fn=self.log)
        self.mode_tabs.addTab(self.pipe_mode_tab, "1. Pipe Perforation")

        self.surface_mode_tab = SurfaceModeTab(plotter=self.plotter, log_fn=self.log)
        self.mode_tabs.addTab(self.surface_mode_tab, "2. Any Model Perforation")

        self.deform_mode_tab = DeformModeTab(plotter=self.plotter, log_fn=self.log)
        self.mode_tabs.addTab(self.deform_mode_tab, "3. Deformacja")
        self.mode_tabs.currentChanged.connect(self._on_mode_tab_changed)

        splitter.addWidget(self.mode_tabs)

        # ---- Prawa strona: plotter + log ----
        right_container = QWidget()
        right_container.setStyleSheet(f"background-color: {DARK_BG};")
        right_layout = QVBoxLayout(right_container)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)
        right_layout.addWidget(self.plotter, 1)
        self.log_txt = QTextEdit()
        self.log_txt.setReadOnly(True)
        self.log_txt.setStyleSheet(f"""
            QTextEdit {{
                background-color: {DARK_LOG_BG};
                color: {DARK_LOG_TEXT};
                border: 1px solid {DARK_BORDER};
                border-top: 1px solid {DARK_BORDER};
                font-family: monospace;
                font-size: 10px;
                padding: 4px;
                max-height: 100px;
                min-height: 60px;
            }}
        """)
        self.log_txt.setMaximumHeight(100)
        self.log_txt.setMinimumHeight(60)
        right_layout.addWidget(self.log_txt)
        splitter.addWidget(right_container)
        splitter.setSizes([420, 980])
        layout.addWidget(splitter)
        self._on_mode_tab_changed(self.mode_tabs.currentIndex())

    def _clear_shared_status_overlays(self):
        for actor_name in ("status_overlay", "surface_status_overlay", "surface_axis_x", "surface_axis_y", "surface_axis_z"):
            try:
                self.plotter.remove_actor(actor_name, render=False)
            except Exception:
                pass

    def _on_mode_tab_changed(self, index):
        if hasattr(self, "deform_mode_tab") and index != 2:
            try:
                self.deform_mode_tab.on_tab_deactivated()
            except Exception:
                pass

        try:
            self.plotter.clear()
        except Exception:
            pass
        self._clear_shared_status_overlays()
        if index == 0:
            try:
                self.pipe_mode_tab.update_plotter(reset_cam=False)
            except Exception:
                self.pipe_mode_tab.update_status()
        elif index == 1:
            try:
                self.surface_mode_tab._refresh_mesh_preview()
            except Exception:
                self.surface_mode_tab.update_status()
        elif index == 2:
            try:
                self.deform_mode_tab.on_tab_activated()
            except Exception:
                pass
        try:
            self.plotter.render()
        except Exception:
            pass

    def log(self, t):
        _log.info(t)
        self.log_txt.append(t)
        scrollbar = self.log_txt.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())


if __name__ == "__main__":
    _log.info("Uruchamianie QApplication")
    app = QApplication(sys.argv)
    w = MainWindow()
    w.show()
    _log.info("MainWindow gotowe, wchodzę w pętlę zdarzeń")
    exit_code = app.exec()
    _log.info("Aplikacja zakończona (kod: %d)", exit_code)
    sys.exit(exit_code)
