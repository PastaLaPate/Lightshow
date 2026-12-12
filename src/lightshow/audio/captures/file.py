import math
import threading
import time
import traceback
from contextlib import nullcontext
from pathlib import Path

import soundcard as sc
import soundfile as sf

from lightshow.audio.captures.base import PlaybackState, QueuedAudioCapture
from lightshow.audio.types import AAudioStreamHandler, AudioListener, Processor
from lightshow.core.events import notifications


class FileAudioCapture(QueuedAudioCapture):
    """File playback and analysis, controlled by a single decoder thread.

    Position is the number of source frames submitted for playback, not the
    hardware playback cursor. Output devices may buffer audio after a seek.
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
        info = sf.info(path)
        self._file_rate = info.samplerate
        self._file_frames = info.frames
        self._position_frames = 0
        self._pending_seek: int | None = None
        self._condition = threading.Condition()
        self.state = PlaybackState.UNINITIALIZED

    @property
    def position(self) -> float:
        with self._condition:
            return self._position_frames / self._file_rate

    @property
    def duration(self) -> float:
        return self._file_frames / self._file_rate

    def start(self) -> None:
        self.play()

    def play(self) -> None:
        with self._condition:
            if self._capture_thread and self._capture_thread.is_alive():
                if self.state == PlaybackState.EOF:
                    self._pending_seek = 0
                    self._position_frames = 0
                self.state = PlaybackState.PLAYING
                self._condition.notify_all()
                return
            if self.state == PlaybackState.EOF:
                self._position_frames = 0
                self._pending_seek = 0
            self._stop_event.clear()
            self.state = PlaybackState.PLAYING
            self._capture_thread = threading.Thread(
                target=self._capture_loop, daemon=True, name=type(self).__name__
            )
            self._capture_thread.start()

    def pause(self) -> None:
        with self._condition:
            if self.state == PlaybackState.PLAYING:
                self.state = PlaybackState.PAUSED
                self._condition.notify_all()

    def resume(self) -> None:
        with self._condition:
            if self.state == PlaybackState.PAUSED:
                self.state = PlaybackState.PLAYING
                self._condition.notify_all()

    def stop(self) -> None:
        with self._condition:
            self._stop_event.set()
            self._condition.notify_all()
            thread = self._capture_thread
        if thread and thread is not threading.current_thread():
            thread.join()
        with self._condition:
            self._capture_thread = None
            self._pending_seek = None
            self._position_frames = 0
            self.state = PlaybackState.UNINITIALIZED
            self.clear_buffers()

    def seek(self, seconds: float) -> None:
        if not math.isfinite(seconds):
            raise ValueError("Seek position must be finite")
        frame = round(max(0.0, min(seconds, self.duration)) * self._file_rate)
        with self._condition:
            self._pending_seek = frame
            self._position_frames = frame
            if self.state == PlaybackState.EOF:
                self.state = PlaybackState.PAUSED
            self.clear_buffers()
            self.processor.reset()
            for listener in self.listeners:
                if isinstance(listener, AudioListener):
                    listener.clear_state()
            self._condition.notify_all()

    def process_queued_samples(self, max_per_frame: int = 25) -> None:
        # Serialize seek with processing and listener dispatch: after seek returns,
        # no chunk from the previous position can still be delivered.
        with self._condition:
            super().process_queued_samples(max_per_frame)

    def _capture_loop(self) -> None:
        self.logger.info("File capture thread started")
        try:
            with sf.SoundFile(self.path, "r") as f:
                player_ctx = (
                    self.speaker.player(f.samplerate, f.channels, self.chunk_size)
                    if self.speaker
                    else nullcontext()
                )
                with player_ctx as player:
                    while True:
                        with self._condition:
                            while True:
                                if self._stop_event.is_set():
                                    return
                                if self._pending_seek is not None:
                                    f.seek(self._pending_seek)
                                    self._pending_seek = None
                                    self.clear_buffers()
                                if self.state == PlaybackState.PLAYING:
                                    break
                                self._condition.wait()
                            data = f.read(
                                self.chunk_size, dtype="float32", always_2d=True
                            )
                            if len(data) == 0:
                                self.state = PlaybackState.EOF
                                self._position_frames = self._file_frames
                                continue
                            self._enqueue(data.mean(axis=1))
                        if player:
                            player.play(data)
                        else:
                            # A condition wait makes pause, seek and stop responsive.
                            deadline = time.monotonic() + len(data) / f.samplerate
                            with self._condition:
                                while (
                                    self.state == PlaybackState.PLAYING
                                    and self._pending_seek is None
                                    and not self._stop_event.is_set()
                                ):
                                    remaining = deadline - time.monotonic()
                                    if remaining <= 0:
                                        break
                                    self._condition.wait(remaining)
                        with self._condition:
                            if (
                                self._pending_seek is None
                                and not self._stop_event.is_set()
                            ):
                                self._position_frames = f.tell()
        except Exception:  # noqa: BLE001
            self.logger.error(f"File capture error: {traceback.format_exc()}")
            notifications.error.emit(
                "Audio Error", f"File stream start failed: \n {traceback.format_exc()}"
            )
            with self._condition:
                self.state = PlaybackState.UNINITIALIZED
        finally:
            self.logger.info("File capture thread stopped")
