import random
import time
import typing
from collections import deque

import numpy as np

from lightshow.audio.data import AudioData
from lightshow.core.logger import Logger
from lightshow.core.tempo import BeatTracker
from lightshow.devices.device import PacketData
from lightshow.devices.moving_head.animation_factories import (
    BOUNCE_ANIMATION,
    CIRCLE_ANIMATION,
    LEMNISCATE_ANIMATION,
    SQUARE_ANIMATION,
    TRIANGLE_ANIMATION,
    AnimationFactory,
)
from lightshow.devices.moving_head.colors import (
    PALETTES,
    TRANSFORMERS,
    BasicRainbowPalette,
    BlankTransformer,
    ColorMode,
    ColorTransformer,
)
from lightshow.devices.moving_head.commands import (
    RGB,
    BaseServoCommand,
    FadeCommand,
    FlickerCommand,
    TopServoCommand,
)
from lightshow.devices.moving_head.types import (
    QUART_OUT,
    AbstractMHAnimation,
    FixtureCalibration,
    MHAnimationFrame,
)
from lightshow.devices.types import PacketStatus, PacketType

if typing.TYPE_CHECKING:
    from lightshow.devices.moving_head import MovingHead

NS_PER_S = 1e9

# TODO: Fix BreakCircle rainbow colors


def now_ns() -> int:
    return time.monotonic_ns()


DEFAULT_ANIMATIONS: tuple[AnimationFactory, ...] = (
    TRIANGLE_ANIMATION,
    CIRCLE_ANIMATION,
    LEMNISCATE_ANIMATION,
    SQUARE_ANIMATION,
    BOUNCE_ANIMATION,
)


class FrameLimiter:
    """Caps how often frames go to the fixture and tracks the achieved FPS."""

    def __init__(self, max_fps: int):
        self.min_interval_ns = NS_PER_S // max_fps
        self._next_ns = 0
        self._sent: deque[int] = deque(maxlen=max_fps * 2)

    def try_acquire(self, force: bool = False) -> bool:
        now = now_ns()
        if not force and now < self._next_ns:
            return False
        self._next_ns = now + self.min_interval_ns
        self._sent.append(now)
        return True

    @property
    def fps(self) -> float:
        if len(self._sent) < 2:
            return 0.0
        span_s = (self._sent[-1] - self._sent[0]) / NS_PER_S
        return (len(self._sent) - 1) / span_s if span_s > 0 else 0.0


class MovingHeadController:
    ANIM_CHANGE_AFTER_BEATS = 20
    BREAK_RAMP_S = 15.0  # break length at which the post-break hold is maxed out
    BREAK_ADDED_TIME_MAX = 3.0  # s
    BREAK_FLASH_MIN_NS = NS_PER_S
    FPS_REPORT_EVERY_NS = 2 * NS_PER_S

    def __init__(self, device: MovingHead):
        from lightshow.core.config import _Settings, global_config

        self.device: MovingHead = device
        self.logger = Logger(f"MovingHeadController{{{device.id}}}")

        self.limiter = FrameLimiter(global_config.settings[_Settings.MAX_FPS] or 60)
        self.beats = BeatTracker()

        # flags
        self.blackout = False
        self.waiting_music = False
        self.breaking = False
        self.disable_anim_change = False
        self.beats_since_anim_change: int = 0
        self.current_fps: float = 0.0

        # private state
        self.BREAK_ADDED_TIME_CURVE = QUART_OUT
        self._break_started_ns: int = 0
        self._hold_until_ns: int = (
            0  # After break, due to FlickerCommand, wait until x to send frames
        )
        self._last_tick_ns: int = now_ns()
        self._last_fps_report_ns: int = 0
        self._active_oneshot: FadeCommand | FlickerCommand | None = None

        self.latest_audio_data = AudioData(np.zeros(20000))

        # colors
        self.color_mode: ColorMode = BasicRainbowPalette
        self.transformer: ColorTransformer = BlankTransformer()
        self._cached_color: RGB = RGB(0, 0, 0)

        # animations
        self.break_anim: AbstractMHAnimation = CIRCLE_ANIMATION(self.get_calib())
        self.anim_list: list[AbstractMHAnimation] = self._build_animations()
        self.current_anim: AbstractMHAnimation = random.choice(self.anim_list)
        self._activate(self.current_anim, self.color_mode, self.transformer)

    # animations

    def get_calib(self) -> FixtureCalibration:
        config = self.device.config
        return FixtureCalibration(
            base_range=(config.min_base_angle, config.max_base_angle),
            top_range=(config.min_top_angle, config.max_top_angle),
            invert_base=config.invert_base_angle,
            invert_top=config.invert_top_angle,
            servo_limits=(
                (self.device.runtime.min_angle, self.device.runtime.max_angle)
                if self.device.runtime.max_angle > self.device.runtime.min_angle
                else (0, 180)
            ),
        )

    def _build_animations(self) -> list[AbstractMHAnimation]:
        calib = self.get_calib()
        return [factory(calib) for factory in DEFAULT_ANIMATIONS]

    def rebuild_animations(self) -> None:
        # Called after calibration changed
        self.break_anim = CIRCLE_ANIMATION(self.get_calib())
        self.anim_list = self._build_animations()
        self._activate(self.random_animation(), self.color_mode, self.transformer)

    def random_animation(self) -> AbstractMHAnimation:
        candidates = [a for a in self.anim_list if a is not self.current_anim]
        return random.choice(candidates or self.anim_list)

    def random_color_mode(self) -> ColorMode:
        return random.choice(PALETTES)

    def random_transformer(self, anim: AbstractMHAnimation | None) -> ColorTransformer:
        available_transformers = (
            {t: w for t, w in TRANSFORMERS.items() if t.filter()(anim)}
            if anim is not None
            else TRANSFORMERS
        )

        total_weight = 0
        for weights in available_transformers.values():
            total_weight += weights

        index = random.uniform(0, total_weight)
        running_weight = 0
        for transformer, weight in available_transformers.items():
            if running_weight <= index < running_weight + weight:
                return transformer()
            running_weight += weight

        return next(iter(available_transformers.keys()))()

    def apply_random_style(self):
        self._activate(
            anim := self.random_animation(),
            self.random_color_mode(),
            self.random_transformer(anim),
        )

    def _activate(
        self,
        anim: AbstractMHAnimation,
        color_mode: ColorMode,
        transformer: ColorTransformer,
    ) -> None:
        self.current_anim = anim
        self.beats_since_anim_change = 0
        self.set_palette(color_mode)
        self.set_transformer(transformer)

    # public api
    def set_palette(self, color_mode: ColorMode | None = None) -> None:
        """Set the palette on the current animation. None = pick a random mode."""
        self.color_mode = color_mode or self.random_color_mode()
        self.device.runtime.current_animation = type(self.current_anim).NAME

    def set_transformer(self, transformer: ColorTransformer) -> None:
        self.transformer = transformer
        self.device.runtime.current_transformer = type(
            self.transformer or BlankTransformer()
        ).NAME

    def toggle_transformer(self, kind: type[ColorTransformer]) -> None:
        """Switch `kind` on, or back to Blank if it's already active."""
        active = isinstance(self.transformer, kind)
        self.set_transformer(BlankTransformer() if active else kind())

    def clear_transformer(self) -> None:
        self.set_transformer(BlankTransformer())

    def set_animation(self, factory: AnimationFactory) -> None:
        """Replace the current animation, keeping the palette and transformer."""
        self.current_anim = factory(self.get_calib())
        self.device.runtime.current_animation = type(self.current_anim).NAME
        self.beats_since_anim_change = 0

    def reverse_animation(self) -> None:
        self.current_anim.reverse()

    # packets

    def handlePacket(self, packet: PacketData) -> None:

        if self._handle_flicker(packet):
            return
        if self.blackout:
            self.device.send_command(RGB(0, 0, 0))
            return

        if packet.audio_data:
            self.latest_audio_data = packet.audio_data

        if (
            self.beats_since_anim_change > self.ANIM_CHANGE_AFTER_BEATS
            and not self.disable_anim_change
        ):
            self.apply_random_style()

        if packet.packet_type == PacketType.NEW_MUSIC:
            self._on_new_music(packet)
        elif packet.packet_type == PacketType.BREAK:
            self._on_break(packet)

        if self.breaking or self.waiting_music:
            self._send(self._advance(self.break_anim, beat=False))
            return

        if not self._holding():
            self._send(self._advance(self.current_anim, beat=False))
        if packet.packet_type == PacketType.BEAT:
            self._on_beat(packet)

    def _handle_flicker(self, packet: PacketData) -> bool:
        # Returns if packet was handled
        if packet.packet_type != PacketType.FLICKER:
            return False
        if packet.packet_status == PacketStatus.ON:
            # Flicker for 60s (stopped manually)
            self.device.send_command(FlickerCommand(RGB(255, 255, 255), 60_000))
            return True
        self.device.send_commands([RGB(0, 0, 0)])
        self._active_oneshot = None
        return False

    def _on_new_music(self, packet: PacketData) -> None:
        if packet.packet_status == PacketStatus.ON:
            self.waiting_music = True
            self.breaking = False
            self.beats.clear()
        else:
            self.waiting_music = False

    def _on_break(self, packet: PacketData) -> None:
        now = now_ns()
        if packet.packet_status == PacketStatus.ON:
            self._break_started_ns = now
            self.breaking = True
            return

        self.breaking = False
        duration_ns = now - self._break_started_ns
        self.beats.shift(duration_ns)

        ramp = min(duration_ns / NS_PER_S / self.BREAK_RAMP_S, 1.0)
        extra_s = self.BREAK_ADDED_TIME_CURVE(ramp) * self.BREAK_ADDED_TIME_MAX

        self.apply_random_style()
        if duration_ns > self.BREAK_FLASH_MIN_NS:
            self._hold_until_ns = now + int(extra_s * NS_PER_S)
            self.device.send_command(
                FlickerCommand(RGB(255, 255, 255), (2 + extra_s) * 1000)
            )

    def _on_beat(self, packet: PacketData) -> None:
        self._report_fps()
        if packet.packet_status == PacketStatus.OFF:
            return
        self.beats.record()
        if self._holding() or not self.beats.accept():
            return
        self.beats_since_anim_change += 1
        if random.random() < 1 / 12 and not self.device.manual:
            self.reverse_animation()
        self._send(self._advance(self.current_anim, beat=True), force=True)

    # helpers
    @property
    def filling(self) -> bool:
        return self.breaking or self.waiting_music

    def _holding(self) -> bool:
        return now_ns() < self._hold_until_ns

    def _advance(self, anim: AbstractMHAnimation, beat: bool) -> MHAnimationFrame:
        now = now_ns()
        dt = (now - self._last_tick_ns) / NS_PER_S
        self._last_tick_ns = now
        angles = anim.next(self.latest_audio_data, not beat, dt)
        color = self.color_mode() if beat else self._cached_color
        self._cached_color = color
        transformed = self.transformer.next(color, self.latest_audio_data)
        return MHAnimationFrame(
            duration=0,
            rgb=transformed,
            topServo=TopServoCommand(angles.top),
            baseServo=BaseServoCommand(angles.base),
        )

    def _send(self, frame: MHAnimationFrame, force: bool = False) -> None:
        # Send a frame, force ignores the limiter
        if frame["duration"] == -1:
            return
        if not self.limiter.try_acquire(force):
            return

        color = frame["rgb"]
        if isinstance(color, (FadeCommand, FlickerCommand)):
            # One-shot: send each object once, even if the animation keeps returning it
            if color is self._active_oneshot:
                color_cmds = []
            else:
                self._active_oneshot = color
                color_cmds = [color]
        else:
            color_cmds = [color]

        self.device.send_commands([*color_cmds, frame["baseServo"], frame["topServo"]])

    def _report_fps(self) -> None:
        now = now_ns()
        if now - self._last_fps_report_ns < self.FPS_REPORT_EVERY_NS:
            return

        self.current_fps = self.limiter.fps
        self._last_fps_report_ns = now
        # UIManager.get().stats_panel.update_fps(self.current_fps)
        self.device.runtime.fps = int(self.current_fps)
