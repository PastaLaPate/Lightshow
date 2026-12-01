import unittest
from types import SimpleNamespace
from typing import cast

import numpy as np

from lightshow.audio.detectors.kick_detector import KickDetector
from lightshow.audio.detectors.methods.percentil import Percentile
from lightshow.audio.processors import SpectrumProcessor
from lightshow.audio.streams import LoopbackAudioStreamHandler
from lightshow.core.config import SETTINGS, Config


class AudioFormatTests(unittest.TestCase):
    def test_handler_uses_its_config_and_refreshes_format(self):
        settings = {SETTINGS.CHUNK_SIZE.id: 512, SETTINGS.SAMPLE_RATE.id: 48000}

        class Settings:
            def __getitem__(self, setting):
                return settings[setting.id]

        handler = LoopbackAudioStreamHandler(
            SpectrumProcessor, cast(Config, SimpleNamespace(settings=Settings()))
        )
        self.assertEqual((handler.chunk_size, handler.sample_rate), (512, 48000))
        settings[SETTINGS.CHUNK_SIZE.id] = 2048
        settings[SETTINGS.SAMPLE_RATE.id] = 22050
        handler.setup_device = lambda: None
        handler.start_stream = lambda: setattr(
            handler,
            "audio_capture",
            SimpleNamespace(add_listener=lambda listener: None),
        )
        handler._reinit_stream_worker()
        self.assertEqual((handler.chunk_size, handler.sample_rate), (2048, 22050))

    def test_detector_reconfigures_on_device_change(self):
        class Handler:
            sample_rate = 48000
            chunk_size = 512

            def add_device_change_listener(self, listener):
                self.listener = listener

        handler = Handler()
        kick = KickDetector(handler, Percentile)
        self.assertEqual(kick.detector.energy_history.maxlen, 937)
        handler.listener(SimpleNamespace(sample_rate=22050, chunk_size=2048))
        self.assertEqual(kick.detector.energy_history.maxlen, 107)
        self.assertEqual(kick.detector.cooldown_frame_duration, 2)
        data = SpectrumProcessor(2048, 22050).process(np.zeros(2048))
        self.assertFalse(kick.detect(data, append_current_energy=False))

    def test_frequency_bands_follow_format_and_fft_power_is_scaled(self):
        for rate, size in [(44100, 1024), (48000, 2048), (22050, 512)]:
            with self.subTest(rate=rate, size=size):
                samples = np.cos(2 * np.pi * 1000 * np.arange(size) / rate)
                data = SpectrumProcessor(size, rate).process(samples)
                peak_hz = np.argmax(data.frequencies) * rate / size
                self.assertLess(abs(peak_hz - 1000), rate / size)
                self.assertGreater(
                    data.get_hz_mean(950, 1050), data.get_hz_mean(3000, 4000)
                )
                self.assertGreater(np.max(data.frequencies), 1e5)


if __name__ == "__main__":
    unittest.main()
