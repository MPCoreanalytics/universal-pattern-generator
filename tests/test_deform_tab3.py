import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QWidget

app = QApplication.instance() or QApplication([])

from deform_mode import DeformModeTab
import main


class DummyPlotter(QWidget):
    def __init__(self, *args, **kwargs):
        super().__init__()
        self.actors = []

    def set_background(self, *args, **kwargs):
        pass

    def remove_actor(self, *args, **kwargs):
        pass

    def render(self, *args, **kwargs):
        pass

    def add_mesh(self, *args, **kwargs):
        pass

    def add_text(self, *args, **kwargs):
        pass

    def remove_scalar_bar(self, *args, **kwargs):
        pass


def test_deform_tab_exists_and_main_has_three_tabs():
    original = main.QtInteractor
    try:
        main.QtInteractor = DummyPlotter
        window = main.MainWindow()
    finally:
        main.QtInteractor = original

    assert window.mode_tabs.count() == 3
    assert window.mode_tabs.tabText(2) == "3. Deformacja"
    assert hasattr(window, "deform_mode_tab")
    assert isinstance(window.deform_mode_tab, DeformModeTab)
