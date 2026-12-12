import threading
from pathlib import Path
from typing import Any

import soundcard
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from lightshow.audio.captures.base import PlaybackState
from lightshow.audio.captures.file import FileAudioCapture
from lightshow.audio.events import audio_events
from lightshow.audio.streams.base import QueuedAudioStreamHandler
from lightshow.audio.streams.file import FileAudioStreamHandler
from lightshow.audio.types import AudioDevice
from lightshow.core.config import _Settings, global_config
from lightshow.core.logger import Logger
from lightshow.gui.panels.logs import Logs
from lightshow.gui.test_play import TestPlay
from lightshow.gui.utils import ui_signals

from .base_panel import BasePanel

logger = Logger.for_class("AudioPanel")


class AudioPanel(BasePanel):
    """Panel for audio stream control and visualization."""

    handler_changed = Signal(object)

    def __init__(
        self,
        listener,
        audio_handler: QueuedAudioStreamHandler,
    ):
        super().__init__()

        self.listener = listener

        listener.track_tracker.add_track_changed_listener(self._on_track_changed)

        self.audio_handler = audio_handler
        self._loopback_handler = audio_handler
        self._file_path: Path | None = None
        self._starting = False
        self.audio_devices: dict[
            str, dict
        ] = {}  # Name -> Serialized device info (id, is_loopback, etc)

        self.is_streaming = False
        self.audio_thread: threading.Thread | None = None

        # UI Elements
        self.stream_button = None
        self.device_combo = None
        self.playing_label = None
        self.kick_visualizer = None
        self.spectrumWidget = QWidget()
        self.logs = Logs()
        self.test_player: TestPlay | None = None

        audio_events.streaming_status_changed.connect(self._on_stream_status_changed)
        ui_signals.settings.changed.connect(self._on_settings_changed)

        self.fetch_audio_devices()

    def fetch_audio_devices(self):
        self.audio_devices.clear()
        self.audio_devices["Autodetect used speaker"] = AudioDevice(
            is_default=True, is_loopback=True
        ).to_dict()

        recordable_mics = soundcard.all_microphones(include_loopback=True)
        recordable_speakers = [d for d in recordable_mics if d.isloopback]

        for speaker in recordable_speakers:
            self.audio_devices[f"[Loopback] {speaker.name}"] = AudioDevice(
                name=speaker.name, is_default=False, is_loopback=True
            ).to_dict()

        self.audio_devices["Autodetect default input (mic)"] = AudioDevice(
            is_default=True, is_loopback=False
        ).to_dict()

        for mic in soundcard.all_microphones(include_loopback=False):
            self.audio_devices[mic.name] = AudioDevice(
                name=mic.name, is_default=False, is_loopback=False
            ).to_dict()

    def create_qt_ui(self, layout: QVBoxLayout):
        """Create the audio panel UI elements."""
        topWidget = QWidget()
        self.topLayout = QVBoxLayout(topWidget)

        # Control buttons and combo
        controls_layout = QHBoxLayout()

        self.source_combo = QComboBox()
        self.source_combo.addItems(["Live input", "Audio file"])
        self.source_combo.currentIndexChanged.connect(self._source_changed)
        controls_layout.addWidget(self.source_combo)

        self.stream_button = QPushButton("Start Stream")
        self.stream_button.clicked.connect(self._stream_button_callback)
        controls_layout.addWidget(self.stream_button)

        self.device_label = QLabel("Audio Device:")
        controls_layout.addWidget(self.device_label)

        self.device_combo = QComboBox()
        self.device_combo.addItems(list(self.audio_devices.keys()))
        try:
            keys = list(self.audio_devices.keys())
            values = list(self.audio_devices.values())
            selected_device = keys[values.index(global_config.audio_device.to_dict())]
            if selected_device:
                self.device_combo.setCurrentText(selected_device)
        except KeyError:
            logger.warning(
                "Failed to set audio device combo to saved config value, defaulting to first option."
            )
            self.device_combo.setCurrentIndex(0)
        self.device_combo.currentTextChanged.connect(self._device_selection_callback)
        controls_layout.addWidget(self.device_combo)

        self.test_player = TestPlay()
        self.test_player.playing_changed.connect(self._on_test_playing_changed)
        controls_layout.addWidget(self.test_player)

        self.topLayout.addLayout(controls_layout)

        self.file_controls = QWidget()
        file_layout = QHBoxLayout(self.file_controls)
        file_layout.setContentsMargins(0, 0, 0, 0)
        self.file_button = QPushButton("Choose audio file…")
        self.file_button.clicked.connect(self._choose_file)
        file_layout.addWidget(self.file_button)
        self.file_pause = QPushButton("Play")
        self.file_pause.clicked.connect(self._toggle_file_pause)
        file_layout.addWidget(self.file_pause)
        self.file_stop = QPushButton("Stop")
        self.file_stop.clicked.connect(self._stop_file)
        file_layout.addWidget(self.file_stop)
        self.file_progress = QSlider(Qt.Orientation.Horizontal)
        self.file_progress.setRange(0, 0)
        self.file_progress.sliderReleased.connect(self._seek_file)
        file_layout.addWidget(self.file_progress, 1)
        self.file_time = QLabel("0:00 / 0:00")
        file_layout.addWidget(self.file_time)
        self.topLayout.addWidget(self.file_controls)
        self.file_controls.hide()
        self.file_timer = QTimer(self)
        self.file_timer.timeout.connect(self._update_file_transport)
        self.file_timer.start(100)
        self._update_file_transport()

        self.playing_label = QLabel("No track playing")
        self.topLayout.addWidget(self.playing_label)

        self.spectrumLayout = QVBoxLayout(self.spectrumWidget)

        # Add spike detector visualizer from listener
        if self.listener and hasattr(self.listener, "kick_visualizer"):
            self.kick_visualizer = self.listener.kick_visualizer
            self.topLayout.addWidget(self.kick_visualizer, 1)
        if self.listener and hasattr(self.listener, "freq_visualizer"):
            self.freq_visualizer = self.listener.freq_visualizer
            self.spectrumLayout.addWidget(self.freq_visualizer, 1)

        logsWidget = QWidget()
        logs_layout = QVBoxLayout(logsWidget)
        self.logs.create_qt_ui(logs_layout)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(topWidget)
        splitter.addWidget(self.spectrumWidget)
        splitter.addWidget(logsWidget)
        splitter.setStretchFactor(0, 50)
        splitter.setStretchFactor(1, 20)
        splitter.setStretchFactor(2, 30)
        splitter.setHandleWidth(1)
        splitter.setStyleSheet(
            """
            QSplitter::handle {
                background-color: #333;
            }
        """
        )

        layout.addWidget(splitter)

    def _stream_button_callback(self):
        """Handle stream button clicks."""
        if not self.is_streaming:
            self._start_handler(self._loopback_handler)
        else:
            ui_signals.audio_req.stop_stream.emit()

    def _start_handler(self, handler: QueuedAudioStreamHandler) -> None:
        assert self.stream_button is not None
        self.audio_handler = handler
        self.handler_changed.emit(handler)
        self._starting = True
        self.stream_button.setEnabled(False)
        self.source_combo.setEnabled(False)
        self.file_button.setEnabled(False)
        self._update_file_transport()
        ui_signals.audio_req.start_stream.emit()

    def _on_stream_status_changed(self, status: bool):
        self.is_streaming = status
        self._starting = False
        if not status and isinstance(self.audio_handler, FileAudioStreamHandler):
            audio_events.playback_position_changed.emit(0.0, 0.0)
        if self.stream_button and self.device_combo:
            self.stream_button.setText("Stop Stream" if status else "Start Stream")
            self.stream_button.setEnabled(True)
            self.device_combo.setEnabled(
                not status and self.source_combo.currentIndex() == 0
            )
            self.source_combo.setEnabled(not status)
            self.file_button.setEnabled(not status)
            self._update_file_transport()

    def _source_changed(self) -> None:
        assert (
            self.stream_button is not None
            and self.device_combo is not None
            and self.test_player is not None
        )
        is_file = self.source_combo.currentIndex() == 1
        self.file_controls.setVisible(is_file)
        self.stream_button.setVisible(not is_file)
        self.device_label.setVisible(not is_file)
        self.device_combo.setVisible(not is_file)
        self.test_player.setVisible(not is_file)
        self.device_combo.setEnabled(not is_file and not self.is_streaming)
        self._update_file_transport()

    def _choose_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Choose audio file",
            "",
            "Audio files (*.wav *.mp3 *.flac *.ogg);;All files (*)",
        )
        if path:
            self._file_path = Path(path)
            self.file_button.setText(self._file_path.name)
            self.file_button.setToolTip(path)
            self._update_file_transport()

    def _toggle_file_pause(self) -> None:
        handler = self.audio_handler
        if not self.is_streaming:
            if self._file_path is None or self._starting:
                return
            device = global_config.audio_device
            output = (
                device.name if device.is_loopback and not device.is_default else True
            )
            self._start_handler(
                FileAudioStreamHandler(
                    self._loopback_handler.processor_class,
                    global_config,
                    self._file_path,
                    play_to=output or True,
                )
            )
            return
        if not isinstance(handler, FileAudioStreamHandler) or not isinstance(
            handler.audio_capture, FileAudioCapture
        ):
            return
        if handler.audio_capture.state == PlaybackState.PLAYING:
            handler.pause()
        else:
            handler.play()
        self._update_file_transport()

    def _stop_file(self) -> None:
        if self.is_streaming and isinstance(self.audio_handler, FileAudioStreamHandler):
            ui_signals.audio_req.stop_stream.emit()

    def _seek_file(self) -> None:
        if (
            isinstance(self.audio_handler, FileAudioStreamHandler)
            and self.audio_handler.audio_capture
        ):
            self.audio_handler.seek(self.file_progress.value() / 1000)
            self._update_file_transport()

    def _update_file_transport(self) -> None:
        handler = self.audio_handler
        capture = (
            handler.audio_capture
            if isinstance(handler, FileAudioStreamHandler)
            else None
        )
        active = self.is_streaming and isinstance(capture, FileAudioCapture)
        self.file_pause.setEnabled(
            not self._starting and (active or self._file_path is not None)
        )
        self.file_stop.setEnabled(active and not self._starting)
        self.file_progress.setEnabled(active)
        if (
            not active
            or not isinstance(handler, FileAudioStreamHandler)
            or not isinstance(capture, FileAudioCapture)
        ):
            self.file_pause.setText("Play")
            self.file_progress.setValue(0)
            self.file_progress.setRange(0, 0)
            self.file_time.setText("0:00 / 0:00")
            return
        position, duration = handler.position, handler.duration
        self.file_progress.setMaximum(round(duration * 1000))
        if not self.file_progress.isSliderDown():
            self.file_progress.setValue(round(position * 1000))
        self.file_pause.setText(
            "Pause" if capture.state == PlaybackState.PLAYING else "Play"
        )

        def display(seconds: float) -> str:
            minutes, seconds = divmod(int(seconds), 60)
            return f"{minutes}:{seconds:02d}"

        self.file_time.setText(f"{display(position)} / {display(duration)}")
        audio_events.playback_position_changed.emit(position, duration)

    def _on_test_playing_changed(self, playing: bool) -> None:
        if self.stream_button:
            self.stream_button.setEnabled(not playing)
            self.source_combo.setEnabled(not playing and not self.is_streaming)

    def _device_selection_callback(self):
        """Handle audio device selection."""
        try:
            if self.device_combo:
                app_data = self.device_combo.currentText()
                ui_signals.audio_req.set_device.emit(
                    AudioDevice.from_dict(self.audio_devices[app_data])
                )
        except Exception as e:  # noqa
            logger.error(str(e))

    def _on_track_changed(
        self,
        session,
        infos,
    ):
        if self.playing_label:
            self.playing_label.setText(f"Playing: {infos.title} - {infos.artist}")

    def _on_settings_changed(self, changed_settings: dict[str, Any]):
        if _Settings.SHOW_SPECTRUM.id in changed_settings:
            if changed_settings[_Settings.SHOW_SPECTRUM.id]:
                self.spectrumWidget.show()
            else:
                self.spectrumWidget.hide()

        if _Settings.SHOW_BEAT_DETECTION.id in changed_settings:
            w = self.kick_visualizer
            if isinstance(w, QWidget):
                if changed_settings[_Settings.SHOW_BEAT_DETECTION.id]:
                    w.show()
                else:
                    w.hide()
