import threading
import time
import traceback
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from queue import Full, Queue

import numpy as np
import soundcard as sc
import soundfile as sf

from lightshow.audio.events import audio_events
from lightshow.audio.types import (
    AAudioCapture,
    AAudioStreamHandler,
    AudioListener,
    AudioListenerType,
    Processor,
)
from lightshow.core.config import SETTINGS, Config
from lightshow.core.events import notifications
from lightshow.core.logger import Logger

# TODO: Split this hell in multiple files: captures, etc

# ---------------------------------------------------------------------------
# QueuedAudioCapture
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# LoopbackAudioCapture
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# QueuedAudioStreamHandler
# ---------------------------------------------------------------------------


class QueuedAudioStreamHandler(AAudioStreamHandler):
    """
    Shared mechanics for stream handlers that own a single active
    QueuedAudioCapture at a time.

    Subclasses implement `setup_device()` (resolve the source and set
    `sample_rate` / `channels`) and `_create_capture(processor)` (build
    the concrete capture). (Re)initialisation runs in a worker thread;
    listeners registered before the stream starts are attached when it
    starts, and stopping preserves them for the next start.
    """

    def __init__(self, processor: type[Processor], config: Config):
        self.logger = Logger(self.__class__.__name__)
        self.config = config
        self.chunk_size = config.settings[SETTINGS.CHUNK_SIZE]
        self.processor_class = processor
        self.sample_rate = config.settings[SETTINGS.SAMPLE_RATE]
        self.channels: int = 1

        self.device_change_listeners: list[Callable[[QueuedAudioCapture], None]] = []
        self.pending_listeners: list[AudioListenerType] = []

        self.audio_capture: QueuedAudioCapture | None = None

    # ------------------------------------------------------------------
    # AAudioStreamHandler interface
    # ------------------------------------------------------------------

    def add_device_change_listener(
        self, listener: Callable[[QueuedAudioCapture], None]
    ) -> None:
        self.device_change_listeners.append(listener)

    def reinit_stream(self) -> None:
        # Wait for any existing reinit to finish before starting another
        if (
            hasattr(self, "_reinit_thread")
            and self._reinit_thread
            and self._reinit_thread.is_alive()
        ):
            self.logger.warning("reinit already in progress, skipping")
            return
        self._reinit_thread = threading.Thread(
            target=self._reinit_stream_worker, daemon=True
        )
        self._reinit_thread.start()

    def _reinit_stream_worker(self) -> None:
        self.logger.info(f"(Re)initialising {type(self).__name__}")
        try:
            self.stop_stream()
            self.chunk_size = self.config.settings[SETTINGS.CHUNK_SIZE]
            self.sample_rate = self.config.settings[SETTINGS.SAMPLE_RATE]
            if self.chunk_size <= 0 or self.sample_rate <= 0:
                raise ValueError("Audio chunk size and sample rate must be positive")
            self.setup_device()
            self.start_stream()

            if not self.audio_capture:
                raise RuntimeError("audio_capture was not created")

            for listener in self.pending_listeners:
                self.audio_capture.add_listener(listener)
            self.pending_listeners.clear()
            audio_events.streaming_status_changed.emit(True)

        except Exception as e:  # noqa
            self.logger.error(f"reinit_stream failed: {e}")
            notifications.error.emit(
                "Audio Error",
                f"Audio stream init failed: \n {traceback.format_exc()}",
            )

    # ------------------------------------------------------------------
    # Subclass contract
    # ------------------------------------------------------------------

    def setup_device(self) -> None:
        """Resolve the source; must set `sample_rate` and `channels`."""
        raise NotImplementedError

    def _create_capture(self, processor: Processor) -> QueuedAudioCapture:
        """Build the concrete capture for the resolved source."""
        raise NotImplementedError

    # ------------------------------------------------------------------
    # Stream control
    # ------------------------------------------------------------------

    def start_stream(self) -> None:
        try:
            processor = self.processor_class(self.chunk_size, self.sample_rate)
            self.audio_capture = self._create_capture(processor)

            for listener in self.device_change_listeners:
                listener(self.audio_capture)

            self.audio_capture.start()
            self.logger.info(f"{type(self.audio_capture).__name__} started")

        except Exception:  # noqa
            self.logger.error(f"start_stream failed: {traceback.format_exc()}")
            notifications.error.emit(
                "Audio Error",
                f"Audio stream start failed: \n {traceback.format_exc()}",
            )

    def stop_stream(self) -> None:
        if self.audio_capture:
            self.logger.info("Stopping audio stream")
            self.audio_capture.stop()
            self.pending_listeners = self.audio_capture.listeners.copy()
            self.audio_capture = None
            audio_events.streaming_status_changed.emit(False)

    def close(self) -> None:
        self.stop_stream()

    # ------------------------------------------------------------------
    # Convenience
    # ------------------------------------------------------------------

    def add_listener_on_init(self, listener: AudioListenerType) -> None:
        """Register a listener before the stream is started."""
        self.pending_listeners.append(listener)


# ---------------------------------------------------------------------------
# LoopbackAudioStreamHandler
# ---------------------------------------------------------------------------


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


class FileAudioStreamHandler(QueuedAudioStreamHandler):
    """
    Stream handler that plays file, may even output to speakers.

    Usage
    -----
    handler = FileAudioStreamHandler(MyProcessor, config, path=Path("/path/to/music.mp3"))
    handler.reinit_stream()

    # Optionally pick a specific speaker (defaults to system default):
    handler = FileAudioStreamHandler(MyProcessor, config, path=Path("/path/to/music.mp3"), speaker_id="Realtek")
    """

    def __init__(
        self,
        processor: type[Processor],
        config: Config,
        path: Path,
        play_to: bool
        | str = True,  # False: do not loopback, True: use default speaker, str: specific speaker id
    ):
        super().__init__(processor, config)
        self.path = path

        self._play_to: bool | str = play_to
        self._speaker_to_play_to: sc._Speaker | None = None  # soundcard _Speaker object

    # ------------------------------------------------------------------
    # QueuedAudioStreamHandler contract
    # ------------------------------------------------------------------

    def setup_device(self) -> None:
        """Resolve the soundcard target speaker. Also checks the music path exists"""
        if self._play_to:
            try:
                speaker: sc._Speaker = (
                    sc.default_speaker()
                    if self._play_to == True
                    else sc.get_speaker(self._play_to)
                )
                if not speaker:
                    raise ValueError("No audio device found")
                self._speaker_to_play_to = speaker

                self.logger.debug(
                    f"Loopback device: '{self._speaker_to_play_to.name}' ({self._speaker_to_play_to.id}) | "
                    f"SR={self.sample_rate} | chunk={self.chunk_size}"
                )

            except Exception as e:
                self.logger.error(f"setup_device failed: {e}")
                raise
        if not self.path.exists():
            self.logger.error(f"Music file not found: {self.path!s}")
            raise FileNotFoundError("Music file not found")

    def _create_capture(self, processor: Processor) -> FileAudioCapture:
        return FileAudioCapture(
            processor=processor,
            stream_handler=self,
            path=self.path,
            speaker=self._speaker_to_play_to,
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
