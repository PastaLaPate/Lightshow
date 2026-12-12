import threading
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QApplication,
    QMainWindow,
    QMenu,
    QMessageBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from PySide6QtAds import CDockManager, CDockWidget, DockWidgetArea

from lightshow.audio.streams import QueuedAudioStreamHandler
from lightshow.core.config import SETTINGS_CATEGORIES, _Settings, global_config
from lightshow.core.events import notifications
from lightshow.core.logger import Logger
from lightshow.devices.device import Device
from lightshow.devices.registry import DEVICE_TYPES
from lightshow.document.history import global_history
from lightshow.gui.components.window_bars import ActivityBar, ModeBar, WorkspaceTypes
from lightshow.gui.controllers.audio_controller import AudioController
from lightshow.gui.controllers.device_controller import DeviceController
from lightshow.gui.dialogs.about_dialog import AboutDialog
from lightshow.gui.dialogs.settings_dialog import SettingsDialog
from lightshow.gui.panels import AudioPanel, DeviceDetailsPanel, DevicesPanel
from lightshow.gui.panels.base_panel import BasePanel
from lightshow.gui.panels.manual_packets import ManualPacketsSenderPanel
from lightshow.gui.panels.stats import StatsPanel
from lightshow.gui.shortcuts import ShortcutMap, Shortcuts
from lightshow.gui.theme import style
from lightshow.gui.utils.async_tasks import TaskRunner
from lightshow.gui.utils.ui_signals import ui_signals


class UIManager(QMainWindow):
    """Main Qt-based GUI manager for Lightshow."""

    _instance = None
    _lock = threading.Lock()

    def __init__(self, audio_listener, audio_handler: QueuedAudioStreamHandler):
        super().__init__()
        self.logger = Logger("UIManager")
        self.listener = audio_listener
        self.audio_handler = audio_handler
        self.device_types: list[type[Device]] = DEVICE_TYPES

        TaskRunner.init_singleton()

        # Initialize panels
        self.audio_panel = AudioPanel(audio_listener, audio_handler)
        self.devices_panel = DevicesPanel(self.device_types)
        self.device_details = DeviceDetailsPanel(self.device_types)
        self.manual_packets = ManualPacketsSenderPanel()
        self.stats_panel = StatsPanel()

        self.device_controller = DeviceController(audio_listener)
        self.audio_controller = AudioController(audio_listener, audio_handler)
        self.audio_panel.handler_changed.connect(self._set_audio_handler)

        # Shortcuts:
        self.shortcut_map = ShortcutMap()

        self.undo_action = QAction("Undo", self)
        self.shortcut_map.apply(self.undo_action, Shortcuts.UNDO)
        self.undo_action.triggered.connect(global_history.undo)
        self.addAction(self.undo_action)

        self.redo_action = QAction("Redo", self)
        self.shortcut_map.apply(self.redo_action, Shortcuts.REDO)
        self.redo_action.triggered.connect(global_history.redo)
        self.addAction(self.redo_action)

        self.about_dialog = AboutDialog(self)
        self.settings_dialog = SettingsDialog(self)
        self.settings_dialog.load(
            SETTINGS_CATEGORIES, saved_values=global_config.settings.as_dict()
        )

        self.view_menu: QMenu | None = None

        ui_signals.settings.changed.connect(self._apply_settings)
        ui_signals.selection.workspace.connect(self._switch_workspace)
        notifications.error.connect(self._show_error_dialog)
        notifications.info.connect(self._show_info_dialog)

        # Setup UI
        self._setup_ui()

        # Timer for updating visualizations
        self.update_timer = QTimer()
        self.update_timer.timeout.connect(self._update_visualizations)
        self.update_timer.start(int(1000 / 60))  # Target X Fps

    @staticmethod
    def init_singleton(audio_listener, audio_handler):
        with UIManager._lock:
            if UIManager._instance is None:
                UIManager._instance = UIManager(audio_listener, audio_handler)

    @staticmethod
    def get() -> UIManager:
        if UIManager._instance is None:
            raise RuntimeError("UIManager not initialized. Call init_singleton first.")
        return UIManager._instance

    def _setup_ui(self):
        self.logger.info("Setting up the UI Layout.")
        """Set up the main UI layout."""
        self.setWindowTitle("Lightshow GUI")
        self.setGeometry(100, 100, 1280, 720)

        app = QApplication.instance()
        if not isinstance(app, QApplication):
            raise TypeError("No running QApplication")
        style.install(app, global_config.settings[_Settings.THEME])

        self._create_menu()
        TaskRunner.init_singleton()
        self.mode_bar = ModeBar(WorkspaceTypes.LIVE, self)
        self.menuBar().setCornerWidget(self.mode_bar, Qt.Corner.TopRightCorner)
        self.activity_bar = ActivityBar(TaskRunner.get(), self)
        self.setStatusBar(self.activity_bar)

        # Keep ADS from overriding the app theme when the palette changes.
        CDockManager.setConfigFlag(CDockManager.eConfigFlag.DisableStylesheet, True)
        self.dock_manager = CDockManager(self)

        audio = self._make_dock("Audio", "audio", self.audio_panel)
        devices = self._make_dock("Devices", "devices", self.devices_panel)
        details = self._make_dock(
            "Device Details", "device_details", self.device_details
        )
        packets = self._make_dock(
            "Manual Packets", "manual_packets", self.manual_packets
        )
        stats = self._make_dock("Statistics", "statistics", self.stats_panel)

        audio_area = self.dock_manager.addDockWidget(
            DockWidgetArea.LeftDockWidgetArea, audio
        )
        devices_area = self.dock_manager.addDockWidget(
            DockWidgetArea.RightDockWidgetArea, devices, audio_area
        )
        details_area = self.dock_manager.addDockWidget(
            DockWidgetArea.BottomDockWidgetArea, details, devices_area
        )
        self.dock_manager.addDockWidget(
            DockWidgetArea.CenterDockWidgetArea, packets, details_area
        )
        self.dock_manager.addDockWidget(DockWidgetArea.BottomDockWidgetArea, stats)
        details_area.setCurrentDockWidget(details)

        def size_initial_docks():
            self.dock_manager.setSplitterSizes(audio_area, [730, 270])
            self.dock_manager.setSplitterSizes(devices_area, [380, 620])
            self.dock_manager.setSplitterSizes(stats.dockAreaWidget(), [900, 100])

        QTimer.singleShot(0, size_initial_docks)  # Apply after construction

        # Keep the live docks intact while the Show workspace is selected.
        live_workspace = self.takeCentralWidget()
        assert live_workspace is self.dock_manager
        self.workspaces = QStackedWidget(self)
        self.workspaces.addWidget(live_workspace)
        self.show_workspace = QWidget(self.workspaces)
        self.show_workspace.setObjectName("showWorkspace")
        self.workspaces.addWidget(self.show_workspace)
        self.setCentralWidget(self.workspaces)

        self._hidden_floating = []

    def _make_dock(self, title: str, name: str, panel: BasePanel) -> CDockWidget:
        widget = QWidget()
        panel.create_qt_ui(QVBoxLayout(widget))
        dock = CDockWidget(self.dock_manager, title)
        dock.setObjectName(name)
        dock.setWidget(widget)
        assert self.view_menu is not None
        self.view_menu.addAction(dock.toggleViewAction())
        return dock

    def _create_menu(self):
        menu_bar = self.menuBar()

        edit_menu = menu_bar.addMenu("Edit")
        assert edit_menu is not None
        settings_action = QAction("Settings", self)
        settings_action.triggered.connect(self._show_settings_dialog)
        edit_menu.addAction(settings_action)

        help_menu = menu_bar.addMenu("Help")
        assert help_menu is not None
        about_action = QAction("About Lightshow", self)
        about_action.triggered.connect(self._show_about_dialog)

        help_menu.addAction(about_action)

        self.view_menu = self.menuBar().addMenu("View")

    def _apply_initial_visibility(self) -> None:
        show_spectrum = global_config.settings[_Settings.SHOW_SPECTRUM]
        show_beat = global_config.settings[_Settings.SHOW_BEAT_DETECTION]

        if not show_spectrum:
            QTimer.singleShot(0, lambda: self.audio_panel.spectrumWidget.hide())

        kv = self.audio_panel.kick_visualizer
        if isinstance(kv, QWidget) and not show_beat:
            QTimer.singleShot(0, kv.hide)

    def _switch_workspace(self, workspace: WorkspaceTypes):
        is_live = workspace == WorkspaceTypes.LIVE
        if (
            self.workspaces.currentIndex() == (0 if is_live else 1)
            or self.view_menu is None
        ):
            return

        if not is_live:
            self._hidden_floating.clear()
            for floating in self.dock_manager.floatingWidgets():
                if floating.isVisible():
                    self._hidden_floating.append(floating)
                    floating.hide()

        self.workspaces.setCurrentIndex(0 if is_live else 1)
        self.view_menu.setEnabled(is_live)

        if is_live:
            for floating in self._hidden_floating:
                floating.show()
            self._hidden_floating.clear()

    def _show_about_dialog(self):
        self.about_dialog.exec()

    def _show_settings_dialog(self):
        self.settings_dialog.exec()

    def _apply_settings(self, settings: dict[str, Any]) -> None:

        if _Settings.THEME.id in settings:
            new_theme = settings[_Settings.THEME.id]
            style.set_theme(new_theme)

        global_config.apply(settings)
        global_config.save()

    def _set_audio_handler(self, handler: QueuedAudioStreamHandler) -> None:
        self.audio_handler = handler
        self.audio_controller.audio_handler = handler
        self.listener.stream_handler = handler
        if self.listener.on_device_change not in handler.device_change_listeners:
            handler.add_device_change_listener(self.listener.on_device_change)
        if self.listener not in handler.pending_listeners:
            handler.add_listener_on_init(self.listener)

    def _update_visualizations(self):
        """Update visualizations in real-time."""
        # Process queued log messages from background threads
        from lightshow.core.logger import process_log_queue

        process_log_queue()

        # Process queued audio samples (from audio callback thread)
        if (
            self.audio_panel.is_streaming
            and self.audio_handler.audio_capture is not None
        ):
            try:
                self.audio_handler.audio_capture.process_queued_samples()
            except Exception as e:  # noqa
                self.logger.error(f"Error processing queued audio: {e}")

        if self.audio_panel.is_streaming and self.audio_panel.kick_visualizer:
            try:
                # Update spike detector visualizer
                self.audio_panel.kick_visualizer.qt_update()
            except Exception as e:  # noqa
                self.logger.error(f"Visualization update error: {e}")

    def _show_error_dialog(self, title: str, message: str):
        """Show error dialog."""
        QMessageBox.critical(self, title, message)

    def _show_info_dialog(self, title: str, message: str):
        """Show info dialog."""
        QMessageBox.information(self, title, message)

    def stop(self):
        """Gracefully stop the application and clean up resources."""
        self.update_timer.stop()
        if self.audio_panel.is_streaming:
            # self._stop_stream_callback()
            pass
        self.audio_handler.close()
        global_config.save()

    def closeEvent(self, a0):
        """Handle window close event."""
        self.stop()
        if a0:
            a0.accept()
