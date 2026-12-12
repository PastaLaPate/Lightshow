from PySide6.QtCore import QObject, Signal


class AudioEvents(QObject):
    playback_position_changed = Signal(float, float)  # position and duration in seconds
    streaming_status_changed = Signal(
        bool
    )  # True if stream is started False if stopped


audio_events = AudioEvents()
