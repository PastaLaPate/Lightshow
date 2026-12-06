import soundcard as sc

from lightshow.audio.captures.loopback import LoopbackAudioCapture
from lightshow.audio.streams.base import QueuedAudioStreamHandler
from lightshow.audio.types import Processor
from lightshow.core.config import Config


class LoopbackAudioStreamHandler(QueuedAudioStreamHandler):
    """
    Stream handler that captures speaker loopback instead of microphone
    input.

    Usage
    -----
    handler = LoopbackAudioStreamHandler(MyProcessor, config)
    handler.reinit_stream()

    # Optionally pick a specific speaker (defaults to system default):
    handler = LoopbackAudioStreamHandler(MyProcessor, config, speaker_id="Realtek")
    """

    def __init__(self, processor: type[Processor], config: Config):
        super().__init__(processor, config)
        self._loopback_mic = None  # soundcard mic object

    # ------------------------------------------------------------------
    # QueuedAudioStreamHandler contract
    # ------------------------------------------------------------------

    def setup_device(self) -> None:
        """Resolve the soundcard loopback microphone for the target speaker."""
        try:
            self.config.audio_device.fetch_device()
            if not self.config.audio_device.device:
                raise ValueError("No audio device found")
            self._loopback_mic = self.config.audio_device.device
            self.channels = 1  # always capture mono

            self.logger.debug(
                f"Loopback device: '{self._loopback_mic.name}' ({self._loopback_mic.id}) | "
                f"SR={self.sample_rate} | chunk={self.chunk_size}"
            )

        except Exception as e:
            self.logger.error(f"setup_device failed: {e}")
            raise

    def _create_capture(self, processor: Processor) -> LoopbackAudioCapture:
        return LoopbackAudioCapture(
            processor=processor,
            stream_handler=self,
            loopback_mic=self._loopback_mic,
            chunk_size=self.chunk_size,
            channels=self.channels,
            sample_rate=self.sample_rate,
        )

    # ------------------------------------------------------------------
    # Convenience
    # ------------------------------------------------------------------

    @staticmethod
    def list_speakers() -> list[str]:
        """Helper to enumerate available speaker names for speaker_id."""
        return [s.name for s in sc.all_speakers()]
