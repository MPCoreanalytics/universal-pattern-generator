#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Universal Pattern Generator - Pipe Mode (legacy single-file entry point)
============================================
WERSJA: DWA STEMPLE (osobna pozycja, wspolny szyk, osobny union/diff)
+ RENDEROWANIE RURY (krawedzie on/off, przezroczystosc)
+ POZYCJONOWANIE MYSZKA LUB PARAMETRAMI (mm / stopnie)
+ ZAPIS/WCZYTANIE PROJEKTU DO PLIKU JSON
+ Wczytywanie z JSON TYLKO pozycji stempla (nowa funkcja)
+ ZAKLADKI DLA STEMPLI + ROZWIJANE SEKCJE (AKORDEON)
+ PASEK KROKÓW (STATUS BAR) - PRZENIESIONY DO OKNA 3D
+ REORGANIZACJA UKŁADU I NUMERACJA FAZ
+ DARK MODE + STONOWANA PALETA
+ NOWA SESJA (reset do default)
+ HALO XY + OSIE XYZ + SZYBKA ROTACJA 45/90
+ LIVE SYNC spinboxow podczas przeciagania widgetem
+ OPTYMALIZACJA BOOLEAN: Przywrocony silnik MANIFOLD (poprawia błędy na łaczeniach segmentów)

UWAGA (Faza 1 rozbudowy - zobacz PLAN_ROZBUDOWY.md):
Kod wspolny/mesh-agnostyczny (paleta, CollapsibleSection, ComputeWorker, StampSlot,
silnik boolean) zostal wydzielony do shared_core.py i jest tu importowany.
Docelowo (Faza 2) ten plik zostanie zastapiony przez main.py + pipe_mode.py.
"""
import sys
import os
os.environ["QT_API"] = "pyside6"  # Wymuszenie użycia PySide6 dla pyvistaqt
import math
import json
import threading
import trimesh
import pyvista as pv
import numpy as np
from pyvistaqt import QtInteractor
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QFormLayout,
    QGroupBox, QLabel, QPushButton, QFileDialog, QDoubleSpinBox,
    QSpinBox, QTextEdit, QSplitter, QMessageBox, QProgressBar, QScrollArea,
    QCheckBox, QTabWidget, QFrame, QToolButton, QSizePolicy
)
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QFont

from shared_core import (
    BOOL_SECTIONS, PREVIEW_SECTIONS, MAX_WORKERS, SEGMENT_OVERLAP,
    MAX_PIPE_LENGTH_MM, MAX_STAMPS_PER_ROW, MAX_TOTAL_STAMPS_WARN, MAX_TOTAL_STAMPS_HARD,
    DARK_BG, DARK_PANEL, DARK_CARD, DARK_BORDER, DARK_TEXT, DARK_TEXT_DIM,
    DARK_ACCENT_RED, DARK_ACCENT_GREEN, DARK_ACCENT_BLUE, DARK_ACCENT_PURPLE,
    DARK_ACCENT_ORANGE, DARK_ACCENT_CYAN, DARK_ACCENT_YELLOW,
    DARK_INPUT_BG, DARK_LOG_BG, DARK_LOG_TEXT,
    CustomDoubleSpinBox, CustomSpinBox, CollapsibleSection, ComputeWorker, StampSlot,
    repair_mesh_for_boolean, get_stamp_extents,
    segment_pipe, assign_stamps_to_segments, process_segment, process_segments_parallel,
    combine_segments, perforate_pipe_with_stamp,
)

sys.setswitchinterval(0.001)

# ----------------------------------------------------------------------
# FUNKCJE SILNIKA (specyficzne dla Pipe Mode - zostaja tu do Fazy 2)
# ----------------------------------------------------------------------
def generate_hole_positions(radius, pipe_len, pitch, rows, count, z_start, angle_start_deg,
                            top_margin=0.0, row_angle_offset_deg=None, row_z_offset=0.0):
    if rows <= 0 or count <= 0:
        return []
    z_min = 0.0
    z_max = max(z_min, pipe_len - top_margin)
    angle_start = math.radians(angle_start_deg)

    if row_angle_offset_deg is None:
        row_angle_step = (2 * math.pi / rows) if rows > 0 else 0.0
    else:
        row_angle_step = math.radians(row_angle_offset_deg)

    if count == 1:
        z_local = np.full(1, (z_min + z_max) / 2.0)
    else:
        z_local = z_min + np.arange(count) * (z_max - z_min) / (count - 1)

    rows_idx = np.arange(rows)
    row_offset_angle = rows_idx * row_angle_step
    row_offset_z = rows_idx * row_z_offset

    z_local_grid = np.broadcast_to(z_local, (rows, count))
    z_grid = z_local_grid + row_offset_z[:, None]
    angle_offset_grid = (z_local_grid - z_start) / pitch * 2 * math.pi
    angle_grid = angle_start + row_offset_angle[:, None] + angle_offset_grid
    x_grid = radius * np.cos(angle_grid)
    y_grid = radius * np.sin(angle_grid)
    row_grid = np.broadcast_to(rows_idx[:, None], (rows, count))

    x_flat = x_grid.ravel()
    y_flat = y_grid.ravel()
    z_flat = z_grid.ravel()
    angle_flat = angle_grid.ravel()
    row_flat = row_grid.ravel()

    positions = list(zip(x_flat.tolist(), y_flat.tolist(), z_flat.tolist(),
                         angle_flat.tolist(), row_flat.tolist()))
    return positions

def hole_transform(base_transform, base_angle_rad, base_z, hole_angle_rad, hole_z):
    d_angle = hole_angle_rad - base_angle_rad
    d_z = hole_z - base_z
    R = trimesh.transformations.rotation_matrix(d_angle, [0, 0, 1], [0, 0, 0])
    T = trimesh.transformations.translation_matrix([0, 0, d_z])
    return T @ R @ base_transform

def compute_all_transforms(stamp_mesh, pipe_len, od, pitch, rows, count,
                           row_angle_offset_deg, row_z_offset, top_margin,
                           anchor_z, anchor_angle_deg, base_transform):
    radius = od / 2.0
    base_angle_rad = math.radians(anchor_angle_deg)
    positions = generate_hole_positions(
        radius, pipe_len, pitch, rows, count,
        anchor_z, anchor_angle_deg, top_margin,
        row_angle_offset_deg, row_z_offset
    )
    transforms = []
    for p in positions:
        _, _, z, angle, _ = p
        T = hole_transform(base_transform, base_angle_rad, anchor_z, angle, z)
        transforms.append(T)
    return transforms, positions

def build_pipe(od, wall, length, sections=PREVIEW_SECTIONS):
    radius = od / 2.0
    inner_radius = max(0.0, radius - wall)
    if inner_radius <= 0.1:
        return trimesh.creation.cylinder(radius=radius, height=length, sections=sections)
    outer = trimesh.creation.cylinder(radius=radius, height=length, sections=sections)
    inner = trimesh.creation.cylinder(radius=inner_radius, height=length + 2, sections=sections)
    inner.apply_translation([0, 0, -1])
    # Zmiana z blender na manifold
    pipe = outer.difference(inner, engine='manifold', check_volume=False)
    if pipe is not None:
        pipe.apply_translation([0, 0, length / 2])
    return pipe

# UWAGA: segment_pipe, assign_stamps_to_segments, process_segment,
# process_segments_parallel, combine_segments, perforate_pipe_with_stamp,
# ComputeWorker i StampSlot zostaly przeniesione do shared_core.py (Faza 1)
# i sa importowane na gorze pliku - sa mesh-agnostyczne, nie tylko dla rury.

# ----------------------------------------------------------------------
# GLOWNE OKNO
# ----------------------------------------------------------------------
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Universal Pattern Generator - Pipe Mode (Dark Mode)")
        self.setMinimumSize(1400, 950)
        self.pipe_mesh = None
        self.result_mesh = None
        self.stamp1 = StampSlot("s1", "Stempel 1", DARK_ACCENT_RED)
        self.stamp2 = StampSlot("s2", "Stempel 2", DARK_ACCENT_BLUE)
        self.active_widget_slot = None
        self._syncing_ui = False
        self._active_worker = None
        self._busy_widgets = []
        self._last_project_path = None
        self._status_text_actor_name = "status_overlay"
        self._is_busy = False
        self.setup_ui()

    def setup_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QHBoxLayout(central)
        layout.setContentsMargins(4, 4, 4, 4)
        splitter = QSplitter(Qt.Horizontal)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet(f"""
            QScrollArea {{
                background-color: {DARK_PANEL};
                border: none;
            }}
            QScrollBar:vertical {{
                background: {DARK_PANEL};
                width: 10px;
                border-radius: 5px;
            }}
            QScrollBar::handle:vertical {{
                background: {DARK_BORDER};
                border-radius: 5px;
                min-height: 20px;
            }}
            QScrollBar::handle:vertical:hover {{
                background: {DARK_ACCENT_BLUE};
            }}
        """)
        left_panel = QWidget()
        left_panel.setStyleSheet(f"background-color: {DARK_PANEL};")
        l_layout = QVBoxLayout(left_panel)
        l_layout.setContentsMargins(8, 8, 8, 8)
        l_layout.setSpacing(6)
        self._busy_widgets = []

        # ==== 1. RURA ====
        self.sec_pipe = CollapsibleSection("1. Rura", color=DARK_ACCENT_RED)
        f_pipe = QFormLayout()
        f_pipe.setSpacing(6)
        self.spin_od = self.mk_spin(1, 2000, 50)
        self.spin_wall = self.mk_spin(0, 50, 4)
        self.spin_len = self.mk_spin(1, MAX_PIPE_LENGTH_MM, 1000)
        f_pipe.addRow("Srednica OD (mm):", self.spin_od)
        f_pipe.addRow("Grubosc scianki (mm):", self.spin_wall)
        f_pipe.addRow("Dlugosc (mm):", self.spin_len)
        self.btn_build = QPushButton("Generuj Rure")
        self.btn_build.setStyleSheet(f"""
            QPushButton {{
                background-color: {DARK_ACCENT_RED}; color: {DARK_BG};
                border: none; border-radius: 4px; padding: 8px;
                font-weight: bold; font-size: 12px;
            }}
            QPushButton:hover {{ background-color: {self._lighter_color(DARK_ACCENT_RED)}; }}
            QPushButton:pressed {{ background-color: {self._darker_color(DARK_ACCENT_RED)}; }}
        """)
        self.btn_build.clicked.connect(self.on_build_pipe)
        f_pipe.addRow(self.btn_build)
        self.chk_pipe_edges = QCheckBox("Pokaz krawedzie siatki (edges)")
        self.chk_pipe_edges.setChecked(True)
        self.chk_pipe_edges.setStyleSheet(f"color: {DARK_TEXT};")
        self.chk_pipe_edges.stateChanged.connect(lambda _=None: self.update_plotter())
        f_pipe.addRow(self.chk_pipe_edges)
        self.spin_pipe_opacity = self.mk_spin(0.0, 1.0, 0.33)
        self.spin_pipe_opacity.setSingleStep(0.05)
        self.spin_pipe_opacity.valueChanged.connect(lambda _=None: self.update_plotter())
        f_pipe.addRow("Przezroczystosc rury:", self.spin_pipe_opacity)
        self.btn_center_camera = QPushButton("Wysrodkuj kamere na rurze")
        self.btn_center_camera.setStyleSheet(f"""
            QPushButton {{
                background-color: {DARK_ACCENT_PURPLE}; color: {DARK_BG};
                border: none; border-radius: 4px; padding: 8px;
                font-weight: bold; font-size: 12px;
            }}
            QPushButton:hover {{ background-color: {self._lighter_color(DARK_ACCENT_PURPLE)}; }}
        """)
        self.btn_center_camera.clicked.connect(self.center_camera_button)
        f_pipe.addRow(self.btn_center_camera)
        nav_lbl = QLabel(
            f"<span style='color:{DARK_TEXT_DIM};font-size:10px;'>"
            "LPM = obrot (orbit) - Shift+LPM = przesuwanie (pan) - kolko = zoom - Ctrl+LPM = spin"
            "</span>"
        )
        nav_lbl.setWordWrap(True)
        f_pipe.addRow(nav_lbl)
        self.sec_pipe.add_layout(f_pipe)
        l_layout.addWidget(self.sec_pipe)
        self._busy_widgets.append(self.btn_build)
        self._busy_widgets.append(self.btn_center_camera)

        # ==== 2. STEMPLE ====
        self.sec_stamps = CollapsibleSection("2. Stemple", color=DARK_ACCENT_PURPLE)
        self.tabs = QTabWidget()
        self.tabs.setStyleSheet(f"""
            QTabWidget::pane {{
                border: 1px solid {DARK_BORDER};
                border-radius: 0 0 4px 4px;
                background: {DARK_CARD};
            }}
            QTabBar::tab {{
                background: {DARK_INPUT_BG};
                border: 1px solid {DARK_BORDER};
                border-bottom: none;
                border-radius: 4px 4px 0 0;
                padding: 6px 16px;
                font-weight: bold;
                font-size: 11px;
                color: {DARK_TEXT_DIM};
            }}
            QTabBar::tab:selected {{
                background: {DARK_CARD};
                color: {DARK_ACCENT_PURPLE};
            }}
            QTabBar::tab:hover {{
                background: {DARK_BORDER};
                color: {DARK_TEXT};
            }}
        """)
        self.tabs.addTab(self._build_stamp_tab(self.stamp1), "Stempel 1")
        self.tabs.addTab(self._build_stamp_tab(self.stamp2), "Stempel 2")
        self.sec_stamps.add_widget(self.tabs)
        l_layout.addWidget(self.sec_stamps)

        # ==== 3. SZYK SPIRALNY ====
        self.sec_spiral = CollapsibleSection("3. Szyk Spiralny", color=DARK_ACCENT_GREEN)
        f_spiral = QFormLayout()
        f_spiral.setSpacing(6)
        self.spin_pitch = self.mk_spin(0.1, 1000, 800)
        self.spin_rows = CustomSpinBox()
        self.spin_rows.setRange(1, 50)
        self.spin_rows.setValue(3)
        self.spin_count = CustomSpinBox()
        self.spin_count.setRange(1, MAX_STAMPS_PER_ROW)
        self.spin_count.setValue(45)
        self.spin_row_angle_offset = self.mk_spin(-360, 360, 45)
        self.spin_row_z_offset = self.mk_spin(-5000, 5000, 0)
        self.spin_top_margin = self.mk_spin(-5000, 5000, 40)
        self.spin_segments = CustomSpinBox()
        self.spin_segments.setRange(1, 100)
        self.spin_segments.setValue(8)
        f_spiral.addRow("Skok spirali (mm):", self.spin_pitch)
        f_spiral.addRow("Liczba rzedow:", self.spin_rows)
        f_spiral.addRow("Stemple na rzad:", self.spin_count)
        f_spiral.addRow("Kat miedzy rzedami:", self.spin_row_angle_offset)
        f_spiral.addRow("Offset Z miedzy rzedami (mm):", self.spin_row_z_offset)
        f_spiral.addRow("Margines gorny (mm):", self.spin_top_margin)
        f_spiral.addRow("Liczba segmentow (Z):", self.spin_segments)
        self.btn_prev = QPushButton("Generuj Podglad Szyku")
        self.btn_prev.setStyleSheet(f"""
            QPushButton {{
                background-color: {DARK_ACCENT_GREEN}; color: {DARK_BG};
                border: none; border-radius: 4px; padding: 8px;
                font-weight: bold; font-size: 12px;
            }}
            QPushButton:hover {{ background-color: {self._lighter_color(DARK_ACCENT_GREEN)}; }}
        """)
        self.btn_prev.clicked.connect(self.preview)
        f_spiral.addRow(self.btn_prev)
        self.sec_spiral.add_layout(f_spiral)
        l_layout.addWidget(self.sec_spiral)
        self._busy_widgets.append(self.btn_prev)

        # ==== 4. OPERACJE I EKSPORT ====
        self.sec_actions = CollapsibleSection("4. Operacje i Eksport", color=DARK_ACCENT_CYAN)
        v_actions = QVBoxLayout()
        v_actions.setSpacing(6)
        self.btn_gen = QPushButton("🔨 WYKONAJ OPERACJE BOOLEAN")
        self.btn_gen.setStyleSheet(f"""
            QPushButton {{
                background-color: {DARK_ACCENT_GREEN}; color: {DARK_BG};
                border: none; border-radius: 6px;
                padding: 14px; font-weight: bold; font-size: 14px;
            }}
            QPushButton:hover {{ background-color: {self._lighter_color(DARK_ACCENT_GREEN)}; }}
            QPushButton:pressed {{ background-color: {self._darker_color(DARK_ACCENT_GREEN)}; }}
            QPushButton:disabled {{ background-color: {DARK_BORDER}; color: {DARK_TEXT_DIM}; }}
        """)
        self.btn_gen.clicked.connect(self.execute)
        v_actions.addWidget(self.btn_gen)
        self._busy_widgets.append(self.btn_gen)
        self.btn_export = QPushButton("Eksportuj Wynik (STL / STEP)")
        self.btn_export.setStyleSheet(f"""
            QPushButton {{
                background-color: {DARK_ACCENT_CYAN}; color: {DARK_BG};
                border: none; border-radius: 4px; padding: 10px;
                font-weight: bold; font-size: 12px;
            }}
            QPushButton:hover {{ background-color: {self._lighter_color(DARK_ACCENT_CYAN)}; }}
            QPushButton:disabled {{ background-color: {DARK_BORDER}; color: {DARK_TEXT_DIM}; }}
        """)
        self.btn_export.clicked.connect(self.export_result)
        self.btn_export.setEnabled(False)
        v_actions.addWidget(self.btn_export)
        self._busy_widgets.append(self.btn_export)
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        self.progress.setStyleSheet(f"""
            QProgressBar {{
                border: 1px solid {DARK_BORDER}; border-radius: 4px;
                text-align: center; font-size: 11px;
                color: {DARK_TEXT};
                background: {DARK_INPUT_BG};
            }}
            QProgressBar::chunk {{
                background-color: {DARK_ACCENT_GREEN}; border-radius: 3px;
            }}
        """)
        v_actions.addWidget(self.progress)
        self.sec_actions.add_layout(v_actions)
        l_layout.addWidget(self.sec_actions)

        # ==== 5. PROJEKT I SESJA ====
        self.sec_manage = CollapsibleSection("5. Projekt i Sesja", color=DARK_ACCENT_ORANGE)
        v_manage = QVBoxLayout()
        v_manage.setSpacing(6)
        self.btn_save_project = QPushButton("Zapisz Projekt (JSON)")
        self.btn_save_project.setStyleSheet(f"""
            QPushButton {{
                background-color: {DARK_ACCENT_ORANGE}; color: {DARK_BG};
                border: none; border-radius: 4px; padding: 8px;
                font-weight: bold; font-size: 12px;
            }}
            QPushButton:hover {{ background-color: {self._lighter_color(DARK_ACCENT_ORANGE)}; }}
        """)
        self.btn_save_project.clicked.connect(self.save_project)
        v_manage.addWidget(self.btn_save_project)
        self.btn_load_project = QPushButton("Wczytaj Projekt (JSON)")
        self.btn_load_project.setStyleSheet(f"""
            QPushButton {{
                background-color: {DARK_ACCENT_BLUE}; color: {DARK_BG};
                border: none; border-radius: 4px; padding: 8px;
                font-weight: bold; font-size: 12px;
            }}
            QPushButton:hover {{ background-color: {self._lighter_color(DARK_ACCENT_BLUE)}; }}
        """)
        self.btn_load_project.clicked.connect(self.load_project)
        v_manage.addWidget(self.btn_load_project)
        self.lbl_project_path = QLabel("<i>Brak zapisanego projektu</i>")
        self.lbl_project_path.setStyleSheet(f"color: {DARK_TEXT_DIM}; font-size: 10px;")
        self.lbl_project_path.setWordWrap(True)
        v_manage.addWidget(self.lbl_project_path)
        self.btn_new_session = QPushButton("Nowa Sesja (Reset)")
        self.btn_new_session.setStyleSheet(f"""
            QPushButton {{
                background-color: {DARK_ACCENT_YELLOW}; color: {DARK_BG};
                border: none; border-radius: 4px; padding: 8px;
                font-weight: bold; font-size: 12px;
                margin-top: 10px;
            }}
            QPushButton:hover {{ background-color: {self._lighter_color(DARK_ACCENT_YELLOW)}; }}
        """)
        self.btn_new_session.clicked.connect(self.new_session)
        v_manage.addWidget(self.btn_new_session)
        hint_session = QLabel(
            f"<span style='color:{DARK_TEXT_DIM};font-size:9px;'>"
            "Usuwa wszystkie modele, resetuje parametry do wartosci domyslnych."
            "</span>"
        )
        hint_session.setWordWrap(True)
        v_manage.addWidget(hint_session)
        self.sec_manage.add_layout(v_manage)
        l_layout.addWidget(self.sec_manage)
        self._busy_widgets.append(self.btn_new_session)

        self.sections = [self.sec_pipe, self.sec_stamps, self.sec_spiral, self.sec_actions, self.sec_manage]
        for sec in self.sections:
            sec.toggled_signal.connect(self._on_section_toggled)
        scroll.setWidget(left_panel)
        splitter.addWidget(scroll)

        right_container = QWidget()
        right_container.setStyleSheet(f"background-color: {DARK_BG};")
        right_layout = QVBoxLayout(right_container)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)
        self.plotter = QtInteractor()
        self.plotter.set_background("white")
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
        self.open_section(self.sec_pipe)
        self.update_status()

    def _on_section_toggled(self, section, is_open):
        if is_open:
            for sec in self.sections:
                if sec is not section:
                    sec.set_collapsed(True)

    def open_section(self, section_to_open):
        for sec in self.sections:
            sec.set_collapsed(sec is not section_to_open)

    def _update_status_overlay(self, text, color=None, font_size=12):
        if color is None:
            color = DARK_ACCENT_RED
        try:
            self.plotter.remove_actor(self._status_text_actor_name, render=False)
        except Exception:
            pass
        if not text:
            return
        try:
            win_w, win_h = self.plotter.window_size
        except Exception:
            win_w, win_h = 1200, 800
        win_w = max(int(win_w or 1200), 200)
        win_h = max(int(win_h or 800), 150)

        est_char_w_px = font_size * 0.55
        est_text_w_px = est_char_w_px * max(len(text), 1)
        max_allowed_w_px = win_w * 0.90
        eff_font_size = font_size
        if est_text_w_px > max_allowed_w_px and len(text) > 0:
            scale = max_allowed_w_px / est_text_w_px
            eff_font_size = max(8, int(font_size * scale))

        y_pos = 0.97

        actor = self.plotter.add_text(
            text,
            position=(0.5, y_pos),
            viewport=True,
            font_size=eff_font_size,
            color=color,
            shadow=False,
            name=self._status_text_actor_name
        )
        try:
            text_prop = actor.GetTextProperty()
            text_prop.SetJustificationToCentered()
            text_prop.SetVerticalJustificationToTop()
        except Exception:
            pass
        self.plotter.render()

    def update_status(self):
        if self._is_busy:
            self._update_status_overlay("⏳ CZEKAJ... trwa obliczanie", color=DARK_ACCENT_ORANGE, font_size=14)
            return
        if self.result_mesh is not None:
            text = "Krok 6: Operacja zakończona! Możesz wyeksportować wynik w '4. Operacje i Eksport'."
            color = DARK_ACCENT_CYAN
        elif not self.pipe_mesh:
            text = "Krok 1: Wprowadź parametry w '1. Rura' i kliknij 'Generuj Rurę'."
            color = DARK_ACCENT_RED
        else:
            active_slots = [s for s in (self.stamp1, self.stamp2) if s.mesh is not None]
            if not active_slots:
                text = "Krok 2: Otwórz '2. Stemple' i wczytaj model z pliku."
                color = DARK_ACCENT_PURPLE
            else:
                pending = any(not s.position_confirmed for s in active_slots)
                if pending:
                    text = "Krok 3: Ustaw pozycję stempla i zatwierdź klikając '💾 Zapisz pozycje'."
                    color = DARK_ACCENT_YELLOW
                else:
                    preview_done = any(len(s.transforms) > 0 for s in active_slots)
                    if not preview_done:
                        text = "Krok 4: Otwórz '3. Szyk Spiralny' i wygeneruj podgląd."
                        color = DARK_ACCENT_GREEN
                    else:
                        text = "Krok 5: Otwórz '4. Operacje i Eksport' i '🔨 WYKONAJ OPERACJE BOOLEAN'."
                        color = DARK_ACCENT_GREEN
        self._update_status_overlay(text, color=color, font_size=12)

    def _lighter_color(self, hex_color, factor=1.2):
        hex_color = hex_color.lstrip('#')
        r = min(255, int(int(hex_color[0:2], 16) * factor))
        g = min(255, int(int(hex_color[2:4], 16) * factor))
        b = min(255, int(int(hex_color[4:6], 16) * factor))
        return f"#{r:02x}{g:02x}{b:02x}"

    def _darker_color(self, hex_color, factor=0.8):
        hex_color = hex_color.lstrip('#')
        r = int(int(hex_color[0:2], 16) * factor)
        g = int(int(hex_color[2:4], 16) * factor)
        b = int(int(hex_color[4:6], 16) * factor)
        return f"#{r:02x}{g:02x}{b:02x}"

    def _make_rotation_row(self, slot, label, spin, axis_idx):
        row = QHBoxLayout()
        row.setSpacing(2)
        lbl = QLabel(label)
        lbl.setStyleSheet(f"color: {DARK_TEXT}; font-size: 11px;")
        lbl.setFixedWidth(45)
        row.addWidget(lbl)
        row.addWidget(spin, 1)
        angles = [(-90, "-90°"), (-45, "-45°"), (45, "+45°"), (90, "+90°")]
        for angle, text in angles:
            btn = QPushButton(text)
            btn.setFixedWidth(42)
            btn.setStyleSheet(f"""
                QPushButton {{
                    background-color: {DARK_INPUT_BG};
                    color: {DARK_TEXT_DIM};
                    border: 1px solid {DARK_BORDER};
                    border-radius: 3px;
                    padding: 1px;
                    font-size: 9px;
                    font-weight: bold;
                }}
                QPushButton:hover {{
                    background-color: {DARK_BORDER};
                    color: {DARK_ACCENT_BLUE};
                }}
            """)
            btn.clicked.connect(lambda checked=False, a=angle, ax=axis_idx, s=slot: self._rotate_slot(s, ax, a))
            row.addWidget(btn)
        container = QWidget()
        container.setLayout(row)
        return container

    def _rotate_slot(self, slot, axis_idx, angle):
        if slot.mesh is None:
            return
        if self.active_widget_slot is slot:
            self.confirm_stamp_position(slot)
        if slot.base_transform is None:
            slot.base_transform = self.compute_default_base_transform(slot)
        axis = [[1, 0, 0], [0, 1, 0], [0, 0, 1]][axis_idx]
        R = trimesh.transformations.rotation_matrix(math.radians(angle), axis)
        slot.base_transform = R @ slot.base_transform
        x, y, z, rx, ry, rz = self._decompose_transform(slot.base_transform)
        self._set_slot_position_fields(slot, x, y, z, rx, ry, rz)
        slot.anchor_z = z
        slot.anchor_angle_deg = math.degrees(math.atan2(y, x)) if (abs(x) > 1e-9 or abs(y) > 1e-9) else 0.0
        slot.transforms = []
        slot.positions = []
        slot.position_confirmed = True
        self._update_slot_info_label(slot, x, y, z)
        self.update_plotter()
        self.log(f"{slot.name}: obrót o {angle:+d}° wokół osi {'XYZ'[axis_idx]}.")
        self.update_status()

    def _build_halo_mesh(self, slot):
        if slot.mesh is None:
            return None
        extents = slot.mesh.bounding_box.extents
        w = extents[0] * 1.5
        h = extents[1] * 1.5
        grid = pv.Plane(center=(0, 0, 0), direction=(0, 0, 1),
                        i_size=w, j_size=h,
                        i_resolution=10, j_resolution=10)
        return grid

    def _build_axes_meshes(self, slot):
        if slot.mesh is None:
            return []
        size = max(slot.mesh.bounding_box.extents) * 0.6
        radius = size * 0.025
        meshes = []
        x_line = pv.Line((0, 0, 0), (size, 0, 0))
        meshes.append(x_line.tube(radius=radius))
        y_line = pv.Line((0, 0, 0), (0, size, 0))
        meshes.append(y_line.tube(radius=radius))
        z_line = pv.Line((0, 0, 0), (0, 0, size))
        meshes.append(z_line.tube(radius=radius))
        return meshes

    def _update_stamp_helpers(self, slot, user_matrix=None):
        if slot.mesh is None:
            return
        if user_matrix is None:
            user_matrix = getattr(slot.actor, "user_matrix", None)
        if user_matrix is None:
            user_matrix = np.eye(4)
        else:
            user_matrix = np.array(user_matrix)
        combined = user_matrix @ slot.base_transform
        if slot.halo_actor is not None:
            slot.halo_actor.user_matrix = combined
        for actor in slot.axes_actors:
            actor.user_matrix = combined

    def _on_widget_interact(self, slot, user_matrix):
        user_matrix = np.array(user_matrix)
        combined = user_matrix @ slot.base_transform
        x, y, z, rx, ry, rz = self._decompose_transform(combined)
        self._syncing_ui = True
        try:
            slot.spin_x.setValue(x)
            slot.spin_y.setValue(y)
            slot.spin_z.setValue(z)
            if slot.spin_r is not None:
                slot.spin_r.setValue(math.hypot(x, y))
            slot.spin_rx.setValue(rx)
            slot.spin_ry.setValue(ry)
            slot.spin_rz.setValue(rz)
        finally:
            self._syncing_ui = False
        self._update_slot_info_label(slot, x, y, z)
        self._update_stamp_helpers(slot, user_matrix)

    def _on_widget_release(self, slot, user_matrix):
        self._on_widget_interact(slot, user_matrix)
        self.log(f"{slot.name}: pozycja zaktualizowana interaktywnie.")

    def load_stamp_position_json(self, slot):
        """Wczytuje z pliku JSON *tylko* pozycje i parametry obrotu danego stempla."""
        path, _ = QFileDialog.getOpenFileName(self, "Wczytaj pozycję z JSON", "", "JSON (*.json);;Wszystkie pliki (*.*)")
        if not path:
            return
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            
            stamps = data.get("stamps", {})
            stamp_data = stamps.get(slot.key)
            
            if not stamp_data:
                if stamps:
                    first_key = list(stamps.keys())[0]
                    stamp_data = stamps[first_key]
                    self.log(f"[{slot.name}] Brak danych dla klucza {slot.key}, uzyto danych z: {first_key}")
                else:
                    QMessageBox.warning(self, "Brak danych", "Wybrany plik JSON nie zawiera danych stempli.")
                    return

            if stamp_data:
                x = stamp_data.get("x", 0)
                y = stamp_data.get("y", 0)
                z = stamp_data.get("z", 0)
                rx = stamp_data.get("rx", 0)
                ry = stamp_data.get("ry", 0)
                rz = stamp_data.get("rz", 0)
                
                self._set_slot_position_fields(slot, x, y, z, rx, ry, rz)
                self.apply_manual_position(slot)
                
                if "union_mode" in stamp_data and slot.chk_union:
                    slot.chk_union.setChecked(stamp_data["union_mode"])
                    
                self.log(f"{slot.name}: wczytano pozycje z JSON (x={x}, y={y}, z={z}, rx={rx}, ry={ry}, rz={rz})")
                self.update_plotter()
                self.update_status()

        except Exception as e:
            QMessageBox.critical(self, "Błąd", f"Nie udało się wczytać pozycji z pliku JSON:\n{e}")
            self.log(f"[BŁĄD WCZYTYWANIA POZYCJI] {e}")


    def _build_stamp_tab(self, slot):
        tab = QWidget()
        tab.setStyleSheet(f"background-color: {DARK_CARD};")
        v = QVBoxLayout(tab)
        v.setContentsMargins(8, 8, 8, 8)
        v.setSpacing(8)
        sec_file = CollapsibleSection("Plik Stempla", color=DARK_ACCENT_CYAN)
        sec_file.set_collapsed(False)
        btn_load = QPushButton(f"Wczytaj {slot.name} (STL/OBJ/STEP)")
        btn_load.setStyleSheet(f"""
            QPushButton {{
                background-color: {DARK_ACCENT_CYAN}; color: {DARK_BG};
                border: none; border-radius: 4px; padding: 8px;
                font-weight: bold; font-size: 11px;
            }}
            QPushButton:hover {{ background-color: {self._lighter_color(DARK_ACCENT_CYAN)}; }}
        """)
        btn_load.clicked.connect(lambda: self.on_load(slot))
        slot.lbl_file = QLabel("<i>Brak wczytanego pliku</i>")
        slot.lbl_file.setStyleSheet(f"color: {DARK_TEXT_DIM}; font-size: 10px;")
        slot.lbl_file.setWordWrap(True)
        f_file = QVBoxLayout()
        f_file.addWidget(btn_load)
        f_file.addWidget(slot.lbl_file)
        sec_file.add_layout(f_file)
        v.addWidget(sec_file)
        self._busy_widgets.append(btn_load)
        sec_mouse = CollapsibleSection("Pozycjonowanie Myszka", color=DARK_ACCENT_GREEN)
        sec_mouse.set_collapsed(False)
        h_mouse = QHBoxLayout()
        btn_widget_start = QPushButton("✋ Aktywuj ręcznie")
        btn_widget_start.setStyleSheet(f"""
            QPushButton {{
                background-color: {DARK_ACCENT_GREEN}; color: {DARK_BG};
                border: none; border-radius: 4px; padding: 6px;
                font-weight: bold; font-size: 11px;
            }}
            QPushButton:hover {{ background-color: {self._lighter_color(DARK_ACCENT_GREEN)}; }}
        """)
        btn_widget_start.clicked.connect(lambda: self.start_stamp_widget(slot))
        btn_widget_start.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        btn_widget_confirm = QPushButton("💾 Zapisz pozycje")
        btn_widget_confirm.setStyleSheet(f"""
            QPushButton {{
                background-color: {DARK_ACCENT_BLUE}; color: {DARK_BG};
                border: none; border-radius: 4px; padding: 6px;
                font-weight: bold; font-size: 11px;
            }}
            QPushButton:hover {{ background-color: {self._lighter_color(DARK_ACCENT_BLUE)}; }}
        """)
        btn_widget_confirm.clicked.connect(lambda: self.confirm_stamp_position(slot))
        btn_widget_confirm.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        
        btn_load_stamp_json = QPushButton("📂 Wczytaj pozycję (JSON)")
        btn_load_stamp_json.setStyleSheet(f"""
            QPushButton {{
                background-color: {DARK_ACCENT_ORANGE}; color: {DARK_BG};
                border: none; border-radius: 4px; padding: 6px;
                font-weight: bold; font-size: 11px;
            }}
            QPushButton:hover {{ background-color: {self._lighter_color(DARK_ACCENT_ORANGE)}; }}
        """)
        btn_load_stamp_json.clicked.connect(lambda: self.load_stamp_position_json(slot))
        
        h_mouse.addWidget(btn_widget_start)
        h_mouse.addWidget(btn_widget_confirm)
        btn_widget_reset = QPushButton("Resetuj pozycje")
        btn_widget_reset.setStyleSheet(f"""
            QPushButton {{
                background-color: {DARK_ACCENT_RED}; color: {DARK_BG};
                border: none; border-radius: 4px; padding: 6px;
                font-weight: bold; font-size: 11px;
            }}
            QPushButton:hover {{ background-color: {self._lighter_color(DARK_ACCENT_RED)}; }}
        """)
        btn_widget_reset.clicked.connect(lambda: self.reset_stamp_position(slot))
        hint = QLabel(
            f"<span style='color:{DARK_TEXT_DIM};font-size:9px;'>"
            "Strzalki = przesuwanie - Kolka = obrot<br>Halo XY + osie XYZ pokazuja orientacje stempla"
            "</span>"
        )
        f_mouse = QVBoxLayout()
        f_mouse.addLayout(h_mouse)
        f_mouse.addWidget(btn_load_stamp_json)
        f_mouse.addWidget(btn_widget_reset)
        f_mouse.addWidget(hint)
        sec_mouse.add_layout(f_mouse)
        v.addWidget(sec_mouse)
        self._busy_widgets.extend([btn_widget_start, btn_widget_confirm, btn_widget_reset, btn_load_stamp_json])
        sec_params = CollapsibleSection("Parametry Pozycji (mm / st)", color=DARK_ACCENT_BLUE)
        sec_params.set_collapsed(False)
        f_pos = QFormLayout()
        f_pos.setSpacing(4)
        f_pos.setLabelAlignment(Qt.AlignRight)
        slot.spin_x = self.mk_spin(-5000, 5000, 0)
        slot.spin_y = self.mk_spin(-5000, 5000, 0)
        slot.spin_z = self.mk_spin(-5000, 5000, 0)
        slot.spin_r = self.mk_spin(0, 5000, 0)
        slot.spin_rx = self.mk_spin(-360, 360, 0)
        slot.spin_ry = self.mk_spin(-360, 360, 0)
        slot.spin_rz = self.mk_spin(-360, 360, 0)
        for sp in (slot.spin_x, slot.spin_y, slot.spin_z, slot.spin_r, slot.spin_rx, slot.spin_ry, slot.spin_rz):
            sp.setStyleSheet(f"""
                QDoubleSpinBox {{
                    padding: 2px; font-size: 11px;
                    background-color: {DARK_INPUT_BG};
                    color: {DARK_TEXT};
                    border: 1px solid {DARK_BORDER};
                    border-radius: 3px;
                }}
                QDoubleSpinBox:focus {{
                    border: 1px solid {DARK_ACCENT_BLUE};
                }}
            """)
        for sp in (slot.spin_x, slot.spin_y, slot.spin_z, slot.spin_rx, slot.spin_ry, slot.spin_rz):
            sp.editingFinished.connect(lambda slot=slot: self.apply_manual_position(slot))
        slot.spin_r.editingFinished.connect(lambda slot=slot: self.apply_radius_change(slot))
        f_pos.addRow("X:", slot.spin_x)
        f_pos.addRow("Y:", slot.spin_y)
        f_pos.addRow("Z:", slot.spin_z)
        f_pos.addRow("Odleglosc od osi rury (mm):", slot.spin_r)
        f_pos.addRow(self._make_rotation_row(slot, "Rot X:", slot.spin_rx, 0))
        f_pos.addRow(self._make_rotation_row(slot, "Rot Y:", slot.spin_ry, 1))
        f_pos.addRow(self._make_rotation_row(slot, "Rot Z:", slot.spin_rz, 2))
        sec_params.add_layout(f_pos)
        v.addWidget(sec_params)
        slot.lbl_info = QLabel()
        slot.lbl_info.setStyleSheet(f"""
            color: {DARK_TEXT}; font-size: 10px;
            background: {DARK_INPUT_BG};
            padding: 6px; border-radius: 4px;
            border: 1px solid {DARK_BORDER};
        """)
        slot.lbl_info.setWordWrap(True)
        v.addWidget(slot.lbl_info)
        self._update_slot_info_label(slot, 0.0, 0.0, 0.0)
        slot.chk_union = QCheckBox("Tryb UNION (dodaj zamiast wycinac)")
        slot.chk_union.setChecked(False)
        slot.chk_union.setStyleSheet(f"font-size: 11px; color: {DARK_ACCENT_RED}; font-weight: bold;")
        v.addWidget(slot.chk_union)
        v.addStretch()
        return tab

    def mk_spin(self, mn, mx, v):
        s = CustomDoubleSpinBox()
        s.setRange(mn, mx)
        s.setValue(v)
        return s

    def log(self, t):
        self.log_txt.append(t)
        scrollbar = self.log_txt.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def _set_busy(self, busy, message=None):
        self._is_busy = busy
        for w in self._busy_widgets:
            w.setEnabled(not busy)
        self.progress.setVisible(busy)
        if busy:
            if message:
                self.log(message)
            self._update_status_overlay("⏳ CZEKAJ... trwa obliczanie", color=DARK_ACCENT_ORANGE, font_size=14)
        else:
            self.update_status()

    def _update_progress(self, current, total):
        self.progress.setRange(0, total)
        self.progress.setValue(current)

    def new_session(self):
        reply = QMessageBox.question(
            self, "Nowa Sesja",
            "Czy na pewno chcesz rozpoczac nowa sesje?\n"
            "Wszystkie wczytane modele, parametry i wyniki zostana usuniete.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No
        )
        if reply != QMessageBox.Yes:
            return
        self.pipe_mesh = None
        self.result_mesh = None
        self.btn_export.setEnabled(False)
        for slot in (self.stamp1, self.stamp2):
            slot.mesh = None
            slot.base_transform = None
            slot.anchor_z = None
            slot.anchor_angle_deg = None
            slot.z_extent = (0, 0)
            slot.transforms = []
            slot.positions = []
            slot.preview_geom_cache = None
            slot.preview_geom_cache_key = None
            slot.file_path = None
            slot.position_confirmed = True
            slot.halo_actor = None
            slot.axes_actors = []
            self._cancel_widget(slot)
            self._set_slot_position_fields(slot, 0, 0, 0, 0, 0, 0)
            if slot.lbl_file:
                slot.lbl_file.setText("<i>Brak wczytanego pliku</i>")
            self._update_slot_info_label(slot, 0, 0, 0)
            if slot.chk_union:
                slot.chk_union.setChecked(False)
        self.spin_od.setValue(50)
        self.spin_wall.setValue(4)
        self.spin_len.setValue(1000)
        self.chk_pipe_edges.setChecked(True)
        self.spin_pipe_opacity.setValue(0.33)
        self.spin_pitch.setValue(800)
        self.spin_rows.setValue(3)
        self.spin_count.setValue(45)
        self.spin_row_angle_offset.setValue(45)
        self.spin_row_z_offset.setValue(0)
        self.spin_top_margin.setValue(40)
        self.spin_segments.setValue(8)
        self._last_project_path = None
        self.lbl_project_path.setText("<i>Brak zapisanego projektu</i>")
        self.plotter.clear()
        self.plotter.set_background("white")
        self.plotter.render()
        self.log("Nowa sesja rozpoczeta - wszystkie parametry zresetowane.")
        self.open_section(self.sec_pipe)
        self.update_status()

    @staticmethod
    def _build_transform_from_params(x, y, z, rx, ry, rz):
        T = trimesh.transformations.translation_matrix([x, y, z])
        R = trimesh.transformations.euler_matrix(math.radians(rx), math.radians(ry), math.radians(rz), axes='sxyz')
        return T @ R

    @staticmethod
    def _decompose_transform(T):
        trans = trimesh.transformations.translation_from_matrix(T)
        rot = np.array(T, copy=True)
        rot[:3, 3] = 0
        try:
            rx, ry, rz = trimesh.transformations.euler_from_matrix(rot, axes='sxyz')
        except Exception:
            rx = ry = rz = 0.0
        return (trans[0], trans[1], trans[2],
                math.degrees(rx), math.degrees(ry), math.degrees(rz))

    def _set_slot_position_fields(self, slot, x, y, z, rx, ry, rz):
        self._syncing_ui = True
        try:
            slot.spin_x.setValue(x)
            slot.spin_y.setValue(y)
            slot.spin_z.setValue(z)
            if slot.spin_r is not None:
                slot.spin_r.setValue(math.hypot(x, y))
            slot.spin_rx.setValue(rx)
            slot.spin_ry.setValue(ry)
            slot.spin_rz.setValue(rz)
        finally:
            self._syncing_ui = False
        self._update_slot_info_label(slot, x, y, z)

    def _update_slot_info_label(self, slot, x, y, z):
        if slot.lbl_info is None:
            return
        if abs(x) > 1e-9 or abs(y) > 1e-9:
            angle = math.degrees(math.atan2(y, x))
            if angle < 0:
                angle += 360.0
        else:
            angle = 0.0
        radius = math.hypot(x, y)
        status = "Wczytany" if slot.mesh is not None else "Brak pliku"
        fname = os.path.basename(slot.file_path) if slot.file_path else "-"
        pending_msg = ""
        if not slot.position_confirmed and slot.mesh is not None:
            pending_msg = f"<br><span style='color:{DARK_ACCENT_YELLOW};'>POZYCJA NIEZATWIERDZONA - kliknij '💾 Zapisz pozycje'</span>"
        slot.lbl_info.setText(
            f"<b>Status:</b> {status}  |  <b>Plik:</b> {fname}<br>"
            f"Kat: <b>{angle:.1f}st</b> (0=X, 90=Y, 180=-X, 270=-Y)<br>"
            f"Promien: <b>{radius:.1f} mm</b>  |  Z: <b>{z:.1f} mm</b>"
            f"{pending_msg}"
        )

    def _collect_project_data(self):
        data = {
            "version": "2.0",
            "pipe": {
                "od": self.spin_od.value(),
                "wall": self.spin_wall.value(),
                "length": self.spin_len.value(),
                "show_edges": self.chk_pipe_edges.isChecked(),
                "opacity": self.spin_pipe_opacity.value(),
            },
            "spiral": {
                "pitch": self.spin_pitch.value(),
                "rows": self.spin_rows.value(),
                "count": self.spin_count.value(),
                "row_angle_offset": self.spin_row_angle_offset.value(),
                "row_z_offset": self.spin_row_z_offset.value(),
                "top_margin": self.spin_top_margin.value(),
                "segments": self.spin_segments.value(),
            },
            "stamps": {}
        }
        for slot in (self.stamp1, self.stamp2):
            if slot.file_path is not None:
                stamp_data = {
                    "file_path": slot.file_path,
                    "x": slot.spin_x.value(),
                    "y": slot.spin_y.value(),
                    "z": slot.spin_z.value(),
                    "rx": slot.spin_rx.value(),
                    "ry": slot.spin_ry.value(),
                    "rz": slot.spin_rz.value(),
                    "union_mode": slot.chk_union.isChecked(),
                }
                data["stamps"][slot.key] = stamp_data
        return data

    def _apply_project_data(self, data):
        pipe = data.get("pipe", {})
        self.spin_od.setValue(pipe.get("od", 50))
        self.spin_wall.setValue(pipe.get("wall", 4))
        self.spin_len.setValue(pipe.get("length", 1000))
        self.chk_pipe_edges.setChecked(pipe.get("show_edges", True))
        self.spin_pipe_opacity.setValue(pipe.get("opacity", 0.33))
        spiral = data.get("spiral", {})
        self.spin_pitch.setValue(spiral.get("pitch", 800))
        self.spin_rows.setValue(spiral.get("rows", 3))
        self.spin_count.setValue(spiral.get("count", 4))
        self.spin_row_angle_offset.setValue(spiral.get("row_angle_offset", 45))
        self.spin_row_z_offset.setValue(spiral.get("row_z_offset", 0))
        self.spin_top_margin.setValue(spiral.get("top_margin", 0))
        self.spin_segments.setValue(spiral.get("segments", 8))
        stamps = data.get("stamps", {})
        for slot in (self.stamp1, self.stamp2):
            stamp_data = stamps.get(slot.key)
            if stamp_data is not None:
                slot.file_path = stamp_data.get("file_path")
                loaded_x = stamp_data.get("x", 0)
                loaded_y = stamp_data.get("y", 0)
                slot.spin_x.setValue(loaded_x)
                slot.spin_y.setValue(loaded_y)
                slot.spin_z.setValue(stamp_data.get("z", 0))
                if slot.spin_r is not None:
                    slot.spin_r.setValue(math.hypot(loaded_x, loaded_y))
                slot.spin_rx.setValue(stamp_data.get("rx", 0))
                slot.spin_ry.setValue(stamp_data.get("ry", 0))
                slot.spin_rz.setValue(stamp_data.get("rz", 0))
                slot.chk_union.setChecked(stamp_data.get("union_mode", False))

    def save_project(self):
        default_name = "projekt_perforacji.json"
        if self._last_project_path:
            default_name = os.path.basename(self._last_project_path)
        path, _ = QFileDialog.getSaveFileName(
            self, "Zapisz projekt", default_name,
            "JSON (*.json);;Wszystkie pliki (*.*)"
        )
        if not path:
            return
        if not path.lower().endswith('.json'):
            path += '.json'
        data = self._collect_project_data()
        try:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            self._last_project_path = path
            self.lbl_project_path.setText(f"Zapisano: {path}")
            self.log(f"Projekt zapisany: {path}")
            QMessageBox.information(self, "Sukces", f"Projekt zapisany do:\n{path}")
        except Exception as e:
            QMessageBox.critical(self, "Blad zapisu", f"Nie udalo sie zapisac projektu:\n{e}")
            self.log(f"[BLAD ZAPISU] {e}")

    def load_project(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Wczytaj projekt", "",
            "JSON (*.json);;Wszystkie pliki (*.*)"
        )
        if not path:
            return
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except Exception as e:
            QMessageBox.critical(self, "Blad wczytywania", f"Nie udalo sie wczytac pliku:\n{e}")
            self.log(f"[BLAD WCZYTYWANIA] {e}")
            return
        version = data.get("version", "1.0")
        self.log(f"Wczytywanie projektu wersji {version}...")
        self._apply_project_data(data)
        stamps_data = data.get("stamps", {})
        stamps_loaded = 0
        stamps_failed = []
        for slot in (self.stamp1, self.stamp2):
            stamp_data = stamps_data.get(slot.key)
            if stamp_data is None:
                continue
            file_path = stamp_data.get("file_path")
            if not file_path or not os.path.exists(file_path):
                if file_path:
                    proj_dir = os.path.dirname(path)
                    alt_path = os.path.join(proj_dir, os.path.basename(file_path))
                    if os.path.exists(alt_path):
                        file_path = alt_path
                    else:
                        stamps_failed.append(f"{slot.name}: {os.path.basename(file_path)}")
                continue
            try:
                mesh = trimesh.load(file_path, force="mesh")
                if mesh is None or len(mesh.vertices) == 0:
                    stamps_failed.append(f"{slot.name}: pusty plik")
                    continue
                center = mesh.bounding_box.centroid
                mesh.apply_translation(-center)
                slot.mesh = mesh
                slot.file_path = file_path
                slot.z_extent = get_stamp_extents(mesh)
                slot.transforms = []
                slot.positions = []
                slot.preview_geom_cache = None
                slot.preview_geom_cache_key = None
                slot.position_confirmed = True
                slot.halo_actor = None
                slot.axes_actors = []
                self._cancel_widget(slot)
                x = stamp_data.get("x", 0)
                y = stamp_data.get("y", 0)
                z = stamp_data.get("z", 0)
                rx = stamp_data.get("rx", 0)
                ry = stamp_data.get("ry", 0)
                rz = stamp_data.get("rz", 0)
                slot.base_transform = self._build_transform_from_params(x, y, z, rx, ry, rz)
                slot.anchor_z = z
                slot.anchor_angle_deg = math.degrees(math.atan2(y, x)) if (abs(x) > 1e-9 or abs(y) > 1e-9) else 0.0
                self._set_slot_position_fields(slot, x, y, z, rx, ry, rz)
                self._update_slot_info_label(slot, x, y, z)
                if slot.lbl_file:
                    slot.lbl_file.setText(f"<b>{os.path.basename(file_path)}</b>  ({os.path.getsize(file_path)/1024:.1f} KB)")
                size = mesh.bounding_box.extents
                self.log(f"{slot.name} wczytany z projektu: {size[0]:.1f}x{size[1]:.1f}x{size[2]:.1f} mm")
                stamps_loaded += 1
            except Exception as e:
                stamps_failed.append(f"{slot.name}: {e}")
                self.log(f"[BLAD] {slot.name}: {e}")
        self._set_busy(True, "Odtwarzanie rury...")
        def build():
            return build_pipe(self.spin_od.value(), self.spin_wall.value(), self.spin_len.value(), PREVIEW_SECTIONS)
        worker = ComputeWorker(build)
        def on_pipe_ready(pipe_mesh):
            self.pipe_mesh = pipe_mesh
            self.result_mesh = None
            self.btn_export.setEnabled(False)
            for slot in (self.stamp1, self.stamp2):
                slot.transforms = []
                slot.positions = []
                self._cancel_widget(slot)
                if slot.mesh is not None and slot.base_transform is None:
                    slot.base_transform = self.compute_default_base_transform(slot)
            self.update_plotter(reset_cam=True)
            self._set_busy(False)
            msg = f"Projekt wczytany: {path}\n"
            msg += f"Wczytane stemple: {stamps_loaded}\n"
            if stamps_failed:
                msg += f"Nie udalo sie wczytac: {', '.join(stamps_failed)}"
            self.log(msg)
            QMessageBox.information(self, "Projekt wczytany", msg)
            self._last_project_path = path
            self.lbl_project_path.setText(f"Wczytano: {path}")
            self.update_status()
        worker.finished_ok.connect(on_pipe_ready)
        worker.finished_err.connect(self._on_worker_error)
        worker.finished.connect(lambda: self._set_busy(False))
        self._active_worker = worker
        worker.start()

    def compute_default_base_transform(self, slot):
        wall = self.spin_wall.value()
        od = self.spin_od.value()
        r_inner = max(0.0, od / 2.0 - wall - 0.5)
        z0 = 0.0
        ang0_deg = 0.0
        ang0 = math.radians(ang0_deg)
        R = trimesh.transformations.rotation_matrix(ang0, [0, 0, 1])
        T = trimesh.transformations.translation_matrix([r_inner * math.cos(ang0), r_inner * math.sin(ang0), z0])
        slot.anchor_z = z0
        slot.anchor_angle_deg = ang0_deg
        base = T @ R
        x, y, z, rx, ry, rz = self._decompose_transform(base)
        self._set_slot_position_fields(slot, x, y, z, rx, ry, rz)
        return base

    def apply_manual_position(self, slot):
        if self._syncing_ui or slot.mesh is None:
            return
        x = slot.spin_x.value()
        y = slot.spin_y.value()
        z = slot.spin_z.value()
        rx = slot.spin_rx.value()
        ry = slot.spin_ry.value()
        rz = slot.spin_rz.value()
        slot.base_transform = self._build_transform_from_params(x, y, z, rx, ry, rz)
        slot.anchor_z = z
        slot.anchor_angle_deg = math.degrees(math.atan2(y, x)) if (abs(x) > 1e-9 or abs(y) > 1e-9) else 0.0
        slot.transforms = []
        slot.positions = []
        slot.position_confirmed = False
        if slot.spin_r is not None:
            self._syncing_ui = True
            try:
                slot.spin_r.setValue(math.hypot(x, y))
            finally:
                self._syncing_ui = False
        self._update_slot_info_label(slot, x, y, z)
        if self.active_widget_slot is slot:
            self._cancel_widget(slot)
        self.update_plotter()
        self.log(f"{slot.name}: pozycja ustawiona parametrami "
                 f"(x={x:.1f}, y={y:.1f}, z={z:.1f}, rx={rx:.1f}st, ry={ry:.1f}st, rz={rz:.1f}st).")
        self.update_status()

    def apply_radius_change(self, slot):
        if self._syncing_ui or slot.mesh is None:
            return
        r = slot.spin_r.value()
        x_old = slot.spin_x.value()
        y_old = slot.spin_y.value()
        angle = math.atan2(y_old, x_old) if (abs(x_old) > 1e-9 or abs(y_old) > 1e-9) else 0.0
        new_x = r * math.cos(angle)
        new_y = r * math.sin(angle)
        self._syncing_ui = True
        try:
            slot.spin_x.setValue(new_x)
            slot.spin_y.setValue(new_y)
        finally:
            self._syncing_ui = False
        self.apply_manual_position(slot)

    def _cancel_widget(self, slot):
        if slot.widget is not None:
            try:
                slot.widget.remove()
            except:
                pass
            slot.widget = None
        try:
            self.plotter.remove_actor(slot.live_name, render=False)
        except:
            pass
        slot.actor = None
        try:
            self.plotter.remove_actor(slot.halo_name, render=False)
        except:
            pass
        slot.halo_actor = None
        for name in slot.axes_names:
            try:
                self.plotter.remove_actor(name, render=False)
            except:
                pass
        slot.axes_actors = []
        if self.active_widget_slot is slot:
            self.active_widget_slot = None

    def reset_stamp_position(self, slot):
        if slot.mesh is None:
            return
        self._cancel_widget(slot)
        slot.base_transform = self.compute_default_base_transform(slot)
        slot.transforms = []
        slot.positions = []
        slot.position_confirmed = True
        self.update_plotter()
        self.log(f"{slot.name}: pozycja zresetowana do domyślnej.")
        self.update_status()

    def start_stamp_widget(self, slot):
        if slot.mesh is None:
            QMessageBox.warning(self, "Brak danych", "Najpierw wczytaj stempel.")
            return
        if self.active_widget_slot is not None and self.active_widget_slot is not slot:
            self.confirm_stamp_position(self.active_widget_slot)
        if slot.base_transform is None:
            slot.base_transform = self.compute_default_base_transform(slot)
        preview_mesh = slot.mesh.copy()
        preview_mesh.apply_transform(slot.base_transform)
        self._cancel_widget(slot)
        try:
            self.plotter.remove_actor(slot.preview_name, render=False)
        except:
            pass
        slot.actor = self.plotter.add_mesh(pv.wrap(preview_mesh), color=slot.color, name=slot.live_name)
        halo_mesh = self._build_halo_mesh(slot)
        if halo_mesh is not None:
            slot.halo_actor = self.plotter.add_mesh(
                halo_mesh, style='wireframe', color=slot.color,
                opacity=0.25, line_width=1, name=slot.halo_name
            )
            slot.halo_actor.user_matrix = np.eye(4)
        axes_meshes = self._build_axes_meshes(slot)
        axes_colors = ['red', 'green', 'blue']
        for mesh, color, name in zip(axes_meshes, axes_colors, slot.axes_names):
            actor = self.plotter.add_mesh(
                mesh, color=color, opacity=0.85,
                line_width=4, name=name
            )
            actor.user_matrix = np.eye(4)
            slot.axes_actors.append(actor)
        self._update_stamp_helpers(slot, np.eye(4))
        slot.widget = self.plotter.add_affine_transform_widget(
            slot.actor, scale=2.0,
            interact_callback=lambda um, s=slot: self._on_widget_interact(s, um),
            release_callback=lambda um, s=slot: self._on_widget_release(s, um)
        )
        self.active_widget_slot = slot
        self._center_camera_on_stamp(slot)
        slot.position_confirmed = False
        self._update_slot_info_label(slot, slot.spin_x.value(), slot.spin_y.value(), slot.spin_z.value())
        self.plotter.render()
        self.log(f"{slot.name}: widget aktywny - strzalki + obrot. Halo + osie XYZ widoczne.")
        self.update_status()

    def _center_camera_on_stamp(self, slot):
        if slot.actor is None or slot.mesh is None:
            return
        stamp_mesh = slot.mesh.copy()
        if slot.base_transform is not None:
            stamp_mesh.apply_transform(slot.base_transform)
        extra = getattr(slot.actor, "user_matrix", None)
        if extra is not None:
            extra = np.array(extra)
            stamp_mesh.apply_transform(extra)
        b = stamp_mesh.bounds
        center = [(b[0][i] + b[1][i]) / 2.0 for i in range(3)]
        try:
            self.plotter.camera.focal_point = center
            size = max(b[1][i] - b[0][i] for i in range(3))
            distance = size * 3
            self.plotter.camera.position = [center[0] + distance, center[1] + distance, center[2] + distance/2]
            self.plotter.renderer.ResetCameraClippingRange()
        except Exception:
            pass

    def confirm_stamp_position(self, slot):
        if slot.actor is None:
            return
        if slot.base_transform is None:
            slot.base_transform = self.compute_default_base_transform(slot)
        extra = getattr(slot.actor, "user_matrix", None)
        if extra is not None:
            extra = np.array(extra)
            slot.base_transform = extra @ slot.base_transform
        slot.transforms = []
        slot.positions = []
        self._cancel_widget(slot)
        x, y, z, rx, ry, rz = self._decompose_transform(slot.base_transform)
        self._set_slot_position_fields(slot, x, y, z, rx, ry, rz)
        slot.position_confirmed = True
        self._update_slot_info_label(slot, x, y, z)
        self.log(f"{slot.name}: pozycja zapisana "
                 f"(x={x:.1f}, y={y:.1f}, z={z:.1f}, rx={rx:.1f}st, ry={ry:.1f}st, rz={rz:.1f}st).")
        self.preview_single(slot)
        self.open_section(self.sec_spiral)
        self.update_status()

    def preview_single(self, slot):
        self.update_plotter()

    def on_load(self, slot):
        path, _ = QFileDialog.getOpenFileName(self, f"Wczytaj {slot.name}", "", "*.stl *.obj *.step")
        if not path:
            return
        try:
            mesh = trimesh.load(path, force="mesh")
            if mesh is None or len(mesh.vertices) == 0:
                QMessageBox.warning(self, "Blad", "Nie udalo sie wczytac pliku.")
                return
            was_watertight = mesh.is_watertight
            mesh = repair_mesh_for_boolean(mesh)
            center = mesh.bounding_box.centroid
            mesh.apply_translation(-center)
            slot.mesh = mesh
            slot.file_path = path
            slot.z_extent = get_stamp_extents(mesh)
            slot.transforms = []
            slot.positions = []
            slot.preview_geom_cache = None
            slot.preview_geom_cache_key = None
            slot.position_confirmed = True
            slot.halo_actor = None
            slot.axes_actors = []
            self._cancel_widget(slot)
            slot.base_transform = self.compute_default_base_transform(slot)
            if slot.lbl_file:
                slot.lbl_file.setText(f"<b>{os.path.basename(path)}</b>  ({os.path.getsize(path)/1024:.1f} KB)")
            size = mesh.bounding_box.extents
            self.log(f"{slot.name} wczytany: {size[0]:.1f}x{size[1]:.1f}x{size[2]:.1f} mm")
            if not was_watertight:
                self.log(f"[UWAGA] {slot.name}: wczytany plik NIE byl szczelny (watertight) - "
                         f"probowano naprawic automatycznie. Stan po naprawie: "
                         f"{'szczelny' if mesh.is_watertight else 'NADAL NIESZCZELNY - to bardzo prawdopodobna przyczyna bledow boolean'}.")
            self.update_plotter()
            self.update_status()
        except Exception as e:
            QMessageBox.critical(self, "Blad", str(e))

    def on_build_pipe(self):
        self._set_busy(True, "Generowanie rury...")
        def build():
            return build_pipe(self.spin_od.value(), self.spin_wall.value(), self.spin_len.value(), PREVIEW_SECTIONS)
        worker = ComputeWorker(build)
        worker.finished_ok.connect(self._on_pipe_built)
        worker.finished_err.connect(self._on_worker_error)
        worker.finished.connect(lambda: self._set_busy(False))
        self._active_worker = worker
        worker.start()

    def _on_pipe_built(self, pipe_mesh):
        self.pipe_mesh = pipe_mesh
        self.result_mesh = None
        self.btn_export.setEnabled(False)
        for slot in (self.stamp1, self.stamp2):
            slot.transforms = []
            slot.positions = []
            self._cancel_widget(slot)
            if slot.mesh is not None:
                slot.base_transform = self.compute_default_base_transform(slot)
        self.update_plotter(reset_cam=True)
        self.log("Rura wygenerowana.")
        self.open_section(self.sec_stamps)
        self.update_status()

    def update_plotter(self, reset_cam=False):
        if getattr(self.plotter.camera, "position", None) is not None:
            cam_pos = self.plotter.camera.position
            cam_fp = self.plotter.camera.focal_point
            cam_up = self.plotter.camera.up
        else:
            cam_pos = cam_fp = cam_up = None
        self.plotter.clear()
        if self.result_mesh is not None:
            self.plotter.add_mesh(
                pv.wrap(self.result_mesh),
                opacity=self.spin_pipe_opacity.value(),
                color="lightgrey",
                show_edges=self.chk_pipe_edges.isChecked(),
            )
        else:
            if self.pipe_mesh:
                self.plotter.add_mesh(
                    pv.wrap(self.pipe_mesh),
                    opacity=self.spin_pipe_opacity.value(),
                    color="lightgrey",
                    show_edges=self.chk_pipe_edges.isChecked(),
                )
            for slot in (self.stamp1, self.stamp2):
                self._show_stamp_preview(slot)
        if reset_cam:
            self.plotter.reset_camera()
            self._center_camera_on_pipe(reset_zoom=True)
        else:
            if cam_pos is not None:
                self.plotter.camera.position = cam_pos
                self.plotter.camera.focal_point = cam_fp
                self.plotter.camera.up = cam_up
        self.update_status()
        self.plotter.render()

    def _center_camera_on_pipe(self, reset_zoom=False):
        if not self.pipe_mesh:
            return
        b = self.pipe_mesh.bounds
        center = [(b[0][i] + b[1][i]) / 2.0 for i in range(3)]
        try:
            if reset_zoom:
                self.plotter.reset_camera()
            self.plotter.camera.focal_point = center
            self.plotter.renderer.ResetCameraClippingRange()
        except Exception:
            pass

    def center_camera_button(self):
        self._center_camera_on_pipe(reset_zoom=False)
        self.plotter.render()
        self.log("Widok wysrodkowany na rurze.")

    def _get_preview_stamp_geometry(self, slot, max_faces=300):
        if slot.mesh is None:
            return None
        if len(slot.mesh.faces) <= max_faces:
            return pv.wrap(slot.mesh)
        if slot.preview_geom_cache is not None and slot.preview_geom_cache_key == id(slot.mesh):
            return slot.preview_geom_cache
        stamp_pv = pv.wrap(slot.mesh)
        try:
            simplified = stamp_pv.decimate_pro(0.95, preserve_topology=True)
        except Exception:
            simplified = stamp_pv
        slot.preview_geom_cache = simplified
        slot.preview_geom_cache_key = id(slot.mesh)
        return simplified

    def _show_stamp_preview(self, slot):
        try:
            self.plotter.remove_actor(slot.preview_name, render=False)
        except:
            pass
        if slot.mesh is None:
            return
        if self.active_widget_slot is slot:
            return
        if slot.transforms:
            transforms = slot.transforms
        elif slot.base_transform is not None:
            transforms = [slot.base_transform]
        else:
            return
        stamp_pv = self._get_preview_stamp_geometry(slot)
        if not stamp_pv:
            return
        instances = [stamp_pv.transform(T, inplace=False) for T in transforms]
        combined = instances[0] if len(instances) == 1 else pv.merge(instances)
        self.plotter.add_mesh(combined, color=slot.color, name=slot.preview_name)

    def _validate_pattern_params(self, n_active_slots=1):
        pipe_len = self.spin_len.value()
        rows = self.spin_rows.value()
        count = self.spin_count.value()

        if pipe_len > MAX_PIPE_LENGTH_MM:
            QMessageBox.warning(
                self, "Za dluga rura",
                f"Maksymalna dlugosc rury to {MAX_PIPE_LENGTH_MM} mm.\n"
                f"Zmniejsz wartosc w sekcji '1. Rura'."
            )
            return False

        if count > MAX_STAMPS_PER_ROW:
            QMessageBox.warning(
                self, "Za duzo stempli na rzad",
                f"Maksymalna liczba stempli na rzad to {MAX_STAMPS_PER_ROW}.\n"
                f"Zmniejsz wartosc w sekcji '3. Szyk Spiralny'."
            )
            return False

        total_stamps = rows * count * max(n_active_slots, 1)
        if total_stamps > MAX_TOTAL_STAMPS_HARD:
            QMessageBox.critical(
                self, "Zbyt duzy szyk",
                f"Laczna liczba stempli ({total_stamps}) przekracza bezpieczny limit "
                f"({MAX_TOTAL_STAMPS_HARD}).\nZmniejsz liczbe rzedow lub stempli na rzad, "
                f"aby uniknac zawieszenia lub awarii aplikacji."
            )
            return False

        if total_stamps > MAX_TOTAL_STAMPS_WARN:
            reply = QMessageBox.question(
                self, "Duzy szyk - potwierdz",
                f"Laczna liczba stempli do przetworzenia: {total_stamps}.\n"
                f"To duzo - operacja moze potrwac dlugo i zuzyc sporo pamieci RAM.\n"
                f"Czy na pewno kontynuowac?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No
            )
            if reply != QMessageBox.Yes:
                return False

        return True

    def preview(self):
        active_slots = [s for s in (self.stamp1, self.stamp2) if s.mesh is not None]
        if not active_slots or not self.pipe_mesh:
            self.log("Brak stempla (przynajmniej jednego) lub rury.")
            return
        if not self._validate_pattern_params(n_active_slots=len(active_slots)):
            return
        for slot in active_slots:
            if slot.base_transform is None:
                slot.base_transform = self.compute_default_base_transform(slot)
        self._set_busy(True, "Generuje podglad...")
        pipe_len = self.spin_len.value()
        od = self.spin_od.value()
        pitch = self.spin_pitch.value()
        rows = self.spin_rows.value()
        count = self.spin_count.value()
        row_angle_offset = self.spin_row_angle_offset.value()
        row_z_offset = self.spin_row_z_offset.value()
        top_margin = self.spin_top_margin.value()
        slot_inputs = [(s.key, s.mesh, s.anchor_z, s.anchor_angle_deg, s.base_transform) for s in active_slots]
        def compute_preview():
            results = {}
            for key, mesh, anchor_z, anchor_angle_deg, base_transform in slot_inputs:
                transforms, positions = compute_all_transforms(
                    mesh, pipe_len, od, pitch, rows, count,
                    row_angle_offset, row_z_offset, top_margin,
                    anchor_z, anchor_angle_deg, base_transform)
                results[key] = (transforms, positions)
            return results
        worker = ComputeWorker(compute_preview)
        worker.finished_ok.connect(self._on_preview_ready)
        worker.finished_err.connect(self._on_worker_error)
        worker.finished.connect(lambda: self._set_busy(False))
        self._active_worker = worker
        worker.start()

    def _on_preview_ready(self, results):
        total = 0
        for slot in (self.stamp1, self.stamp2):
            if slot.key in results:
                slot.transforms, slot.positions = results[slot.key]
                total += len(slot.transforms)
        self.update_plotter()
        self.log(f"Podglad gotowy: {total} stempli lacznie.")
        self.open_section(self.sec_actions)
        self.update_status()

    def execute(self):
        active_slots = [s for s in (self.stamp1, self.stamp2) if s.mesh is not None]
        if not active_slots or not self.pipe_mesh:
            self.log("Brak danych (wczytaj przynajmniej jeden stempel i wygeneruj rure).")
            return
        if not self._validate_pattern_params(n_active_slots=len(active_slots)):
            return
        for slot in active_slots:
            if slot.base_transform is None:
                slot.base_transform = self.compute_default_base_transform(slot)
        self.btn_export.setEnabled(False)
        modes_desc = " | ".join(
            f"{s.name}: {'UNION' if s.chk_union.isChecked() else 'DIFFERENCE'}" for s in active_slots
        )
        self._set_busy(True, f"TRWA OBLICZANIE ({modes_desc})...")
        od = self.spin_od.value()
        wall = self.spin_wall.value()
        length = self.spin_len.value()
        pitch = self.spin_pitch.value()
        rows = self.spin_rows.value()
        count = self.spin_count.value()
        row_angle_offset = self.spin_row_angle_offset.value()
        row_z_offset = self.spin_row_z_offset.value()
        top_margin = self.spin_top_margin.value()
        n_segments = self.spin_segments.value()
        slot_params = [
            dict(
                name=s.name,
                mesh=s.mesh,
                base_transform=s.base_transform,
                anchor_z=s.anchor_z,
                anchor_angle_deg=s.anchor_angle_deg,
                z_extent=s.z_extent,
                union_mode=s.chk_union.isChecked(),
            )
            for s in active_slots
        ]
        def compute_perforation(progress_callback=None):
            pipe_bool = build_pipe(od, wall, length, BOOL_SECTIONS)
            current = pipe_bool
            n = len(slot_params)
            stats_lock = threading.Lock()
            all_stats = {}
            for i, sp in enumerate(slot_params):
                transforms, _ = compute_all_transforms(
                    sp["mesh"], length, od, pitch, rows, count,
                    row_angle_offset, row_z_offset, top_margin,
                    sp["anchor_z"], sp["anchor_angle_deg"], sp["base_transform"])
                def seg_progress(c, t, i=i, n=n):
                    if progress_callback:
                        frac = (i + (c / max(t, 1))) / n
                        progress_callback(5 + int(90 * frac), 100)
                slot_stats = {'total': 0, 'noop': 0, 'failed': 0, 'total_assigned': 0}
                current = perforate_pipe_with_stamp(
                    current, sp["mesh"], transforms, sp["z_extent"], n_segments,
                    sp["union_mode"], seg_progress, slot_stats, stats_lock)
                slot_stats['n_transforms'] = len(transforms)
                all_stats[sp["name"]] = slot_stats
                if current is None:
                    break
            if progress_callback:
                progress_callback(100, 100)
            return current, all_stats
        worker = ComputeWorker(compute_perforation)
        worker.finished_ok.connect(self._on_execute_ready)
        worker.finished_err.connect(self._on_worker_error)
        worker.progress.connect(self._update_progress)
        worker.finished.connect(lambda: self._set_busy(False))
        self._active_worker = worker
        worker.start()

    def _on_execute_ready(self, result):
        result_mesh, all_stats = result
        self.result_mesh = result_mesh
        if result_mesh and len(result_mesh.vertices) > 0:
            self.btn_export.setEnabled(True)
            self.update_plotter(reset_cam=False)
            self.log("Zakonczono - wynik gotowy do eksportu.")
            self._log_perforation_stats(all_stats)
            self.update_status()
        else:
            self.log("Blad: pusty wynik.")
            self._log_perforation_stats(all_stats)

    def _log_perforation_stats(self, all_stats):
        for name, st in (all_stats or {}).items():
            n_transforms = st.get('n_transforms', 0)
            total_assigned = st.get('total_assigned', 0)
            noop = st.get('noop', 0)
            failed = st.get('failed', 0)
            ok = max(0, st.get('total', 0) - noop - failed)
            seg_errors = st.get('segment_errors', [])
            if total_assigned == 0 and n_transforms > 0:
                self.log(f"[UWAGA] {name}: wygenerowano {n_transforms} pozycji, ale ZADNA nie zostala "
                         f"przypisana do zadnego segmentu rury - stempel jest poza zasiegiem Z rury "
                         f"(sprawdz dlugosc rury / margines gorny / pozycje stempla).")
                continue
            self.log(f"{name}: {ok}/{total_assigned} stempli poprawnie naniesionych.")
            if noop > 0:
                self.log(f"[UWAGA] {name}: {noop} stempli przeszlo operacje boolean BEZ BLEDU, "
                         f"ale nie zmienilo geometrii rury - stempel prawdopodobnie nie dotyka "
                         f"sciany rury w tym miejscu (zle pozycjonowanie / za maly promien / "
                         f"zla orientacja stempla wzgledem osi promieniowej).")
            if failed > 0:
                self.log(f"[BLAD] {name}: {failed} stempli zakonczylo sie bledem silnika boolean "
                         f"(pominieto, nie zostaly naniesione).")
                for err_msg in st.get('error_samples', []):
                    self.log(f"    -> {err_msg}")
            for msg in seg_errors:
                self.log(f"[BLAD] {name}: {msg}")

    def export_result(self):
        if not self.result_mesh:
            QMessageBox.warning(self, "Brak wyniku", "Wykonaj operacje najpierw.")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Zapisz", "", "STL (*.stl);;STEP (*.step)")
        if not path:
            return
        try:
            self.result_mesh.export(path)
            self.log(f"Zapisano: {path}")
            QMessageBox.information(self, "Sukces", f"Zapisano do:\n{path}")
        except Exception as e:
            QMessageBox.critical(self, "Blad", str(e))

    def _on_worker_error(self, msg):
        self.log(f"[BLAD] {msg}")
        QMessageBox.critical(self, "Blad", msg)

if __name__ == "__main__":
    app = QApplication(sys.argv)
    w = MainWindow()
    w.show()
    sys.exit(app.exec())