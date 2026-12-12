import os
import sys
from time import time_ns

import pyqtgraph as pg
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QStyleFactory

from lightshow.audio import detectors
from lightshow.audio.detectors.methods.percentil import Percentile
from lightshow.audio.processors import SpectrumProcessor
from lightshow.audio.streams import LoopbackAudioStreamHandler
from lightshow.audio.streams.file import FileAudioStreamHandler
from lightshow.audio.types import AAudioStreamHandler, AudioListener
from lightshow.core import config
from lightshow.core.config import (
    ARCH,
    OPENGL_AVAILABLE,
    OS,
    PYTHON_VERSION,
    VERSION,
)
from lightshow.core.consts import resource_path
from lightshow.core.logger import Logger
from lightshow.core.update_checker import is_update_available
from lightshow.devices.device import (
    OutputDevice,
    PacketData,
)
from lightshow.devices.moving_head import MovingHead
from lightshow.devices.store import DeviceStatus
from lightshow.devices.types import PacketStatus, PacketType
from lightshow.gui.main_window import UIManager
from lightshow.gui.visualizers.frequencies_visualizer import FrequenciesVisualizer
from lightshow.gui.visualizers.spike_detector_visualizer import SpikeDetectorVisualizer
from lightshow.media import PlatformSpecificTracker
from lightshow.media.types import PlaybackStatus, TrackInfo

pg.setConfigOptions(useOpenGL=True, enableExperimental=True)

ui_manager: UIManager | None = None

logger = Logger("Main")


class GuiBridge(QObject):
    clear_visualizer_signal = Signal()


class MainAudioListener(AudioListener):
    def __init__(self, AudioHandler: AAudioStreamHandler):
        super().__init__(AudioHandler)
        self.logger = Logger("AudioListener")
        self.kick_detector = detectors.KickDetector(AudioHandler, Percentile)
        self.silent_detector = detectors.SilentDetector()
        self.break_detector = detectors.BreakDetector(30)
        self.drop_detector = detectors.DropDetector(30, 5)
        self.kick_visualizer: SpikeDetectorVisualizer | None = None
        self.freq_visualizer: FrequenciesVisualizer | None = None
        self.gui_bridge = GuiBridge()
        self.track_tracker = PlatformSpecificTracker()
        self.logger.info("Adding track infos tracker")
        self.track_tracker.add_track_changed_listener(self.on_track_changed)
        self.track_tracker.add_playback_status_changed_listener(
            self.on_playback_status_changed
        )
        self.clear_state()

    def changed_visualizer_settings(self) -> None:
        if hasattr(self, "kick_visualizer") and self.kick_visualizer:
            self.gui_bridge.clear_visualizer_signal.connect(self.kick_visualizer.clear)

    def on_track_changed(self, player_name: str, infos: TrackInfo) -> None:
        if isinstance(self.stream_handler, FileAudioStreamHandler):
            return
        if infos.title:
            self.logger.info(f"Now playing {infos.title} ! (By {infos.artist})")
            self.send_packet_to_devices(
                PacketData(PacketType.NEW_MUSIC, PacketStatus.ON)
            )
            self.clear_state()
            self.send_packet_to_devices(
                PacketData(PacketType.NEW_MUSIC, PacketStatus.OFF)
            )

    def on_playback_status_changed(
        self, player_name: str, status: PlaybackStatus
    ) -> None:
        if isinstance(self.stream_handler, FileAudioStreamHandler):
            return
        self.logger.info(f"New playback status: {status.name}")

        if status == PlaybackStatus.PAUSED:
            self.music_paused = True
            self.paused_since = time_ns()
            self.send_packet_to_devices(PacketData(PacketType.BREAK, PacketStatus.ON))

        elif status == PlaybackStatus.PLAYING:
            self.music_paused = False
            self.break_detector.clear_old_beats()
            self.break_detector.clean_beats(time_ns() - self.paused_since)
            self.send_packet_to_devices(PacketData(PacketType.BREAK, PacketStatus.OFF))
            self.paused_since = 0

        # "stopped" requires no action beyond the log above

    def clear_state(self) -> None:
        """Resets all detectors and visualizers to their initial state."""
        self.break_detected = False
        self.drop_detected = False
        self.silence_detected = False
        self.silence_since = 0
        self.new_music = False
        self.music_paused = False
        self.paused_since = 0
        self.current_power = 0
        self.power_since = 0.0
        self.power_decay_time = 0.5  # Decay power over 0.5 seconds
        if hasattr(self, "kick_detector"):
            self.kick_detector.clear()
            self.break_detector.clear()
            self.drop_detector.clear()
        if hasattr(self, "kick_visualizer") and self.kick_visualizer:
            self.gui_bridge.clear_visualizer_signal.emit()
        capture = getattr(self.stream_handler, "audio_capture", None)
        if capture is not None:
            try:
                capture.clear_buffers()
            except AttributeError as e:
                logger.error(str(e))

    def send_packet_to_devices(self, packet: PacketData, force=False) -> None:
        devices = config.global_config.device_store.all().copy()
        if force:  # Manual packets
            # Update state accordingly
            if packet.packet_type == PacketType.BREAK:
                self.break_detected = packet.packet_status == PacketStatus.ON
                if packet.packet_status == PacketStatus.OFF:
                    self._stop_break(packet.audio_data)
            elif packet.packet_type == PacketType.DROP:
                self.drop_detected = packet.packet_status == PacketStatus.ON
        for device_entry in devices.values():
            if device_entry.status == DeviceStatus.CONNECTED and isinstance(
                device_entry.device, OutputDevice
            ):
                device = device_entry.device
                if isinstance(device, MovingHead):
                    if not device.manual or (
                        device.auto_tick and packet.packet_type == PacketType.TICK
                    ):
                        device.on(packet)
                else:
                    device.on(packet)

    def set_beat_power(self, beat_intensity: float) -> None:
        """
        Set power based on beat intensity.
        beat_intensity: should be between 0 and 1 (normalized).
        """
        self.current_power = int(beat_intensity * 100)
        self.power_since = time_ns()

    def get_current_power(self) -> int:
        """
        Calculate power with exponential decay over time.
        Returns power value between 0 and 100.
        """
        if self.current_power <= 0:
            return 0

        time_elapsed = (time_ns() - self.power_since) / 1e9
        decay_factor = 2.71828 ** (-time_elapsed / self.power_decay_time)
        power = int(self.current_power * decay_factor)

        if power < 1:
            self.current_power = 0
            return 0
        return power

    def _stop_break(self, data) -> None:
        self.break_detected = False
        self.kick_detector.reset_state()
        self.break_detector.clear_old_beats()
        self.break_detector.clean_beats(time_ns() - self.break_detector.beats[-1])
        self.send_packet_to_devices(
            PacketData(PacketType.BREAK, PacketStatus.OFF, audio_data=data)
        )

    def __call__(self, data) -> bool:
        current_power = self.get_current_power()
        self.send_packet_to_devices(
            PacketData(
                PacketType.TICK,
                PacketStatus.ON,
                audio_data=data,
                power=current_power,
            )
        )
        if self.freq_visualizer:
            self.freq_visualizer.set_sample_rate(self.sample_rate)
            self.freq_visualizer(data)
        if self.music_paused:
            return True
        beat = self.kick_detector.detect(
            data, append_current_energy=not self.break_detected
        )

        if beat:
            try:
                bass_energy = data.frequencies[0]
                beat_intensity = min(bass_energy / 1e13, 1.0)
            except IndexError:
                beat_intensity = 1.0

            self.set_beat_power(beat_intensity)

            if self.break_detected:
                self._stop_break(data)
            self.break_detector.on_beat()
            self.drop_detector.on_beat()
            self.send_packet_to_devices(
                PacketData(
                    PacketType.BEAT,
                    PacketStatus.ON,
                    audio_data=data,
                    power=self.current_power,
                )
            )

        mbreak, drop = False, False
        if not self.break_detected and self.break_detector.detect(data):
            self.break_detected = True
            self.send_packet_to_devices(
                PacketData(PacketType.BREAK, PacketStatus.ON, audio_data=data)
            )
            mbreak = True
        if not self.drop_detected and self.drop_detector.detect(data):
            self.drop_detected = True
            self.send_packet_to_devices(
                PacketData(PacketType.DROP, PacketStatus.ON, audio_data=data)
            )
            drop = True
        if self.drop_detected and not self.drop_detector.detect(data):
            self.drop_detected = False
            self.send_packet_to_devices(
                PacketData(PacketType.DROP, PacketStatus.OFF, audio_data=data)
            )

        if self.kick_visualizer:
            self.kick_visualizer(
                data,
                beat_detected=beat,
                break_detected=mbreak,
                drop_detected=drop,
            )
        return True


def main() -> None:
    logger.info("Running on Lightshow version %s", VERSION)
    _update_available, update_message = is_update_available()
    logger.info(
        "Version status: %s",
        update_message
        if _update_available != ""
        else "Unable to fetch latest version info.",
    )
    logger.debug("OS: %s | Python: %s | Architecture: %s", OS, PYTHON_VERSION, ARCH)
    if OPENGL_AVAILABLE:
        logger.debug("Using OpenGL")
    else:
        logger.warning("Unable to use OpenGL. Expect poor performance")

    global ui_manager
    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    audio_handler = LoopbackAudioStreamHandler(SpectrumProcessor, config.global_config)
    listener = MainAudioListener(audio_handler)
    audio_handler.add_listener_on_init(listener)

    app = QApplication(sys.argv)
    app.setStyle(QStyleFactory.create("basic"))
    app.setApplicationName("lightshow")

    if os.name == "nt":
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "pastalapate.lightshow"
        )

    ICON_PATH = resource_path("src/lightshow/gui/assets/lightshow_icon.png")
    icon = QIcon(ICON_PATH)
    app.setWindowIcon(icon)

    timer = QTimer()
    timer.start(500)
    timer.timeout.connect(lambda: None)

    listener.kick_visualizer = SpikeDetectorVisualizer(listener.kick_detector)
    listener.freq_visualizer = FrequenciesVisualizer(
        sample_rate=audio_handler.sample_rate
    )
    listener.changed_visualizer_settings()

    UIManager.init_singleton(listener, audio_handler)
    ui_manager = UIManager.get()
    ui_manager.setProperty("_NET_WM_NAME", "Lightshow")
    ui_manager.resize(app.primaryScreen().size())
    listener.track_tracker.start()
    ui_manager.show()
    ui_manager._apply_initial_visibility()
    ui_manager.setWindowIcon(QIcon(ICON_PATH))

    sys.exit(app.exec())


def terminate():
    try:
        if ui_manager:
            ui_manager.stop()
    except Exception as e:
        logger.error(f"Error during shutdown: {e}")
        raise
