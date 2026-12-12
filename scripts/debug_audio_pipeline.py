#!/usr/bin/env python3
"""Headless probe for the queued audio pipeline (no GUI required).

Exercises the contracts an alternative audio source (roadmap step 1:
file playback) must satisfy:

- QueuedAudioCapture chunk conditioning: mono mixdown, pad, trim and the
  source-specific normalization hook.
- Bounded queue + listener dispatch via process_queued_samples(),
  including False-unsubscribe semantics.
- QueuedAudioStreamHandler mechanics: pending listeners, device-change
  listeners, stop_stream() no-op safety, listener preservation on stop.
- With --loopback: a real end-to-end capture - a quiet 1s tone is played
  on the speaker matching the configured loopback device while the
  pipeline drains it.

Usage:
    uv run python scripts/debug_audio_pipeline.py [--loopback]
"""

import argparse
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import cast

import numpy as np
import soundcard as sc
import soundfile as sf

from lightshow.audio.data import AudioData
from lightshow.audio.processors import SpectrumProcessor
from lightshow.audio.streams import (
    FileAudioCapture,
    FileAudioStreamHandler,
    LoopbackAudioCapture,
    LoopbackAudioStreamHandler,
    QueuedAudioCapture,
)
from lightshow.audio.types import Processor
from lightshow.core.config import global_config

FAILURES: list[str] = []

# A single handler instance stands in for the app's handler; captures only
# need it for AudioListener construction and device-change bookkeeping.
HANDLER = LoopbackAudioStreamHandler(SpectrumProcessor, global_config)


def check(label: str, condition: bool, detail: str = "") -> bool:
    status = "PASS" if condition else "FAIL"
    suffix = f" ({detail})" if detail else ""
    print(f"[{status}] {label}{suffix}")
    if not condition:
        FAILURES.append(label)
    return condition


class PassthroughProcessor(Processor):
    """Minimal processor: keeps the raw samples, wrapped in AudioData."""

    def __init__(self, chunk_size: int = 1024, sample_rate: int = 44100):
        super().__init__(chunk_size, sample_rate)

    def process(self, data: np.ndarray) -> AudioData:
        return AudioData(data)

    def reset(self) -> None:
        pass


def make_capture() -> QueuedAudioCapture:
    return QueuedAudioCapture(
        processor=PassthroughProcessor(),
        stream_handler=HANDLER,
        chunk_size=1024,
        sample_rate=44100,
    )


def test_conditioning() -> None:
    capture = make_capture()

    # mono 1D, exact size
    capture._enqueue(np.full(1024, 0.5, dtype=np.float32))
    chunk = capture.sample_queue.get_nowait()
    check("enqueue mono keeps 1024 frames", chunk.shape == (1024,))
    check("enqueue mono passes samples through", np.allclose(chunk, 0.5))

    # 2D stereo -> first channel
    stereo = np.zeros((1024, 2), dtype=np.float32)
    stereo[:, 0] = 0.25
    stereo[:, 1] = 0.9
    capture._enqueue(stereo)
    check(
        "enqueue stereo mixes down to channel 0",
        np.allclose(capture.sample_queue.get_nowait(), 0.25),
    )

    # short -> zero padded
    capture._enqueue(np.full(512, 0.1, dtype=np.float32))
    padded = capture.sample_queue.get_nowait()
    check(
        "short chunk is padded to chunk_size",
        padded.shape == (1024,) and np.allclose(padded[512:], 0.0),
    )

    # long -> trimmed
    capture._enqueue(np.full(2048, 0.2, dtype=np.float32))
    check(
        "long chunk is trimmed to chunk_size",
        capture.sample_queue.get_nowait().shape == (1024,),
    )

    check(
        "audio_buffer keeps the latest chunk", capture.audio_buffer[-1].shape == (1024,)
    )


def test_loopback_normalization() -> None:
    capture = LoopbackAudioCapture(
        processor=PassthroughProcessor(), stream_handler=HANDLER, loopback_mic=None
    )
    quiet = np.full(1024, 0.05, dtype=np.float32)
    hot = np.full(1024, 1.5, dtype=np.float32)
    normal = np.full(1024, 0.5, dtype=np.float32)

    check(
        "loopback boosts quiet chunks x5",
        np.allclose(capture._normalize_samples(quiet), 0.25),
    )
    check(
        "loopback clamps hot chunks", np.allclose(capture._normalize_samples(hot), 1.0)
    )
    check(
        "loopback leaves normal chunks alone",
        np.allclose(capture._normalize_samples(normal), 0.5),
    )

    base = make_capture()
    check(
        "base normalization is identity",
        np.allclose(base._normalize_samples(quiet), 0.05),
    )


def test_dispatch() -> None:
    capture = make_capture()
    seen: list[AudioData] = []

    def keep_listener(data: AudioData) -> bool:
        seen.append(data)
        return True

    def drop_listener(data: AudioData) -> bool:
        return False

    capture.add_listener(keep_listener)
    capture.add_listener(drop_listener)
    for _ in range(3):
        capture._enqueue(np.zeros(1024, dtype=np.float32))
    capture.process_queued_samples()
    check("drain dispatches every queued chunk", len(seen) == 3, f"{len(seen)}/3")
    check(
        "returning False unsubscribes a listener",
        drop_listener not in capture.listeners,
    )
    check("queue is empty after drain", capture.sample_queue.empty())

    # max_per_frame caps the drain
    for _ in range(40):
        capture._enqueue(np.zeros(1024, dtype=np.float32))
    capture.process_queued_samples(max_per_frame=5)
    check(
        "max_per_frame caps the drain",
        capture.sample_queue.qsize() == 35,
        f"qsize={capture.sample_queue.qsize()}",
    )


def test_clear_buffers() -> None:
    capture = make_capture()
    capture._enqueue(np.zeros(1024, dtype=np.float32))
    capture._enqueue(np.zeros(1024, dtype=np.float32))
    capture.clear_buffers()
    check(
        "clear_buffers empties queue and buffer",
        capture.sample_queue.empty() and len(capture.audio_buffer) == 0,
    )


def test_handler_mechanics() -> None:
    handler = LoopbackAudioStreamHandler(SpectrumProcessor, global_config)

    def on_change(capture: QueuedAudioCapture) -> None:
        pass

    handler.add_device_change_listener(on_change)
    handler.add_listener_on_init(lambda data: True)
    check(
        "device-change listener registered",
        on_change in handler.device_change_listeners,
    )
    check("pending listener stored before start", len(handler.pending_listeners) == 1)

    handler.stop_stream()  # no capture yet - must be a safe no-op
    check("stop_stream without capture is safe", handler.audio_capture is None)
    handler.close()


def test_file_playback(audible: bool = False) -> None:
    class FakePlayer:
        def __init__(self) -> None:
            self.chunks: list[np.ndarray] = []

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def play(self, data: np.ndarray) -> None:
            self.chunks.append(data.copy())
            time.sleep(len(data) / 8000)

    class FakeSpeaker:
        def __init__(self) -> None:
            self.sink = FakePlayer()

        def player(self, *_args):
            return self.sink

    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "probe.wav"
        sf.write(path, np.r_[np.full(8000, 0.1), np.full(8000, 0.6)], 8000)
        handler = FileAudioStreamHandler(SpectrumProcessor, global_config, path, False)
        handler.setup_device()
        check("file sample rate configures processor", handler.sample_rate == 8000)
        fake = FakeSpeaker()
        speaker = sc.default_speaker() if audible else fake
        capture = FileAudioCapture(
            PassthroughProcessor(400, 8000),
            handler,
            path,
            speaker=cast(sc._Speaker, speaker),
            chunk_size=400,
            sample_rate=8000,
        )
        capture.play()
        time.sleep(0.13)
        capture.pause()
        capture.seek(1.2)
        check("seek clears queued audio", capture.sample_queue.empty())
        capture.resume()
        time.sleep(0.15)
        capture.pause()
        check("file position advances after seek", capture.position >= 1.2)
        if not audible:
            check(
                "fake speaker receives audio after seek",
                any(np.mean(chunk) > 0.5 for chunk in fake.sink.chunks),
            )
        capture.stop()
        check("file stop resets position", capture.position == 0)


def test_real_loopback(seconds: float) -> None:
    handler = LoopbackAudioStreamHandler(SpectrumProcessor, global_config)
    treated: list[AudioData] = []

    def listener(data: AudioData) -> bool:
        treated.append(data)
        return True

    handler.add_listener_on_init(listener)
    handler.reinit_stream()

    # Wait for the reinit worker to resolve the device and start capture.
    capture: QueuedAudioCapture | None = None
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        capture = handler.audio_capture
        if capture is not None:
            break
        time.sleep(0.05)
    if not check(
        "loopback stream started",
        capture is not None,
        "no loopback device / init failed",
    ):
        handler.stop_stream()
        return

    assert isinstance(capture, LoopbackAudioCapture)
    # Loopback mic names equal their speaker names - play the probe tone on
    # the matching speaker so the configured monitor actually hears it.
    mic_name = str(capture.loopback_mic.name)

    def play_tone() -> None:
        t = np.linspace(0.0, 1.0, 44100, endpoint=False)
        tone = (0.05 * np.sin(2 * np.pi * 440.0 * t)).astype(np.float32)
        speaker = next(
            (s for s in sc.all_speakers() if mic_name in s.name or s.name == mic_name),
            sc.default_speaker(),
        )
        with speaker.player(samplerate=44100, channels=1) as player:
            player.play(tone)

    threading.Thread(target=play_tone, daemon=True, name="ProbeTone").start()

    drained_until = time.monotonic() + seconds
    while time.monotonic() < drained_until:
        capture.process_queued_samples()
        time.sleep(0.02)

    handler.stop_stream()
    check(
        "live loopback capture produced AudioData",
        len(treated) > 30,
        f"{len(treated)} chunks in ~{seconds:.0f}s",
    )
    peak = max((float(np.max(d.frequencies)) for d in treated), default=0.0)
    check("tone flowed through the analysis pipeline", peak > 0.0, f"peak={peak:.3e}")
    check(
        "stop preserves listeners for the next start",
        len(handler.pending_listeners) == 1,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--loopback",
        action="store_true",
        help="also run a short audible loopback capture test (plays a quiet 1s tone)",
    )
    parser.add_argument(
        "--file-audible",
        action="store_true",
        help="play the file probe through the default speaker",
    )
    args = parser.parse_args()

    test_conditioning()
    test_loopback_normalization()
    test_dispatch()
    test_clear_buffers()
    test_handler_mechanics()
    test_file_playback(audible=args.file_audible)
    if args.loopback:
        test_real_loopback(seconds=2.5)

    if FAILURES:
        print(f"\n{len(FAILURES)} check(s) failed: {', '.join(FAILURES)}")
        sys.exit(1)
    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
