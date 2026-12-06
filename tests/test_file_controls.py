import os
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from lightshow.audio.streams.file import FileAudioStreamHandler
from lightshow.gui.panels.audio_panel import AudioPanel
from lightshow.gui.test_play import TestPlay


class FileControlTests(unittest.TestCase):
    def test_handler_forwards_transport(self):
        handler = object.__new__(FileAudioStreamHandler)
        capture = Mock()
        capture.position = 2.5
        capture.duration = 10.0
        with patch.object(handler, "_file_capture", return_value=capture):
            handler.play()
            handler.pause()
            handler.resume()
            handler.seek(3.0)
            handler.stop()
            self.assertEqual(handler.position, 2.5)
            self.assertEqual(handler.duration, 10.0)
        for name in ("play", "pause", "resume", "stop"):
            getattr(capture, name).assert_called_once_with()
        capture.seek.assert_called_once_with(3.0)

    def test_progress_slider_tracks_and_seeks(self):
        app = QApplication.instance() or QApplication([])
        with (
            patch("lightshow.gui.test_play.QAudioOutput") as output_class,
            patch("lightshow.gui.test_play.QMediaPlayer") as player_class,
        ):
            widget = TestPlay()
            player = player_class.return_value
        widget._on_duration_changed(10000)
        widget._on_position_changed(2500)
        self.assertEqual(widget._progress.maximum(), 10000)
        self.assertEqual(widget._progress.value(), 2500)
        widget._progress.setValue(5000)
        widget._seek_to_slider()
        player.setPosition.assert_called_once_with(5000)
        widget._volume.setValue(25)
        output_class.return_value.setVolume.assert_called_with(0.25)
        widget.close()
        self.assertIsNotNone(app)

    def test_playback_disables_stream_button(self):
        button = Mock()
        panel = Mock(stream_button=button)
        AudioPanel._on_test_playing_changed(panel, True)
        button.setEnabled.assert_called_with(False)
        AudioPanel._on_test_playing_changed(panel, False)
        button.setEnabled.assert_called_with(True)
