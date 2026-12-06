import threading
import traceback
from enum import StrEnum
from queue import Full, Queue

import numpy as np

from lightshow.audio.types import (
    AAudioCapture,
    AAudioStreamHandler,
    AudioListener,
    AudioListenerType,
    Processor,
)
from lightshow.core.events import notifications
from lightshow.core.logger import Logger


class PlaybackState(StrEnum):
    UNINITIALIZED = "uninitialized"
    PAUSED = "paused"
    PLAYING = "playing"
    EOF = "eof"


class QueuedAudioCapture(AAudioCapture):
    """
    Shared plumbing for capture backends that push fixed-size mono chunks
    into a bounded queue from a dedicated worker thread.

    A subclass implements `_capture_loop()` (the blocking source loop,
    e.g. a loopback recorder, or later a file player) and feeds
    `_enqueue()` from it. Chunk conditioning, queueing and listener
    dispatch are identical for every source; the GUI thread drains
    `process_queued_samples()`, the only place listeners run.

    Sources deliver mono samples at the configured sample rate and chunk size.
    """

    def __init__(
        self,
        processor: Processor,
        stream_handler: AAudioStreamHandler,
        chunk_size: int = 1024,
        max_buffer: int = 256,
        channels: int = 1,
        sample_rate: int = 44100,
    ):
        # AAudioCapture sets: sample_rate, chunk_size, audio_buffer, channels
        super().__init__(
            processor=processor,
            chunk_size=chunk_size,
            max_buffer=max_buffer,
            channels=channels,
            sample_rate=sample_rate,
        )
        self.logger = Logger(self.__class__.__name__)
        self.stream_handler = stream_handler
        self.processor = processor
        self.listeners: list[AudioListenerType] = []

        # Bounded queue: excess chunks are dropped to avoid growing backlog
        self.sample_queue: Queue = Queue(maxsize=50)

        self._stop_event = threading.Event()
        self._capture_thread: threading.Thread | None = None

    # ------------------------------------------------------------------
    # AAudioCapture interface
    # ------------------------------------------------------------------

    def callback(self, in_data, frames, time_info, status):
        """
        Not used directly by threaded sources (blocking API), but
        satisfies the abstract interface. Internally we call _enqueue()
        from the worker thread.
        """
        self._enqueue(in_data)

    # ------------------------------------------------------------------
    # Subclass contract
    # ------------------------------------------------------------------

    def _capture_loop(self) -> None:
        """Blocking source loop - runs in a dedicated thread."""
        raise NotImplementedError

    def _normalize_samples(self, samples: np.ndarray) -> np.ndarray:
        """Hook: source-specific conditioning of a chunk before enqueue."""
        return samples

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _enqueue(self, raw: np.ndarray) -> None:
        """Condition a raw frame array and push it onto the queue."""
        # raw shape: (frames, channels), mix down to mono
        if raw.ndim == 2:
            samples = raw[:, 0].copy()
        else:
            samples = raw.copy()

        # Ensure correct chunk length
        if samples.size < self.chunk_size:
            samples = np.pad(samples, (0, self.chunk_size - samples.size), "constant")
        else:
            samples = samples[: self.chunk_size]

        samples = self._normalize_samples(samples)

        self.audio_buffer.append(samples)

        try:
            self.sample_queue.put(samples, block=True, timeout=0.05)
        except Full:
            self.logger.debug("Sample queue full - dropping chunk")

    # ------------------------------------------------------------------
    # Thread control
    # ------------------------------------------------------------------

    def start(self) -> None:
        self._stop_event.clear()
        self._capture_thread = threading.Thread(
            target=self._capture_loop, daemon=True, name=type(self).__name__
        )
        self._capture_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._capture_thread:
            self._capture_thread.join(timeout=2.0)
            self._capture_thread = None

    # ------------------------------------------------------------------
    # Queue processing (call from main / GUI thread)
    # ------------------------------------------------------------------

    def process_queued_samples(self, max_per_frame: int = 25) -> None:
        """
        Drain the queue and call listeners.  Identical contract to the
        sounddevice-based AudioCapture.process_queued_samples().
        """
        processed = 0
        while not self.sample_queue.empty() and processed < max_per_frame:
            try:
                samples = self.sample_queue.get_nowait()
                treated = self.processor.process(samples)

                dead: list[AudioListenerType] = []
                for listener in list(self.listeners):
                    try:
                        keep = listener(treated)
                        if keep is False:
                            dead.append(listener)
                    except Exception:  # noqa
                        self.logger.error(f"Listener error: {traceback.format_exc()}")
                        notifications.error.emit(
                            "Audio Error",
                            f"Error in callback for listener '{listener.__class__.__name__}': \n {traceback.format_exc()}",
                        )
                for d in dead:
                    self.listeners.remove(d)

                processed += 1
            except Exception as e:  # noqa
                self.logger.error(f"Queue drain error: {e}")
                notifications.error.emit(
                    "Audio Error",
                    f"An error occurred while processing queued samples: \n {traceback.format_exc()}",
                )
                break

    # ------------------------------------------------------------------
    # Buffer control
    # ------------------------------------------------------------------

    def clear_buffers(self) -> None:
        """Drop all buffered and queued chunks (e.g. when re-starting)."""
        self.audio_buffer.clear()
        with self.sample_queue.mutex:
            self.sample_queue.queue.clear()

    # ------------------------------------------------------------------
    # Listener management
    # ------------------------------------------------------------------

    def add_listener(self, listener: AudioListenerType) -> AudioListener | None:
        if isinstance(listener, type) and issubclass(listener, AudioListener):
            listener = listener(self.stream_handler)
            self.listeners.append(listener)
            return listener
        elif isinstance(listener, (AudioListener, object)) and callable(listener):
            self.listeners.append(listener)
        else:
            raise TypeError(
                "Listener must be an AudioListener subclass, instance, or callable"
            )
        return None

    def remove_listener(self, listener: AudioListenerType) -> None:
        if listener in self.listeners:
            self.listeners.remove(listener)

    def get_latest_data(self) -> np.ndarray | None:
        return self.audio_buffer[-1] if self.audio_buffer else None
