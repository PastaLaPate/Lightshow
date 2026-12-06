import traceback

import numpy as np

from lightshow.audio.captures.base import QueuedAudioCapture
from lightshow.audio.types import AAudioStreamHandler, Processor
from lightshow.core.events import notifications


class LoopbackAudioCapture(QueuedAudioCapture):
    """
    Wraps a soundcard loopback microphone and exposes the shared
    QueuedAudioCapture interface (queue + listeners).

    soundcard's record() is a blocking call, so capture runs in its own
    thread and pushes chunks into a bounded queue - identical pattern to
    the sounddevice-based AudioCapture.
    """

    def __init__(
        self,
        processor: Processor,
        stream_handler: AAudioStreamHandler,
        loopback_mic,  # soundcard microphone object (loopback=True)
        chunk_size: int = 1024,
        max_buffer: int = 256,
        channels: int = 1,
        sample_rate: int = 44100,
    ):
        super().__init__(
            processor=processor,
            stream_handler=stream_handler,
            chunk_size=chunk_size,
            max_buffer=max_buffer,
            channels=channels,
            sample_rate=sample_rate,
        )
        self.loopback_mic = loopback_mic

    # ------------------------------------------------------------------
    # Source-specific behaviour
    # ------------------------------------------------------------------

    def _normalize_samples(self, samples: np.ndarray) -> np.ndarray:
        """
        Loopback captures can come in very quiet or slightly hot:
        boost quiet chunks, clamp hot ones.
        """
        max_abs = float(np.abs(samples).max())
        if 0.001 < max_abs < 0.1:
            return samples * 5.0
        if max_abs > 1.0:
            return np.clip(samples, -1.0, 1.0)
        return samples

    def _capture_loop(self) -> None:
        """Blocking capture loop - runs in a dedicated thread."""
        self.logger.info("Loopback capture thread started")
        try:
            with self.loopback_mic.recorder(
                samplerate=self.sample_rate,
                channels=self.channels,
                blocksize=self.chunk_size,
            ) as recorder:
                while not self._stop_event.is_set():
                    # record() blocks until chunk_size frames are available
                    data = recorder.record(numframes=self.chunk_size)
                    self._enqueue(data)
        except Exception:  # noqa: BLE001
            self.logger.error(f"Loopback capture error: {traceback.format_exc()}")

            notifications.error.emit(
                "Audio Error",
                f"Loopback stream start failed: \n {traceback.format_exc()}",
            )
        self.logger.info("Loopback capture thread stopped")
