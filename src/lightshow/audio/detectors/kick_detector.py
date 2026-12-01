from lightshow.audio.data import AudioData
from lightshow.audio.detectors.methods.detection_method import DetectionMethod
from lightshow.audio.detectors.methods.percentil import Percentile
from lightshow.core.logger import Logger

from .spike_detector import DetectionType, SpikeDetector

logger = Logger.for_class("KickDetector")


class KickDetector(SpikeDetector):
    def __init__(self, AudioHandler, detection_method: type[DetectionMethod]):
        super().__init__(
            AudioHandler,
            0,
            0,
            [0, 1],  # kept here for SpikeDetector compat
            DetectionType.UPPER,
            1 / 10000,
            250 / 1000,
        )
        self.was_above = False
        self.detector = detection_method(
            AudioHandler.sample_rate, AudioHandler.chunk_size
        )

    def on_device_change(self, device):
        super().on_device_change(device)
        self.detector.configure(device.sample_rate, device.chunk_size)
        if isinstance(self.detector, Percentile):
            self.detector.smoothed_baseline = None
            self.detector.temp_energy_history.clear()
            self.detector._update_baseline = True

    def reset_state(self):
        """Reset detector state without clearing energy history."""
        self.detector.cooldown_counter = 0
        self.detector.was_above = False

    def clear(self):
        self.detector.clean()

    def detect(self, data: AudioData, append_current_energy=True):
        return self.detector.detect(data, append_current_energy)
