import os
import unittest
from typing import Any, cast
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel, QMainWindow, QToolButton

from lightshow.gui.main_window import UIManager
from lightshow.gui.theme import LIGHT, UE_DARK, style
from lightshow.gui.utils.ui_signals import ui_signals


class Panel:
    def create_qt_ui(self, layout):
        layout.addWidget(QLabel("Panel content"))


class Window(QMainWindow):
    _create_menu = UIManager._create_menu
    _make_dock = UIManager._make_dock
    _switch_workspace = UIManager._switch_workspace
    _show_settings_dialog = lambda self: None
    _show_about_dialog = lambda self: None


class DockLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app = QApplication.instance() or QApplication([])
        assert isinstance(app, QApplication)
        cls.app = app

    def test_panels_are_dockable_and_can_be_reopened(self):
        window = cast(Any, Window())
        window.logger = type("Logger", (), {"info": lambda *args: None})()
        window.audio_panel = Panel()
        window.devices_panel = Panel()
        window.device_details = Panel()
        window.manual_packets = Panel()
        window.stats_panel = Panel()

        with patch("lightshow.gui.main_window.style.install"):
            UIManager._setup_ui(window)

        window.show()
        self.app.processEvents()
        docks = window.dock_manager.dockWidgetsMap()
        self.assertEqual(
            set(docks),
            {"audio", "devices", "device_details", "manual_packets", "statistics"},
        )
        dock = docks["devices"]
        dock.toggleView(False)
        self.assertTrue(dock.isClosed())
        dock.toggleViewAction().trigger()
        self.assertFalse(dock.isClosed())
        dock.toggleView(False)
        ui_signals.selection.workspace.connect(window._switch_workspace)
        try:
            window.mode_bar.findChild(QToolButton, "showModeButton").click()
            self.assertIs(window.workspaces.currentWidget(), window.show_workspace)
            self.assertFalse(window.dock_manager.isVisible())
            window.mode_bar.findChild(QToolButton, "liveModeButton").click()
            self.assertIs(window.workspaces.currentWidget(), window.dock_manager)
            self.assertTrue(dock.isClosed())
        finally:
            ui_signals.selection.workspace.disconnect(window._switch_workspace)
        window.close()

    def test_dock_icons_follow_theme_changes(self):
        window = cast(Any, Window())
        window.logger = type("Logger", (), {"info": lambda *args: None})()
        window.audio_panel = Panel()
        window.devices_panel = Panel()
        window.device_details = Panel()
        window.manual_packets = Panel()
        window.stats_panel = Panel()

        with patch("lightshow.gui.main_window.style.install"):
            UIManager._setup_ui(window)
        try:
            window.show()
            style.install(self.app, UE_DARK)
            self.app.processEvents()
            button = window.dock_manager.findChild(QToolButton, "dockAreaCloseButton")
            self.assertIsNotNone(button)
            self.assertFalse(button.icon().isNull())
            dark = button.icon().pixmap(16, 16).toImage().pixelColor(5, 5).name()

            style.set_theme(LIGHT)
            self.app.processEvents()
            light = button.icon().pixmap(16, 16).toImage().pixelColor(5, 5).name()
            self.assertEqual(window.dock_manager.styleSheet(), "")
            self.assertEqual(dark, UE_DARK.text)
            self.assertEqual(light, LIGHT.text)
        finally:
            window.close()
            style.set_theme(UE_DARK)


if __name__ == "__main__":
    unittest.main()
