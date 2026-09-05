# -*- coding: utf-8 -*-
"""Widgety equalizera dla zakładki 3. Deformacja."""

from __future__ import annotations

from PySide6.QtCore import Qt, QRect, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from shared_core import (
    DARK_ACCENT_BLUE,
    DARK_ACCENT_CYAN,
    DARK_ACCENT_ORANGE,
    DARK_BG,
    DARK_BORDER,
    DARK_CARD,
    DARK_INPUT_BG,
    DARK_PANEL,
    DARK_TEXT,
    DARK_TEXT_DIM,
)

PCT_MIN: int = 0
PCT_MAX: int = 300
PCT_DEFAULT: int = 100
DEFAULT_BAR_COUNT: int = 10


class _BarArea(QWidget):
    valueChanged = Signal(int, int)
    editFinished = Signal()
    hovered = Signal(int)

    def __init__(self, n_bars: int = DEFAULT_BAR_COUNT, parent=None):
        super().__init__(parent)
        self.n_bars = max(1, int(n_bars))
        self.values = [PCT_DEFAULT] * self.n_bars
        self._drag_idx = None
        self.setMinimumHeight(76)
        self.setCursor(Qt.CrossCursor)
        self.setMouseTracking(True)

    def set_value(self, idx: int, pct: int) -> None:
        if idx < 0 or idx >= self.n_bars:
            return
        pct = max(PCT_MIN, min(PCT_MAX, int(pct)))
        if self.values[idx] == pct:
            return
        self.values[idx] = pct
        self.update()
        self.valueChanged.emit(idx, pct)

    def get_value(self, idx: int) -> int:
        if idx < 0 or idx >= self.n_bars:
            return PCT_DEFAULT
        return int(self.values[idx])

    def get_all_values(self) -> list[int]:
        return [int(v) for v in self.values]

    def set_all_values(self, pcts: list[int]) -> None:
        if not pcts:
            return
        self.values = [max(PCT_MIN, min(PCT_MAX, int(v))) for v in pcts[: self.n_bars]]
        while len(self.values) < self.n_bars:
            self.values.append(PCT_DEFAULT)
        self.update()

    def _bar_rect(self, idx: int) -> QRect:
        if idx < 0 or idx >= self.n_bars:
            return QRect()
        width = self.width()
        height = self.height()
        margin = 4
        usable_width = max(1, width - margin * 2)
        point_x = margin + (usable_width * idx / max(1, self.n_bars - 1))
        bar_w = 6
        left = int(round(point_x - bar_w / 2))
        top = margin
        rect_h = max(10, height - margin * 2 - 8)
        return QRect(left, top, bar_w, rect_h)

    def _point(self, idx: int) -> tuple[float, float]:
        rect = self.contentsRect()
        margin = 7
        x = margin + (max(1, rect.width() - margin * 2) * idx / max(1, self.n_bars - 1))
        y = rect.bottom() - margin - ((self.values[idx] - PCT_MIN) / float(PCT_MAX - PCT_MIN)) * max(1, rect.height() - margin * 2 - 8)
        return float(x), float(y)

    def _pct_from_y(self, y: int) -> int:
        rect = self.contentsRect()
        if rect.height() <= 0:
            return PCT_DEFAULT
        margin = 4
        plot_height = max(1, rect.height() - margin * 2 - 8)
        inner_y = max(0, min(plot_height, y - rect.top() - margin))
        normalized = inner_y / float(plot_height)
        pct = int(round(PCT_MAX - normalized * (PCT_MAX - PCT_MIN)))
        return max(PCT_MIN, min(PCT_MAX, pct))

    def _hit_bar(self, x: int) -> int | None:
        rect = self.contentsRect()
        margin = 4
        usable_width = max(1, rect.width() - margin * 2)
        position = (x - margin) / float(usable_width) * max(1, self.n_bars - 1)
        idx = int(round(position))
        return max(0, min(self.n_bars - 1, idx)) if -0.4 <= position <= self.n_bars - 0.6 else None

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), QColor(DARK_PANEL))

        rect = self.contentsRect()
        margin = 4
        ref_y = int(rect.bottom() - margin - ((PCT_DEFAULT - PCT_MIN) / float(PCT_MAX - PCT_MIN)) * (rect.height() - margin * 2 - 8))
        pen = QPen(QColor(DARK_ACCENT_CYAN), 1, Qt.DashLine)
        painter.setPen(pen)
        painter.drawLine(rect.left() + margin, ref_y, rect.right() - margin, ref_y)

        points = [self._point(idx) for idx in range(self.n_bars)]
        curve = QPainterPath()
        curve.moveTo(*points[0])
        for x, y in points[1:]:
            curve.lineTo(x, y)
        painter.setPen(QPen(QColor(DARK_ACCENT_CYAN), 2))
        painter.drawPath(curve)
        # odstęp między punktami ≈ 2.5 × szerokość punktu
        spacing = max(1.0, (rect.width() - margin * 2) / max(1, self.n_bars - 1))
        marker_d = max(3, min(8, int(round(spacing / 3.5))))
        radius = marker_d / 2.0
        for idx, (x, y) in enumerate(points):
            value = self.values[idx]
            fill_color = DARK_ACCENT_ORANGE if value > PCT_DEFAULT else DARK_ACCENT_BLUE if value < PCT_DEFAULT else DARK_ACCENT_CYAN
            painter.setPen(QPen(QColor(DARK_BG), 1))
            painter.setBrush(QColor(fill_color))
            painter.drawEllipse(int(round(x - radius)), int(round(y - radius)), marker_d, marker_d)

        painter.end()

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        x = event.x()
        y = event.y()
        idx = self._hit_bar(x)
        if idx is None:
            return
        self._drag_idx = idx
        pct = self._pct_from_y(y)
        self.set_value(idx, pct)

    def mouseMoveEvent(self, event):
        if event.buttons() == Qt.LeftButton and self._drag_idx is not None:
            pct = self._pct_from_y(event.y())
            self.set_value(self._drag_idx, pct)
            return
        idx = self._hit_bar(event.x())
        self.hovered.emit(idx if idx is not None else -1)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_idx = None
            self.editFinished.emit()

    def enterEvent(self, event):
        self.setCursor(Qt.CrossCursor)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.unsetCursor()
        self.hovered.emit(-1)
        super().leaveEvent(event)


class _SizeHistogram(QWidget):
    """Mini-histogram rozmiarów przekrojów (mm) dla sektorów jednej osi."""

    hovered = Signal(int)

    def __init__(self, n_bars: int = DEFAULT_BAR_COUNT, parent=None):
        super().__init__(parent)
        self.n_bars = max(1, int(n_bars))
        self.sizes: list[float] | None = None
        self._hover = -1
        self.setFixedHeight(24)
        self.setMouseTracking(True)
        self.setToolTip("Rozmiar przekroju sektora w mm (najszerszy wymiar, jak suwmiarką)")

    def set_sizes(self, sizes: list[float] | None) -> None:
        self.sizes = [float(v) for v in sizes] if sizes else None
        self._hover = -1
        self.update()

    def _idx_at(self, x: int) -> int:
        width = max(1, self.width())
        idx = int(x / width * self.n_bars)
        return max(0, min(self.n_bars - 1, idx))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(DARK_BG))
        if self.sizes:
            max_v = max(self.sizes) or 1.0
            width = self.width()
            height = self.height()
            bar_w = width / self.n_bars
            for idx, value in enumerate(self.sizes):
                if value <= 0.0:
                    continue
                bar_h = max(1, int((value / max_v) * (height - 6)))
                left = int(idx * bar_w) + 1
                right = int((idx + 1) * bar_w) - 1
                color = DARK_ACCENT_ORANGE if idx == self._hover else DARK_ACCENT_BLUE
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(color))
                painter.drawRect(left, height - 3 - bar_h, max(1, right - left), bar_h)
            painter.setPen(QPen(QColor(DARK_BORDER), 1))
            painter.drawLine(0, height - 2, width, height - 2)
        painter.end()

    def mouseMoveEvent(self, event):
        idx = self._idx_at(event.x())
        if idx != self._hover:
            self._hover = idx
            self.update()
            self.hovered.emit(idx)

    def leaveEvent(self, event):
        if self._hover != -1:
            self._hover = -1
            self.update()
            self.hovered.emit(-1)
        super().leaveEvent(event)


class AxisEqualizer(QWidget):
    valueChanged = Signal(int, int)
    editFinished = Signal()

    def __init__(self, axis_label: str, n_bars: int = DEFAULT_BAR_COUNT, parent=None):
        super().__init__(parent)
        self.axis_label = axis_label
        self._suppress = False
        self.n_bars = max(1, int(n_bars))
        self.section_sizes: list[float] | None = None

        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(4, 4, 4, 4)
        self.layout.setSpacing(2)

        header = QHBoxLayout()
        title = QLabel(axis_label)
        title.setStyleSheet(f"color: {DARK_TEXT}; font-weight: bold; font-size: 12px;")
        header.addWidget(title)
        self.size_label = QLabel("")
        self.size_label.setStyleSheet(f"color: {DARK_TEXT_DIM}; font-size: 10px;")
        header.addWidget(self.size_label)
        header.addStretch()
        self.preset_combo = QComboBox()
        self.preset_combo.addItems([label for label, _ in self._preset_items()])
        self.preset_combo.setStyleSheet(f""
            "QComboBox {{ background-color: {DARK_INPUT_BG}; color: {DARK_TEXT}; border: 1px solid {DARK_BORDER}; border-radius: 4px; padding: 2px 8px; min-width: 120px; }}"
            "QComboBox::drop-down {{ border: none; }}"
        )
        self.preset_combo.currentIndexChanged.connect(self._on_preset)
        header.addWidget(self.preset_combo)
        self.layout.addLayout(header)

        self.histogram = _SizeHistogram(self.n_bars)
        self.histogram.hovered.connect(self._on_size_hovered)
        self.layout.addWidget(self.histogram)

        self.bar_area = _BarArea(self.n_bars)
        self.bar_area.valueChanged.connect(self._on_bar_changed)
        self.bar_area.editFinished.connect(self._on_edit_finished)
        self.bar_area.hovered.connect(self._on_size_hovered)
        self.layout.addWidget(self.bar_area)

        self.spin_boxes = []
        row = QHBoxLayout()
        row.setSpacing(1)
        for idx in range(self.n_bars):
            spin = QSpinBox()
            spin.setRange(PCT_MIN, PCT_MAX)
            spin.setValue(PCT_DEFAULT)
            spin.setButtonSymbols(QSpinBox.NoButtons)
            spin.setStyleSheet(f""
                "QSpinBox {{ background-color: {DARK_INPUT_BG}; color: {DARK_TEXT}; border: 1px solid {DARK_BORDER}; border-radius: 3px; min-height: 18px; padding: 0px 2px; max-width: 45px; }}"
                "QSpinBox::up-button, QSpinBox::down-button {{ width: 0px; }}"
            )
            spin.setAlignment(Qt.AlignCenter)
            spin.valueChanged.connect(lambda value, i=idx: self._on_spinbox_changed(i, int(value)))
            row.addWidget(spin)
            self.spin_boxes.append(spin)
        self.layout.addLayout(row)

        self.setStyleSheet(f"background-color: {DARK_BG}; border: 1px solid {DARK_BORDER}; border-radius: 8px;")

    @staticmethod
    def _preset_items():
        return [
            ("Flat", "flat"),
            ("Ramp Up", "ramp_up"),
            ("Ramp Down", "ramp_down"),
            ("Bell", "bell"),
            ("Inv Bell", "inv_bell"),
        ]

    def profile(self) -> list[float]:
        return [float(v) / 100.0 for v in self.percentages()]

    def percentages(self) -> list[int]:
        return self.bar_area.get_all_values()

    def set_section_sizes(self, sizes: list[float] | None) -> None:
        """Ustawia rozmiary przekrojów (mm) pokazywane na histogramie i etykiecie."""
        self.section_sizes = [float(v) for v in sizes] if sizes else None
        self.histogram.set_sizes(self.section_sizes)
        self._update_size_label(-1)

    def _on_size_hovered(self, idx: int) -> None:
        self._update_size_label(idx)

    def _update_size_label(self, idx: int, pct: int | None = None) -> None:
        if not self.section_sizes or idx < 0 or idx >= len(self.section_sizes):
            self.size_label.setText("")
            return
        base = self.section_sizes[idx]
        if base <= 0.0:
            self.size_label.setText(f"#{idx + 1}: -")
            return
        if pct is None:
            self.size_label.setText(f"#{idx + 1}: Ø {base:.1f} mm")
        else:
            self.size_label.setText(f"#{idx + 1}: Ø {base:.1f} -> {base * pct / 100.0:.1f} mm")

    def set_percentages(self, pcts: list[int], emit: bool = True) -> None:
        if len(pcts) != self.n_bars:
            pcts = list(pcts[: self.n_bars]) + [PCT_DEFAULT] * max(0, self.n_bars - len(pcts))
        values = [max(PCT_MIN, min(PCT_MAX, int(v))) for v in pcts]
        self._suppress = True
        self.bar_area.set_all_values(values)
        for idx, value in enumerate(values):
            if self.spin_boxes[idx].value() != value:
                self.spin_boxes[idx].setValue(value)
        self._suppress = False
        if emit:
            self.valueChanged.emit(0, values[0]) if False else None
            self.editFinished.emit()

    def reset(self, emit: bool = True) -> None:
        self._suppress = True
        self.preset_combo.setCurrentIndex(0)
        self._suppress = False
        self.set_percentages([PCT_DEFAULT] * self.n_bars, emit=emit)

    def _on_preset(self, index: int) -> None:
        if index < 0 or self._suppress:
            return
        key = self._preset_items()[index][1]
        if key == "flat":
            values = [PCT_DEFAULT] * self.n_bars
        else:
            values = self._preset_values(key)
        self.set_percentages(values, emit=True)

    def _preset_values(self, key: str) -> list[int]:
        base = {
            "flat": [1.0] * self.n_bars,
            "ramp_up": [1.0 + (i / max(1, self.n_bars - 1)) for i in range(self.n_bars)],
            "ramp_down": [1.0 + ((self.n_bars - 1 - i) / max(1, self.n_bars - 1)) for i in range(self.n_bars)],
            "bell": [max(0.2, 1.0 + 1.0 * (1.0 - ((i / max(1, self.n_bars - 1)) - 0.5) ** 2 * 4.0)) for i in range(self.n_bars)],
            "inv_bell": [max(0.2, 1.0 + 1.0 * (((i / max(1, self.n_bars - 1)) - 0.5) ** 2 * 4.0)) for i in range(self.n_bars)],
        }
        vals = []
        for v in base.get(key, [1.0] * self.n_bars):
            vals.append(max(PCT_MIN, min(PCT_MAX, int(round(v * 100.0)))))
        return vals

    def _on_bar_changed(self, idx: int, pct: int) -> None:
        if self._suppress:
            return
        self._suppress = True
        if idx < len(self.spin_boxes):
            self.spin_boxes[idx].setValue(pct)
        self._suppress = False
        self._update_size_label(idx, pct)
        self.valueChanged.emit(idx, pct)

    def _on_spinbox_changed(self, idx: int, pct: int) -> None:
        if self._suppress:
            return
        self._suppress = True
        self.bar_area.set_value(idx, pct)
        self._suppress = False
        self._update_size_label(idx, pct)
        self.valueChanged.emit(idx, pct)

    def _on_edit_finished(self) -> None:
        self.editFinished.emit()


__all__ = ["PCT_MIN", "PCT_MAX", "PCT_DEFAULT", "AxisEqualizer", "_BarArea"]
