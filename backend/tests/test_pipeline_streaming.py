"""面试官语音流式转写 (doubao) 管线集成测试。

复用 test_pipeline_p0.py 的驱动模式: 同步跑 _interview_worker,
ASR worker 作为后台线程消费段队列。
"""
from __future__ import annotations

import importlib
import queue
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# 测试环境无 PortAudio: 用 stub 满足 services/audio.py 的 import 与类注解求值
import types as _types

sys.modules.setdefault(
    "sounddevice",
    _types.SimpleNamespace(
        InputStream=object,
        RawInputStream=object,
        OutputStream=object,
        WasapiSettings=object,
        query_devices=lambda *a, **k: [],
        query_hostapis=lambda *a, **k: [],
        default=_types.SimpleNamespace(device=None),
    ),
)

pipeline = importlib.import_module("api.assist.pipeline")


# ---------- 共享 fakes -------------------------------------------------------


class _FakeEngine:
    is_loaded = True

    def load_model(self):
        pass


class _FakeSession:
    def __init__(self):
        self.is_recording = True
        self.is_paused = False
        self.transcription_history = []
        self.qa_pairs = []
        self.capture_is_loopback = True


class _RecordingAudioCapture:
    SAMPLE_RATE = 16000

    def __init__(self):
        self.stop_calls: list = []
        self.stop_kwargs: list = []
        self.start_calls: list = []
        self.dropped_chunks_count = 0
        self._is_running = True

    @property
    def is_running(self):
        return self._is_running

    def start(self, *args, **kwargs):
        self.start_calls.append((args, kwargs))

    def stop(self, *args, **kwargs):
        self.stop_calls.append(args[0] if args else None)
        self.stop_kwargs.append(kwargs)

    def drain_audio_chunks(self, timeout=0.1, max_chunks=None):
        return []

    def get_audio_chunk(self, timeout=0.1):
        return None

    def compute_energy(self, chunk):
        return 0.0


def _wire_common_fakes(monkeypatch, audio_capture, session):
    monkeypatch.setattr(pipeline, "audio_capture", audio_capture)
    monkeypatch.setattr(pipeline, "get_session", lambda: session)
    monkeypatch.setattr(pipeline, "_try_flush_asr_merge_buffer", lambda *a, **kw: None)
    monkeypatch.setattr(pipeline, "_try_flush_asr_question_group", lambda *a, **kw: None)
    monkeypatch.setattr(pipeline, "_reset_asr_merge_buffer", lambda: None)
    monkeypatch.setattr(pipeline, "_reset_pending_asr_group", lambda: None)
    pipeline._stop_event.clear()
    pipeline._flush_stop_event.clear()
    pipeline._pause_event.clear()
    pipeline._interview_thread = None
    pipeline._interviewer_asr_thread = None
    pipeline._flush_thread = None
    pipeline._interviewer_runtime = None
    pipeline._last_interviewer_runtime_snapshot = None


# ---------- 流式 fakes -------------------------------------------------------


class _FakeStream:
    def __init__(self, *, final_text: str = "", partials=None):
        self.feeds: list[int] = []
        self.aborted = False
        self.has_error = False
        self._final = final_text
        self._partials = list(partials or [""])
        self._pi = 0

    @property
    def latest_partial(self) -> str:
        return self._partials[min(self._pi, len(self._partials) - 1)]

    def feed(self, audio, sample_rate=16000):
        self.feeds.append(len(audio))
        if self._pi < len(self._partials) - 1:
            self._pi += 1

    def finish(self, timeout=3.0):
        return self._final

    def abort(self):
        self.aborted = True


class _FakeStreamingEngine:
    is_loaded = True

    def __init__(self, *, final_text: str = "", partials=None):
        self.streams: list[_FakeStream] = []
        self.open_calls = 0
        self._final = final_text
        self._partials = partials

    def load_model(self):
        pass

    def open_stream(self, position="", language="zh"):
        self.open_calls += 1
        s = _FakeStream(final_text=self._final, partials=self._partials)
        self.streams.append(s)
        return s


def _streaming_cfg(**overrides):
    base = {
        "position": "",
        "language": "zh",
        "stt_provider": "doubao",
        "interviewer_streaming_enabled": True,
        "silence_threshold": 0.01,
        "silence_duration": 0.0,
        "assist_vad_min_speech_sec": 0.1,
        "assist_vad_max_speech_sec": 5.0,
        "transcription_min_sig_chars": 1,
    }
    base.update(overrides)
    return type("Cfg", (), base)()


class _StreamingFakeVAD:
    """前 N-1 次 feed 返回 None 且 has_pending_audio=True (流式喂尾), 第 N 次 flush。"""

    flush_at = 10
    drop_instead = False

    def __init__(self, *args, **kwargs):
        self.last_flush_reason = "silence"
        self._calls = 0
        self._pending: list = []
        self.has_pending_audio = True

    def feed(self, chunk):
        self._calls += 1
        self._pending.append(chunk)
        if self.drop_instead and self._calls >= self.flush_at:
            self._pending = []
            self.has_pending_audio = False
            return None
        if self._calls >= self.flush_at:
            seg = np.concatenate(self._pending)
            self._pending = []
            self.has_pending_audio = False
            return seg
        return None

    def pending_audio(self):
        return np.concatenate(self._pending) if self._pending else None

    def flush(self):
        return None


def _drive_streaming_worker(monkeypatch, vad_cls, engine, cfg, batches, *, records):
    audio = _RecordingAudioCapture()
    session = _FakeSession()
    _wire_common_fakes(monkeypatch, audio, session)
    monkeypatch.setattr(pipeline, "get_stt_engine", lambda: engine)
    monkeypatch.setattr(pipeline, "VADBuffer", vad_cls)
    monkeypatch.setattr(pipeline, "get_config", lambda: cfg)
    monkeypatch.setattr(pipeline, "broadcast", lambda data: records["broadcasts"].append(data))
    monkeypatch.setattr(
        pipeline,
        "_append_transcription_fragment",
        lambda *a, **kw: records["appended"].append((a, kw)),
    )
    monkeypatch.setattr(
        pipeline,
        "transcribe_with_fallback",
        lambda *a, **kw: records["fallback_calls"].append(1) or "批式文本",
    )

    pending = list(batches)

    def _drain(timeout=0.1, max_chunks=None):
        if pending:
            return pending.pop(0)
        pipeline._stop_event.set()
        return []

    audio.drain_audio_chunks = _drain
    audio.get_audio_chunk = lambda timeout=0.1: None
    pipeline._interview_worker()


def _wait_records(records, key, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and not records[key]:
        time.sleep(0.05)


# ---------- 测试 -------------------------------------------------------------


def test_interviewer_streaming_publishes_partials_and_force_flushes_final(monkeypatch):
    engine = _FakeStreamingEngine(final_text="你好 我是面试官", partials=["", "你", "你好"])
    records = {"broadcasts": [], "appended": [], "fallback_calls": []}
    speech = np.ones(3200, dtype=np.float32) * 0.1
    _drive_streaming_worker(
        monkeypatch,
        _StreamingFakeVAD,
        engine,
        _streaming_cfg(),
        [[np.concatenate([speech, np.zeros(3200, dtype=np.float32)])]],
        records=records,
    )

    _wait_records(records, "appended")
    assert records["appended"], "ASR worker 应处理段并发布终稿"
    args = records["appended"][0][0]
    assert args[2] == "你好 我是面试官"
    assert args[4] is True  # force_flush_tail
    assert records["fallback_calls"] == []
    assert engine.open_calls == 1
    assert engine.streams[0].feeds, "说话过程中应增量喂流"

    partials = [b for b in records["broadcasts"] if b.get("type") == "transcription_partial"]
    assert partials
    assert all(p["segment_id"].startswith("istream-") for p in partials)
    assert partials[-1]["text"] == "你好"


def test_interviewer_streaming_finish_empty_falls_back_to_batch(monkeypatch):
    engine = _FakeStreamingEngine(final_text="")
    records = {"broadcasts": [], "appended": [], "fallback_calls": []}
    speech = np.ones(3200, dtype=np.float32) * 0.1
    _drive_streaming_worker(
        monkeypatch,
        _StreamingFakeVAD,
        engine,
        _streaming_cfg(),
        [[np.concatenate([speech, np.zeros(3200, dtype=np.float32)])]],
        records=records,
    )

    _wait_records(records, "appended")
    assert records["appended"]
    args = records["appended"][0][0]
    assert args[2] == "批式文本"
    assert args[4] is False
    assert records["fallback_calls"] == [1]


def test_interviewer_streaming_disabled_uses_legacy_path(monkeypatch):
    engine = _FakeStreamingEngine(final_text="你好")
    records = {"broadcasts": [], "appended": [], "fallback_calls": []}
    speech = np.ones(1600, dtype=np.float32) * 0.1
    _drive_streaming_worker(
        monkeypatch,
        _StreamingFakeVAD,
        engine,
        _streaming_cfg(interviewer_streaming_enabled=False),
        [[np.concatenate([speech, np.zeros(1600, dtype=np.float32)])]],
        records=records,
    )

    _wait_records(records, "appended")
    assert records["appended"]
    assert engine.open_calls == 0
    assert records["fallback_calls"] == [1]
    assert not [b for b in records["broadcasts"] if b.get("type") == "transcription_partial"]
    assert records["appended"][0][0][4] is False


def test_interviewer_streaming_aborts_stream_when_vad_drops_short_utterance(monkeypatch):
    class _DropVAD(_StreamingFakeVAD):
        flush_at = 5
        drop_instead = True

    engine = _FakeStreamingEngine(final_text="你好", partials=["", "短"])
    records = {"broadcasts": [], "appended": [], "fallback_calls": []}
    noise = np.ones(3200, dtype=np.float32) * 0.1
    _drive_streaming_worker(
        monkeypatch,
        _DropVAD,
        engine,
        _streaming_cfg(),
        [[noise]],
        records=records,
    )

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not engine.streams:
        time.sleep(0.05)
    assert engine.streams, "说话期间应开流"
    assert engine.streams[0].aborted, "短句被 VAD 丢弃后应关流"


def test_emit_interviewer_segment_aborts_stream_of_dropped_segment():
    runtime = pipeline._new_interviewer_runtime()
    runtime.segment_queue = queue.Queue(maxsize=1)
    old_stream = _FakeStream()
    old_segment = pipeline.InterviewerSegment(
        audio=np.ones(1600, dtype=np.float32),
        sample_rate=16000,
        started_mono=0.0,
        ended_mono=0.1,
        audio_sec=0.1,
        flush_reason="silence",
        capture_is_loopback=True,
        stream_session=old_stream,
    )
    new_segment = pipeline.InterviewerSegment(
        audio=np.ones(3200, dtype=np.float32),
        sample_rate=16000,
        started_mono=0.2,
        ended_mono=0.4,
        audio_sec=0.2,
        flush_reason="max_speech",
        capture_is_loopback=True,
    )
    runtime.segment_queue.put_nowait(old_segment)

    pipeline._emit_interviewer_segment(runtime, new_segment)

    kept = runtime.segment_queue.get_nowait()
    assert kept.flush_reason == "max_speech"
    assert runtime.segment_dropped == 1
    assert old_stream.aborted is True
