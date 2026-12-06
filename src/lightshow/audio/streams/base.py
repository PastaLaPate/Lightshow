import threading
import traceback
from collections.abc import Callable

from lightshow.audio.captures.base import QueuedAudioCapture
from lightshow.audio.events import audio_events
from lightshow.audio.types import AAudioStreamHandler, AudioListenerType, Processor
from lightshow.core.config import SETTINGS, Config
from lightshow.core.events import notifications
from lightshow.core.logger import Logger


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
            audio_events.streaming_status_changed.emit(False)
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
