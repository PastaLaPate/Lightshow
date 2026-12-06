from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QWidget,
)

from lightshow.core.events import notifications
from lightshow.core.fields import FileFilters
from lightshow.gui.components.path_selector import PathSelector


class TestPlay(QWidget):
    """Play a test track through the default audio output."""

    playing_changed = Signal(bool)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.current_path: Path | None = None
        self._output = QAudioOutput(self)
        self._output.setVolume(0.5)
        self._player = QMediaPlayer(self)
        self._player.setAudioOutput(self._output)
        self._player.playbackStateChanged.connect(self._on_state_changed)
        self._player.mediaStatusChanged.connect(self._on_media_status_changed)
        self._player.errorOccurred.connect(self._on_error)
        self._player.positionChanged.connect(self._on_position_changed)
        self._player.durationChanged.connect(self._on_duration_changed)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        picker = PathSelector(
            "",
            "Select Music",
            QFileDialog.FileMode.ExistingFile,
            filters=[FileFilters.Music],
        )
        picker.path_changed.connect(self._on_path_changed)
        layout.addWidget(picker)

        self._play_btn = QPushButton("Play")
        self._play_btn.setEnabled(False)
        self._play_btn.clicked.connect(self._play_pressed)
        layout.addWidget(self._play_btn)

        self._progress = QSlider(Qt.Orientation.Horizontal)
        self._progress.setRange(0, 0)
        self._progress.setEnabled(False)
        self._progress.sliderReleased.connect(self._seek_to_slider)
        layout.addWidget(self._progress)

        layout.addWidget(QLabel("Volume"))
        self._volume = QSlider(Qt.Orientation.Horizontal)
        self._volume.setRange(0, 100)
        self._volume.setValue(50)
        self._volume.setMaximumWidth(100)
        self._volume.setToolTip("Test playback volume")
        self._volume.valueChanged.connect(self._set_volume)
        layout.addWidget(self._volume)

    @property
    def playing(self) -> bool:
        return self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState

    def _on_path_changed(self, raw_path: str):
        self._player.stop()
        self._progress.setRange(0, 0)
        self._progress.setEnabled(False)
        path = Path(raw_path) if raw_path else None
        self.current_path = path if path is not None and path.is_file() else None
        self._player.setSource(
            QUrl.fromLocalFile(str(self.current_path.resolve()))
            if self.current_path is not None
            else QUrl()
        )
        self._play_btn.setEnabled(self.current_path is not None)

    def _on_position_changed(self, position: int) -> None:
        if not self._progress.isSliderDown():
            self._progress.setValue(position)

    def _on_duration_changed(self, duration: int) -> None:
        self._progress.setRange(0, duration)
        self._progress.setEnabled(duration > 0)

    def _seek_to_slider(self) -> None:
        self._player.setPosition(self._progress.value())

    def _set_volume(self, value: int) -> None:
        self._output.setVolume(value / 100)

    def _play_pressed(self):
        if self.playing:
            self._player.stop()
        elif self.current_path is not None:
            self._player.play()

    def _on_state_changed(self, state: QMediaPlayer.PlaybackState):
        self.playing_changed.emit(state == QMediaPlayer.PlaybackState.PlayingState)
        self._play_btn.setText(
            "Stop" if state == QMediaPlayer.PlaybackState.PlayingState else "Play"
        )

    def _on_media_status_changed(self, status: QMediaPlayer.MediaStatus):
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            self._player.stop()

    def _on_error(self, error: QMediaPlayer.Error, message: str):
        if error != QMediaPlayer.Error.NoError:
            self._player.stop()
            notifications.error.emit("Audio Error", f"Test playback failed: {message}")

    def closeEvent(self, event):
        self._player.stop()
        super().closeEvent(event)
