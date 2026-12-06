import time
import traceback
from contextlib import nullcontext
from pathlib import Path

import soundcard as sc
import soundfile as sf

from lightshow.audio.captures.base import QueuedAudioCapture
from lightshow.audio.types import AAudioStreamHandler, Processor
from lightshow.core.events import notifications


class FileAudioCapture(QueuedAudioCapture):
    """
    Wraps a soundfile's stream and exposes the shared
    QueuedAudioCapture interface (queue + listeners).
    """

    def __init__(
        self,
        processor: Processor,
        stream_handler: AAudioStreamHandler,
        path: Path,
        speaker: sc._Speaker | None = None,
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
        self.path = path
        self.speaker = speaker

    def _capture_loop(self) -> None:
        """Blocking capture loop - runs in a dedicated thread."""
        self.logger.info("File capture thread started")
        try:
            with sf.SoundFile(self.path, "r") as f:
                block_dur = self.chunk_size / f.samplerate
                player_ctx = (
                    self.speaker.player(f.samplerate, f.channels, self.chunk_size)
                    if self.speaker
                    else nullcontext()
                )
                with player_ctx as player:
                    next_t = time.monotonic()
                    while not self._stop_event.is_set():
                        data = f.read(self.chunk_size, dtype="float32", always_2d=True)
                        if len(data) == 0:
                            break  # EOF (or loop: f.seek(0))
                        self._enqueue(data.mean(axis=1))
                        if player:
                            player.play(data)  # blocks -> paced by the device
                        else:
                            next_t += block_dur
                            time.sleep(max(0.0, next_t - time.monotonic()))
        except Exception:  # noqa: BLE001
            self.logger.error(f"File capture error: {traceback.format_exc()}")

            notifications.error.emit(
                "Audio Error",
                f"File stream start failed: \n {traceback.format_exc()}",
            )
        self.logger.info("File capture thread stopped")
