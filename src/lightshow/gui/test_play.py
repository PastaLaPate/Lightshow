from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QPushButton, QWidget

from lightshow.core.events import notifications
from lightshow.core.fields import FileFilters
from lightshow.gui.components.path_selector import PathSelector


class TestPlay(QWidget):
    """Play a test track through the default audio output."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.current_path: Path | None = None
        self._output = QAudioOutput(self)
        self._player = QMediaPlayer(self)
        self._player.setAudioOutput(self._output)
        self._player.playbackStateChanged.connect(self._on_state_changed)
        self._player.mediaStatusChanged.connect(self._on_media_status_changed)
        self._player.errorOccurred.connect(self._on_error)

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

    @property
    def playing(self) -> bool:
        return self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState

    def _on_path_changed(self, raw_path: str):
        self._player.stop()
        path = Path(raw_path) if raw_path else None
        self.current_path = path if path is not None and path.is_file() else None
        self._player.setSource(
            QUrl.fromLocalFile(str(self.current_path.resolve()))
            if self.current_path is not None
            else QUrl()
        )
        self._play_btn.setEnabled(self.current_path is not None)

    def _play_pressed(self):
        if self.playing:
            self._player.stop()
        elif self.current_path is not None:
            self._player.play()

    def _on_state_changed(self, state: QMediaPlayer.PlaybackState):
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
