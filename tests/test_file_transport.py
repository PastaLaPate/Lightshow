import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import numpy as np
import soundfile as sf

from lightshow.audio.captures.base import PlaybackState
from lightshow.audio.captures.file import FileAudioCapture
from lightshow.audio.types import AAudioStreamHandler, Processor


class FileTransportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        path = Path(self.tmp.name) / "audio.wav"
        sf.write(path, np.ones(8000, dtype=np.float32) * 0.1, 8000)
        self.capture = FileAudioCapture(
            cast(Processor, SimpleNamespace()),
            cast(AAudioStreamHandler, SimpleNamespace()),
            path,
            chunk_size=80,
        )
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.capture.stop)

    def wait_for(self, predicate):
        deadline = time.monotonic() + 2
        while not predicate():
            if time.monotonic() >= deadline:
                self.fail("Timed out waiting for transport")
            time.sleep(0.005)

    def test_pause_seek_resume_and_stop(self):
        capture = self.capture
        self.assertEqual(capture.duration, 1.0)
        capture.start()
        self.wait_for(lambda: capture.position > 0)
        capture.pause()
        self.wait_for(lambda: capture.state == PlaybackState.PAUSED)
        capture.seek(0.5)
        self.assertAlmostEqual(capture.position, 0.5)
        self.wait_for(lambda: capture.sample_queue.empty())
        capture.resume()
        self.wait_for(lambda: capture.position > 0.5)
        capture.stop()
        self.assertEqual(capture.position, 0)
        self.assertEqual(capture.state, PlaybackState.UNINITIALIZED)
        capture.play()
        self.wait_for(lambda: capture.position > 0)

    def test_seek_bounds_and_eof_replay(self):
        capture = self.capture
        with self.assertRaises(ValueError):
            capture.seek(float("nan"))
        capture.seek(-1)
        self.assertEqual(capture.position, 0)
        capture.seek(10)
        self.assertEqual(capture.position, capture.duration)
        capture.play()
        self.wait_for(lambda: capture.state == PlaybackState.EOF)
        capture.play()
        self.wait_for(lambda: 0 < capture.position < capture.duration)
