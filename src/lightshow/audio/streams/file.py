from pathlib import Path

import soundcard as sc
import soundfile as sf

from lightshow.audio.captures.file import FileAudioCapture
from lightshow.audio.streams.base import QueuedAudioStreamHandler
from lightshow.audio.types import Processor
from lightshow.core.config import Config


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
        if not self.path.is_file():
            raise FileNotFoundError(f"Music file not found: {self.path}")
        self.sample_rate = sf.info(self.path).samplerate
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

    def _file_capture(self) -> FileAudioCapture:
        capture = self.audio_capture
        if capture is None:
            raise RuntimeError("File stream has not been initialized")
        if not isinstance(capture, FileAudioCapture):
            raise TypeError("File stream has an incompatible capture")
        return capture

    def play(self) -> None:
        self._file_capture().play()

    def pause(self) -> None:
        self._file_capture().pause()

    def resume(self) -> None:
        self._file_capture().resume()

    def stop(self) -> None:
        self._file_capture().stop()

    def seek(self, seconds: float) -> None:
        self._file_capture().seek(seconds)

    @property
    def position(self) -> float:
        return self._file_capture().position

    @property
    def duration(self) -> float:
        return self._file_capture().duration

    @staticmethod
    def list_speakers() -> list[str]:
        """Helper to enumerate available speaker names for speaker_id."""
        return [s.name for s in sc.all_speakers()]
