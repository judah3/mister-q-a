from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import deque
from difflib import SequenceMatcher
from typing import Any

import numpy as np
from websockets.exceptions import ConnectionClosed
from websockets.legacy.server import WebSocketServerProtocol, serve

from app.ai import OpenAIQuestionAnswerer, QuestionRewriter
from app.core import ConfigStore, RuntimeConfig
from app.nlp import NlpPipeline, StreamingTranscriptionStabilizer
from app.nlp.question_realtime import QuestionSuggestionWorker, RealtimeQuestionDetector
from app.transcription import TranscriptionEngine

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
MAX_RING_SECONDS = 8
MICRO_INFER_WINDOW_SECONDS = 0.45
CONTEXT_INFER_WINDOW_SECONDS = 2.4
MIN_INFER_SECONDS = 0.18
MICRO_INFER_INTERVAL_SECONDS = 0.16
CONTEXT_INFER_INTERVAL_SECONDS = 0.4
AUDIO_ACTIVE_ON_RMS_THRESHOLD = 0.0009
AUDIO_ACTIVE_OFF_RMS_THRESHOLD = 0.00045
RMS_EMA_ALPHA = 0.2
IDLE_TIMEOUT_SECONDS = 1.4
MAX_QUEUE_CHUNKS = 64
MAX_PENDING_CHUNKS_PER_PASS = 48
STATUS_EMIT_INTERVAL_SECONDS = 0.08
FORCED_FINALIZE_INTERVAL_SECONDS = 5.5
FORCED_FINALIZE_MIN_WORDS = 18
PARTIAL_STALL_FINALIZE_SECONDS = 1.6
WS_PING_INTERVAL_SECONDS = 20
WS_PING_TIMEOUT_SECONDS = 90
QUESTION_GROUP_SILENCE_SECONDS = 1.1
QUESTION_EXTENSION_GUARD_SECONDS = 0.5
QUESTION_GROUP_MIN_WORDS = 4
QUESTION_GROUP_MIN_SCORE = 0.52
QUESTION_CONTEXT_LOOKBACK_LINES = 7
QUESTION_GROUP_ANCHORED_MIN_SCORE = 0.38
SILENCE_QUESTION_LOOKBACK_LINES = 8
SILENCE_QUESTION_MIN_SCORE = 0.44
QUESTION_DUPLICATE_WINDOW_SECONDS = 50.0
QUESTION_RECENT_CONTEXT_LINES = 10
QUESTION_RECENT_CONTEXT_CHARS = 520
MANUAL_TRIGGER_MIN_WORDS = 4
MANUAL_TRIGGER_MIN_SCORE = 0.36


class EngineServer:
    def __init__(self, host: str, port: int) -> None:
        self._host = host
        self._port = port

        self._config_store = ConfigStore()
        self._nlp = NlpPipeline()
        self._transcriber = TranscriptionEngine()

        self._ui_clients: set[WebSocketServerProtocol] = set()
        self._audio_clients: set[WebSocketServerProtocol] = set()
        self._audio_queue: asyncio.Queue[np.ndarray] = asyncio.Queue(maxsize=MAX_QUEUE_CHUNKS)

        self._last_audio_ts: float = 0.0
        self._last_active_audio_ts: float = 0.0
        self._stabilizer = StreamingTranscriptionStabilizer()
        self._latest_stable_partial: str = ""
        self._next_sentence_id = 0
        self._last_runtime_signature = ""
        self._audio_active = False
        self._rms_ema = 0.0
        self._last_status_emit_ts = 0.0
        self._last_forced_finalize_ts = 0.0
        self._last_partial_change_ts = 0.0
        self._latest_segment_timestamps: list[dict[str, object]] = []
        self._latest_partial_confidence: float = 0.0
        self._recent_finalized: deque[str] = deque(maxlen=24)
        self._ready_transcription_models: set[str] = set()
        self._warmup_task: asyncio.Task[None] | None = None
        self._ai_warmup_task: asyncio.Task[None] | None = None
        self._question_answerer = OpenAIQuestionAnswerer()
        self._question_rewriter = QuestionRewriter()
        self._question_detector = RealtimeQuestionDetector(model_path="models/question_cls.joblib")
        self._question_worker = QuestionSuggestionWorker(
            ai_func=self._ai_suggest_question,
            emit_func=self._broadcast,
        )
        self._question_group_parts: list[str] = []
        self._question_group_first_sentence_id = -1
        self._question_group_last_sentence_id = -1
        self._question_group_last_update_ts = 0.0
        self._question_group_last_extension_ts = 0.0
        self._recent_grouped_questions: deque[str] = deque(maxlen=24)
        self._recent_grouped_tokens: deque[tuple[float, set[str], str]] = deque(maxlen=36)
        self._recent_finalized_context: deque[tuple[int, str, bool, float]] = deque(maxlen=80)
        self._last_silence_scan_sentence_id = -1
        self._question_trigger_mode = "automatic"

    async def run_forever(self) -> None:
        processor_task = asyncio.create_task(self._audio_processor(), name="audio-processor")
        idle_task = asyncio.create_task(self._idle_monitor(), name="idle-monitor")
        await self._question_worker.start()
        async with serve(
            self._route_handler,
            self._host,
            self._port,
            ping_interval=WS_PING_INTERVAL_SECONDS,
            ping_timeout=WS_PING_TIMEOUT_SECONDS,
        ):
            logger.info("Engine server listening at ws://%s:%s", self._host, self._port)
            await asyncio.Future()

        processor_task.cancel()
        idle_task.cancel()
        if self._warmup_task is not None:
            self._warmup_task.cancel()
        if self._ai_warmup_task is not None:
            self._ai_warmup_task.cancel()
        await self._question_worker.stop()
        await self._transcriber.close()

    async def _route_handler(self, websocket: WebSocketServerProtocol, path: str) -> None:
        if path == "/audio":
            await self._handle_audio_socket(websocket)
            return
        if path == "/ws":
            await self._handle_ui_socket(websocket)
            return
        await websocket.close(code=1008, reason="Unsupported path")

    async def _handle_audio_socket(self, websocket: WebSocketServerProtocol) -> None:
        self._audio_clients.add(websocket)
        await self._broadcast({"type": "status", "payload": {"listening": True, "activeAudio": False, "latencyMs": 0, "rms": self._rms_ema}})

        try:
            async for message in websocket:
                if not isinstance(message, (bytes, bytearray)):
                    continue
                chunk = np.frombuffer(message, dtype=np.float32)
                if chunk.size == 0:
                    continue

                self._last_audio_ts = time.perf_counter()
                rms = float(np.sqrt(np.mean(np.square(chunk), dtype=np.float32)))
                self._rms_ema = (RMS_EMA_ALPHA * rms) + ((1.0 - RMS_EMA_ALPHA) * self._rms_ema)
                speech_detected = (
                    rms >= AUDIO_ACTIVE_ON_RMS_THRESHOLD
                    or self._rms_ema >= AUDIO_ACTIVE_ON_RMS_THRESHOLD
                    or (self._audio_active and (rms >= AUDIO_ACTIVE_OFF_RMS_THRESHOLD or self._rms_ema >= AUDIO_ACTIVE_OFF_RMS_THRESHOLD))
                )
                if speech_detected:
                    self._last_active_audio_ts = self._last_audio_ts
                    if not self._audio_active:
                        self._audio_active = True
                        self._last_forced_finalize_ts = self._last_audio_ts
                        await self._broadcast(
                            {
                                "type": "status",
                                "payload": {"listening": True, "activeAudio": True, "latencyMs": 0, "rms": self._rms_ema},
                            }
                        )
                if (self._last_audio_ts - self._last_status_emit_ts) >= STATUS_EMIT_INTERVAL_SECONDS:
                    self._last_status_emit_ts = self._last_audio_ts
                    await self._broadcast(
                        {
                            "type": "status",
                            "payload": {"listening": True, "activeAudio": self._audio_active, "latencyMs": 0, "rms": self._rms_ema},
                        }
                    )

                try:
                    self._audio_queue.put_nowait(chunk.copy())
                except asyncio.QueueFull:
                    _ = self._audio_queue.get_nowait()
                    self._audio_queue.put_nowait(chunk.copy())
        except ConnectionClosed:
            logger.info("Audio client disconnected")
        finally:
            self._audio_clients.discard(websocket)
            self._audio_active = False
            self._rms_ema = 0.0
            self._last_status_emit_ts = 0.0
            self._last_partial_change_ts = 0.0
            if not self._audio_clients:
                await self._broadcast({"type": "status", "payload": {"listening": False, "activeAudio": False, "latencyMs": 0, "rms": self._rms_ema}})

    async def _handle_ui_socket(self, websocket: WebSocketServerProtocol) -> None:
        self._ui_clients.add(websocket)
        await self._send_json(
            websocket,
            {
                "type": "status",
                "payload": {
                    "listening": bool(self._audio_clients),
                    "activeAudio": self._audio_active,
                    "latencyMs": 0,
                    "rms": self._rms_ema,
                },
            },
        )

        try:
            async for raw in websocket:
                if not isinstance(raw, str):
                    continue
                await self._handle_ui_message(raw)
        except ConnectionClosed:
            logger.info("UI client disconnected")
        finally:
            self._ui_clients.discard(websocket)

    async def _handle_ui_message(self, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            await self._broadcast_error("Invalid JSON control message")
            return

        msg_type = msg.get("type")
        payload = msg.get("payload") or {}

        if msg_type == "update_config":
            question_trigger_mode = str(payload.get("questionTriggerMode", "automatic")).strip().lower()
            if question_trigger_mode not in {"automatic", "manual"}:
                question_trigger_mode = "automatic"
            normalized = {
                "source_language": payload.get("sourceLanguage", "en"),
                "whisper_model": payload.get("whisperModel", "medium"),
                "compute_mode": payload.get("computeMode", "cuda"),
                "enable_nlp": bool(payload.get("enableNlp", True)),
                "enable_raw_whisper": bool(payload.get("enableRawWhisper", False)),
                "enable_vad": bool(payload.get("enableVad", True)),
                "question_trigger_mode": question_trigger_mode,
                "ai_provider": str(payload.get("aiProvider", "ollama")).strip().lower() or "ollama",
                "ai_model": str(payload.get("aiModel", "llama3.1:8b")).strip() or "llama3.1:8b",
            }
            config = await self._config_store.update(normalized)
            self._question_trigger_mode = config.question_trigger_mode if config.question_trigger_mode in {"automatic", "manual"} else "automatic"
            await self._emit_model_status(
                component="transcription",
                model=config.whisper_model,
                status="ready" if config.whisper_model in self._ready_transcription_models else "not_downloaded",
            )
            if self._warmup_task is not None:
                self._warmup_task.cancel()
            self._warmup_task = asyncio.create_task(self._warmup_models(config), name="model-warmup")
            if self._ai_warmup_task is not None:
                self._ai_warmup_task.cancel()
            self._ai_warmup_task = asyncio.create_task(
                self._warmup_ai_provider(config.ai_provider, config.ai_model),
                name="ai-provider-warmup",
            )
            logger.info("Engine config updated")
            return

        if msg_type == "question_manual_trigger":
            await self._handle_manual_question_trigger()
            return

        if msg_type == "clear":
            self._stabilizer = StreamingTranscriptionStabilizer()
            self._latest_stable_partial = ""
            self._next_sentence_id = 0
            self._last_forced_finalize_ts = 0.0
            self._last_partial_change_ts = 0.0
            self._latest_segment_timestamps = []
            self._latest_partial_confidence = 0.0
            self._recent_finalized.clear()
            self._clear_question_group_buffer()
            self._recent_finalized_context.clear()
            self._recent_grouped_tokens.clear()
            self._last_silence_scan_sentence_id = -1
            await self._question_answerer.reset_session()
            return

    async def _warmup_models(self, config: RuntimeConfig) -> None:
        try:
            await self._emit_model_status("transcription", config.whisper_model, "downloading")
            await self._transcriber.warmup(config)
            self._ready_transcription_models.add(config.whisper_model)
            await self._emit_model_status("transcription", config.whisper_model, "ready")
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.exception("Model warmup failed")
            await self._broadcast_error(str(exc))

    async def _warmup_ai_provider(self, provider: str, model: str) -> None:
        try:
            await self._question_answerer.warmup_provider(provider=provider, model=model)
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("AI provider warmup failed")

    async def _emit_model_status(self, component: str, model: str, status: str) -> None:
        await self._broadcast(
            {
                "type": "model_status",
                "payload": {
                    "component": component,
                    "model": model,
                    "status": status,
                },
            }
        )

    async def _audio_processor(self) -> None:
        ring = np.zeros(0, dtype=np.float32)
        last_micro_infer = 0.0
        last_context_infer = 0.0

        while True:
            chunk = await self._audio_queue.get()
            pending = [chunk]
            backlog = self._audio_queue.qsize()
            if backlog > MAX_PENDING_CHUNKS_PER_PASS:
                drop_count = backlog - MAX_PENDING_CHUNKS_PER_PASS
                for _ in range(drop_count):
                    _ = self._audio_queue.get_nowait()
            while not self._audio_queue.empty():
                pending.append(self._audio_queue.get_nowait())

            merged = np.concatenate(pending)
            ring = np.concatenate((ring, merged))
            max_samples = SAMPLE_RATE * MAX_RING_SECONDS
            if ring.size > max_samples:
                ring = ring[-max_samples:]

            now = time.perf_counter()
            if ring.size < int(SAMPLE_RATE * MIN_INFER_SECONDS):
                continue

            config = await self._config_store.get()

            try:
                if now - last_micro_infer >= MICRO_INFER_INTERVAL_SECONDS:
                    micro_samples = int(SAMPLE_RATE * MICRO_INFER_WINDOW_SECONDS)
                    micro_audio = ring[-micro_samples:] if ring.size > micro_samples else ring
                    micro_result = await self._transcriber.transcribe(micro_audio.copy(), config)
                    await self._emit_runtime_status()
                    await self._process_transcript(micro_result, config, phase="interim")
                    last_micro_infer = now

                if now - last_context_infer >= CONTEXT_INFER_INTERVAL_SECONDS:
                    context_samples = int(SAMPLE_RATE * CONTEXT_INFER_WINDOW_SECONDS)
                    context_audio = ring[-context_samples:] if ring.size > context_samples else ring
                    context_result = await self._transcriber.transcribe(context_audio.copy(), config)
                    await self._emit_runtime_status()
                    await self._process_transcript(context_result, config, phase="refined")
                    last_context_infer = now
            except Exception as exc:
                logger.exception("Processing error")
                await self._broadcast_error(str(exc))

    async def _emit_runtime_status(self) -> None:
        runtime = self._transcriber.runtime_info()
        signature = f"{runtime['device']}:{runtime['computeType']}"
        if signature == self._last_runtime_signature:
            return
        self._last_runtime_signature = signature
        await self._broadcast(
            {
                "type": "status",
                "payload": {
                    "listening": bool(self._audio_clients),
                    "activeAudio": self._audio_active,
                    "latencyMs": 0,
                    "rms": self._rms_ema,
                    "device": runtime["device"],
                    "computeType": runtime["computeType"],
                },
            }
        )

    async def _idle_monitor(self) -> None:
        while True:
            await asyncio.sleep(0.2)
            if not self._audio_active:
                continue
            if not self._audio_clients:
                self._audio_active = False
                self._rms_ema = 0.0
                continue
            now = time.perf_counter()
            if now - self._last_active_audio_ts >= IDLE_TIMEOUT_SECONDS:
                self._audio_active = False
                config = await self._config_store.get()
                await self._finalize_pending_partial(config)
                await self._maybe_flush_grouped_question(time.perf_counter(), force=True)
                if self._question_trigger_mode == "automatic":
                    await self._maybe_submit_question_on_silence()
                await self._broadcast(
                    {
                        "type": "status",
                        "payload": {
                            "listening": True,
                            "activeAudio": False,
                            "latencyMs": 0,
                            "rms": self._rms_ema,
                        },
                    }
                )
                continue

            if (
                self._latest_stable_partial.strip()
                and self._last_partial_change_ts > 0
                and (now - self._last_partial_change_ts) >= PARTIAL_STALL_FINALIZE_SECONDS
            ):
                config = await self._config_store.get()
                await self._finalize_pending_partial(config)
                self._last_partial_change_ts = now
            await self._maybe_flush_grouped_question(now, force=False)

    async def _process_transcript(self, transcript_result: dict[str, Any], config: RuntimeConfig, phase: str) -> None:
        raw_text = self._nlp.normalize_text(str(transcript_result.get("text", "")))
        segments = transcript_result.get("segments", [])
        self._latest_segment_timestamps = segments if isinstance(segments, list) else []
        confidence = self._estimate_transcription_confidence(self._latest_segment_timestamps)
        self._latest_partial_confidence = confidence
        if not raw_text:
            return

        latency_ms = int((time.perf_counter() - self._last_audio_ts) * 1000) if self._last_audio_ts else 0
        if phase == "interim":
            question = self._question_detector.detect(raw_text, is_final=False)
            await self._broadcast(
                {
                    "type": "transcription_partial",
                    "payload": {
                        "text": raw_text,
                        "latencyMs": latency_ms,
                        "timestamps": self._latest_segment_timestamps,
                        "phase": "interim",
                        "confidence": confidence,
                        "isQuestion": question.is_question,
                        "questionScore": question.score,
                        "questionReason": question.reason,
                    },
                }
            )
            return

        segment_finalized = self._extract_stable_segment_sentences(self._latest_segment_timestamps)
        if segment_finalized:
            await self._emit_finalized_sentences(segment_finalized, config, latency_ms)

        stable_partial = self._stabilizer.process_partial(raw_text)
        if stable_partial != self._latest_stable_partial:
            question = self._question_detector.detect(stable_partial, is_final=False)
            self._latest_stable_partial = stable_partial
            self._last_partial_change_ts = time.perf_counter()
            if config.enable_raw_whisper and stable_partial:
                await self._broadcast(
                    {
                        "type": "transcription_raw",
                        "payload": {
                            "text": stable_partial,
                            "latencyMs": latency_ms,
                            "timestamps": self._latest_segment_timestamps,
                        },
                    }
                )
            await self._broadcast(
                {
                    "type": "transcription_partial",
                    "payload": {
                        "text": stable_partial,
                        "latencyMs": latency_ms,
                        "timestamps": self._latest_segment_timestamps,
                        "phase": "refined",
                        "confidence": confidence,
                        "isQuestion": question.is_question,
                        "questionScore": question.score,
                        "questionReason": question.reason,
                    },
                }
            )

        if self._should_force_finalize(stable_partial):
            forced = self._stabilizer.process_final(stable_partial, silence=False, vad_end=False)
            forced_finalized = [str(x) for x in forced.get("finalized", []) if str(x).strip()]
            if forced_finalized:
                self._last_forced_finalize_ts = time.perf_counter()
                await self._emit_finalized_sentences(forced_finalized, config, latency_ms)
            next_partial = str(forced.get("partial", "")).strip()
            if next_partial != self._latest_stable_partial:
                question = self._question_detector.detect(next_partial, is_final=False)
                self._latest_stable_partial = next_partial
                self._last_partial_change_ts = time.perf_counter()
                await self._broadcast(
                    {
                        "type": "transcription_partial",
                        "payload": {
                            "text": next_partial,
                            "latencyMs": latency_ms,
                            "timestamps": self._latest_segment_timestamps,
                            "phase": "refined",
                            "confidence": confidence,
                            "isQuestion": question.is_question,
                            "questionScore": question.score,
                            "questionReason": question.reason,
                        },
                    }
                )

        finalized = self._stabilizer.consume_pending_finalized()
        if finalized:
            await self._emit_finalized_sentences(finalized, config, latency_ms)

    def _extract_stable_segment_sentences(self, raw_segments: list[dict[str, object]]) -> list[str]:
        if not raw_segments:
            return []

        max_end = 0.0
        for segment in raw_segments:
            end = segment.get("end")
            if isinstance(end, (int, float)) and float(end) > max_end:
                max_end = float(end)

        out: list[str] = []
        for segment in raw_segments:
            text = self._nlp.normalize_text(str(segment.get("text", "")))
            if not text:
                continue

            end = segment.get("end")
            end_f = float(end) if isinstance(end, (int, float)) else None
            ends_with_terminal = text.endswith((".", "?", "!"))
            words = len(text.split())

            is_trailing_unstable = end_f is None or (max_end - end_f) < 0.35
            if is_trailing_unstable and not ends_with_terminal:
                continue
            if words < 3 and not ends_with_terminal:
                continue
            out.append(text)
        return out

    async def _finalize_pending_partial(self, config: RuntimeConfig) -> None:
        if not self._latest_stable_partial.strip():
            return
        latency_ms = int((time.perf_counter() - self._last_audio_ts) * 1000) if self._last_audio_ts else 0
        final_result = self._stabilizer.process_final(self._latest_stable_partial, silence=True, vad_end=False)
        finalized = [str(x) for x in final_result.get("finalized", []) if str(x).strip()]
        if finalized:
            await self._emit_finalized_sentences(finalized, config, latency_ms)
        next_partial = str(final_result.get("partial", "")).strip()
        question = self._question_detector.detect(next_partial, is_final=False)
        self._latest_stable_partial = next_partial
        await self._broadcast(
            {
                "type": "transcription_partial",
                "payload": {
                    "text": next_partial,
                    "latencyMs": latency_ms,
                    "phase": "refined",
                    "confidence": self._latest_partial_confidence,
                    "isQuestion": question.is_question,
                    "questionScore": question.score,
                    "questionReason": question.reason,
                },
            }
        )

    async def _emit_finalized_sentences(self, sentences: list[str], config: RuntimeConfig, latency_ms: int) -> None:
        for final_sentence in sentences:
            if not final_sentence:
                continue
            if self._is_duplicate_final(final_sentence):
                continue
            sentence_id = self._next_sentence_id
            self._next_sentence_id += 1
            self._remember_final(final_sentence)
            detected = (
                self._nlp.detect_language(final_sentence, default=config.source_language)
                if config.enable_nlp
                else config.source_language
            )
            question = self._question_detector.detect(final_sentence, is_final=True)
            self._recent_finalized_context.append((sentence_id, final_sentence, question.is_question, question.score))
            await self._broadcast(
                {
                    "type": "transcription_final",
                    "payload": {
                        "sentenceId": sentence_id,
                        "text": final_sentence,
                        "language": detected,
                        "latencyMs": latency_ms,
                        "timestamps": self._latest_segment_timestamps,
                        "isQuestion": question.is_question,
                        "questionScore": question.score,
                        "questionReason": question.reason,
                    },
                }
            )
            await self._process_question_group_candidate(
                sentence_id=sentence_id,
                sentence=final_sentence,
                is_question=question.is_question,
                score=question.score,
            )

    def _remember_final(self, sentence: str) -> None:
        normalized = self._normalize_sentence(sentence)
        if normalized:
            self._recent_finalized.append(normalized)

    def _is_duplicate_final(self, sentence: str) -> bool:
        candidate = self._normalize_sentence(sentence)
        if not candidate:
            return True
        for previous in self._recent_finalized:
            if candidate == previous:
                return True
            ratio = SequenceMatcher(None, candidate, previous).ratio()
            if ratio >= 0.94:
                return True
            if len(candidate) >= 24 and (candidate in previous or previous in candidate):
                return True
        return False

    def _normalize_sentence(self, value: str) -> str:
        lowered = value.strip().lower()
        compact = " ".join(lowered.split())
        return "".join(ch for ch in compact if ch.isalnum() or ch.isspace())

    def _should_force_finalize(self, partial: str) -> bool:
        if not partial:
            return False
        if not self._audio_active:
            return False
        words = len(partial.split())
        if words < FORCED_FINALIZE_MIN_WORDS:
            return False
        now = time.perf_counter()
        return (now - self._last_forced_finalize_ts) >= FORCED_FINALIZE_INTERVAL_SECONDS

    def _estimate_transcription_confidence(self, segments: list[dict[str, object]]) -> float:
        if not segments:
            return 0.0
        weighted_total = 0.0
        weight_sum = 0.0
        for segment in segments:
            conf = self._segment_confidence(segment)
            start = segment.get("start")
            end = segment.get("end")
            if isinstance(start, (int, float)) and isinstance(end, (int, float)):
                duration = max(0.12, float(end) - float(start))
            else:
                duration = max(0.12, len(str(segment.get("text", ""))) / 16.0)
            weighted_total += conf * duration
            weight_sum += duration
        if weight_sum <= 0:
            return 0.0
        value = weighted_total / weight_sum
        return max(0.0, min(1.0, value))

    def _segment_confidence(self, segment: dict[str, object]) -> float:
        avg_logprob_raw = segment.get("avg_logprob")
        no_speech_raw = segment.get("no_speech_prob")
        avg_logprob = float(avg_logprob_raw) if isinstance(avg_logprob_raw, (int, float)) else -1.5
        no_speech_prob = float(no_speech_raw) if isinstance(no_speech_raw, (int, float)) else 1.0

        logprob_score = (avg_logprob + 1.5) / 1.4
        logprob_score = max(0.0, min(1.0, logprob_score))
        speech_score = max(0.0, min(1.0, 1.0 - no_speech_prob))
        return (0.65 * logprob_score) + (0.35 * speech_score)

    async def _broadcast_error(self, message: str) -> None:
        await self._broadcast({"type": "error", "payload": {"message": message}})

    async def _submit_detected_question(self, sentence_id: int, question: str, *, force: bool) -> bool:
        if self._question_trigger_mode != "automatic" and not force:
            return False
        await self._question_worker.submit(sentence_id, question)
        return True

    async def _handle_manual_question_trigger(self) -> None:
        config = await self._config_store.get()
        await self._finalize_pending_partial(config)

        candidate = self._build_manual_question_candidate()
        if candidate is None:
            await self._broadcast(
                {
                    "type": "question_status",
                    "payload": {
                        "sentenceId": -1,
                        "question": "",
                        "status": "error",
                        "message": "No clear interviewer question detected from recent transcription.",
                    },
                }
            )
            return

        sentence_id, question = candidate
        await self._submit_detected_question(sentence_id, question, force=True)

    def _build_manual_question_candidate(self) -> tuple[int, str] | None:
        if self._question_group_parts:
            grouped = self._reconstruct_grouped_question().strip()
            if self._is_valid_manual_question(grouped):
                return self._question_group_last_sentence_id, grouped

        partial = self._clean_fragment(self._latest_stable_partial)
        if partial:
            partial_score = self._question_intent_score(partial)
            if partial_score >= MANUAL_TRIGGER_MIN_SCORE or self._has_question_anchor(partial):
                normalized_partial = partial if partial.endswith("?") else f"{partial}?"
                if self._is_valid_manual_question(normalized_partial):
                    sentence_id = self._recent_finalized_context[-1][0] if self._recent_finalized_context else -1
                    return sentence_id, normalized_partial

        if not self._recent_finalized_context:
            return None

        window = list(self._recent_finalized_context)[-SILENCE_QUESTION_LOOKBACK_LINES:]
        candidates: list[tuple[int, str]] = []
        for sentence_id, text, is_question, score in window:
            cleaned = self._clean_fragment(text)
            if not cleaned or self._is_turn_boundary_sentence(cleaned):
                continue
            if (
                is_question
                or score >= SILENCE_QUESTION_MIN_SCORE
                or self._is_question_candidate_sentence(cleaned, score)
                or self._is_question_continuation_sentence(cleaned)
            ):
                candidates.append((sentence_id, cleaned))

        if not candidates:
            return None

        merged = self._dedupe_and_merge_fragments([text for _, text in candidates]).strip()
        if not merged:
            return None
        merged = merged if merged.endswith("?") else f"{merged}?"
        if not self._is_valid_manual_question(merged):
            return None
        return candidates[-1][0], merged

    def _is_valid_manual_question(self, value: str) -> bool:
        text = value.strip()
        if not text:
            return False
        if len(text.split()) < MANUAL_TRIGGER_MIN_WORDS:
            return False
        score = self._question_intent_score(text)
        return score >= MANUAL_TRIGGER_MIN_SCORE or self._has_question_anchor(text)

    async def _ai_suggest_question(self, question: str) -> str:
        config = await self._config_store.get()
        recent_context = self._build_recent_transcript_context()
        rewritten_question = await self._question_rewriter.rewrite(
            question,
            provider=config.ai_provider,
            model=config.ai_model,
            recent_context=recent_context,
        )
        return await self._question_answerer.answer(
            rewritten_question,
            provider=config.ai_provider,
            model=config.ai_model,
            recent_context=recent_context,
        )

    def _build_recent_transcript_context(self) -> str:
        lines: list[str] = []
        for _, text, _is_q, _score in list(self._recent_finalized_context)[-QUESTION_RECENT_CONTEXT_LINES:]:
            cleaned = " ".join(text.strip().split())
            if not cleaned:
                continue
            lines.append(cleaned)
        if not lines:
            return ""
        joined = "\n".join(lines)
        if len(joined) <= QUESTION_RECENT_CONTEXT_CHARS:
            return joined
        return joined[-QUESTION_RECENT_CONTEXT_CHARS:]

    async def _process_question_group_candidate(self, sentence_id: int, sentence: str, is_question: bool, score: float) -> None:
        now = time.perf_counter()
        normalized = self._normalize_sentence(sentence)
        if not normalized:
            return

        if is_question or self._is_question_candidate_sentence(sentence, score):
            if not self._question_group_parts:
                self._question_group_first_sentence_id = sentence_id
            self._question_group_parts.append(sentence.strip())
            self._question_group_last_sentence_id = sentence_id
            self._question_group_last_update_ts = now
            if self._is_extension_question(sentence):
                self._question_group_last_extension_ts = now
            await self._maybe_flush_grouped_question(now, force=False)
            return

        if self._question_group_parts:
            if self._is_question_continuation_sentence(sentence):
                self._question_group_parts.append(sentence.strip())
                self._question_group_last_sentence_id = sentence_id
                self._question_group_last_update_ts = now
                self._question_group_last_extension_ts = now
                await self._maybe_flush_grouped_question(now, force=False)
                return
            if self._is_turn_boundary_sentence(sentence):
                await self._maybe_flush_grouped_question(now, force=True)
                return
            # Keep buffer alive and rely on silence window for flush.
            self._question_group_last_update_ts = now
            await self._maybe_flush_grouped_question(now, force=False)
            return

        # Keep single-sentence heuristic available if detector was close to threshold.
        if score >= QUESTION_GROUP_MIN_SCORE and len(sentence.split()) >= QUESTION_GROUP_MIN_WORDS:
            await self._submit_detected_question(sentence_id, sentence, force=False)

    async def _maybe_flush_grouped_question(self, now: float, force: bool) -> None:
        if not self._question_group_parts:
            return
        if not force:
            if (now - self._question_group_last_update_ts) < QUESTION_GROUP_SILENCE_SECONDS:
                return
            if (now - self._question_group_last_extension_ts) < QUESTION_EXTENSION_GUARD_SECONDS:
                return

        grouped = self._reconstruct_grouped_question()
        if not grouped:
            self._clear_question_group_buffer()
            return
        words = len(grouped.split())
        score = self._question_intent_score(grouped)
        min_score = QUESTION_GROUP_ANCHORED_MIN_SCORE if self._has_question_anchor(grouped) else QUESTION_GROUP_MIN_SCORE
        if words < QUESTION_GROUP_MIN_WORDS or score < min_score:
            self._clear_question_group_buffer()
            return
        normalized = self._normalize_sentence(grouped)
        if not normalized or self._is_duplicate_grouped_question(grouped, normalized, now):
            self._clear_question_group_buffer()
            return

        self._recent_grouped_questions.append(normalized)
        self._remember_grouped_question(grouped, now)
        await self._submit_detected_question(self._question_group_last_sentence_id, grouped, force=False)
        self._clear_question_group_buffer()

    def _clear_question_group_buffer(self) -> None:
        self._question_group_parts = []
        self._question_group_first_sentence_id = -1
        self._question_group_last_sentence_id = -1
        self._question_group_last_update_ts = 0.0
        self._question_group_last_extension_ts = 0.0

    def _is_extension_question(self, text: str) -> bool:
        value = text.strip().lower()
        if not value:
            return False
        if value.startswith(("and ", "also ", "what about ", "can you elaborate", "could you elaborate", "then ")):
            return True
        return value.endswith((" and", " also", ",", ";"))

    def _is_question_candidate_sentence(self, text: str, score: float) -> bool:
        lower = text.strip().lower()
        if not lower:
            return False
        if score >= 0.54 and len(lower.split()) >= 5:
            return True
        lead_patterns = (
            "tell me ",
            "tell me about",
            "describe a time",
            "now tell me",
            "can you walk me through",
            "walk me through",
            "what did you do",
            "when you were",
            "in charge of a project",
            "with a deadline",
            "when was it",
            "how did you",
            "why did you",
            "what about your",
            "what made you apply",
            "development areas",
            "biggest improvement",
            "which was the outcome",
            "helped you at your job",
        )
        return any(p in lower for p in lead_patterns)

    def _is_question_continuation_sentence(self, text: str) -> bool:
        lower = text.strip().lower()
        if not lower:
            return False
        if self._is_turn_boundary_sentence(text):
            return False
        starters = (
            "and ",
            "as ",
            "for ",
            "them ",
            "it ",
            "what ",
            "why ",
            "how ",
            "when ",
            "where ",
            "which ",
        )
        if lower.startswith(starters):
            return True
        continuation_phrases = (
            "at your job",
            "for this job",
            "what have you done",
            "improvement",
            "areas",
            "apply",
            "job and why",
            "in charge of a project",
            "project with a deadline",
            "with a deadline",
            "when you were",
        )
        if any(p in lower for p in continuation_phrases):
            return True
        return len(lower.split()) <= 8

    def _is_turn_boundary_sentence(self, text: str) -> bool:
        lower = text.strip().lower().strip(".!?")
        if not lower:
            return False
        if lower in {"yes", "thanks", "thank you", "okay", "ok", "interesting", "right"}:
            return True
        return False

    def _reconstruct_grouped_question(self) -> str:
        parts: list[str] = []
        if self._question_group_first_sentence_id >= 0:
            parts.extend(self._collect_preceding_leadins(self._question_group_first_sentence_id))
        parts.extend(self._question_group_parts)
        cleaned_parts = [self._clean_fragment(x) for x in parts]
        cleaned_parts = [x for x in cleaned_parts if x]
        if not cleaned_parts:
            return ""

        merged = self._dedupe_and_merge_fragments(cleaned_parts)
        if not merged:
            return ""
        # Ensure interviewer question form for the LLM.
        if not merged.endswith("?"):
            merged = f"{merged}?"
        return merged

    def _collect_preceding_leadins(self, first_sentence_id: int) -> list[str]:
        out: list[str] = []
        grouped_norm_tokens = set(self._normalize_sentence(" ".join(self._question_group_parts)).split())
        for sentence_id, text, _is_q, _score in list(self._recent_finalized_context)[-QUESTION_CONTEXT_LOOKBACK_LINES:]:
            if sentence_id >= first_sentence_id:
                continue
            candidate = self._clean_fragment(text)
            if not candidate:
                continue
            lower = candidate.lower()
            if lower in {"yes", "thanks", "thank you", "okay", "ok", "right"}:
                continue
            leadin_patterns = (
                "tell me about",
                "describe a time",
                "when your",
                "at your job",
                "what happened",
                "what was the outcome",
            )
            token_overlap = len(set(self._normalize_sentence(candidate).split()) & grouped_norm_tokens)
            if any(p in lower for p in leadin_patterns) or token_overlap >= 2:
                out.append(candidate)
        return out[-2:]

    def _clean_fragment(self, value: str) -> str:
        compact = " ".join(value.strip().split())
        if not compact:
            return ""
        lower = compact.lower()
        if lower in {"yes", "no", "thanks", "thank you", "okay", "ok"}:
            return ""
        # Drop repeated leading filler words commonly produced by streaming stutter.
        compact = re.sub(r"^(and\s+)+", "", compact, flags=re.IGNORECASE)
        compact = re.sub(r"^(it\s+and\s+)", "", compact, flags=re.IGNORECASE)
        return compact.strip(" .")

    def _dedupe_and_merge_fragments(self, fragments: list[str]) -> str:
        picked: list[str] = []
        for frag in fragments:
            norm = self._normalize_sentence(frag)
            if not norm:
                continue
            duplicate = False
            for prev in picked:
                prev_norm = self._normalize_sentence(prev)
                if not prev_norm:
                    continue
                ratio = SequenceMatcher(None, norm, prev_norm).ratio()
                if ratio >= 0.9 or norm in prev_norm or prev_norm in norm:
                    duplicate = True
                    break
            if not duplicate:
                picked.append(frag)
        if not picked:
            return ""
        return " ".join(picked)

    def _question_intent_score(self, text: str) -> float:
        base = self._question_detector.detect(text, is_final=True).score
        lower = text.lower()
        bonus = 0.0
        if " you " in f" {lower} " or " your " in f" {lower} ":
            bonus += 0.08
        if lower.startswith(("who ", "what ", "when ", "where ", "why ", "how ", "tell me ", "walk me ")):
            bonus += 0.12
        if "what about" in lower or "what made you apply" in lower:
            bonus += 0.12
        if "improvement" in lower or "development areas" in lower:
            bonus += 0.09
        if "tell me" in lower or "when you were" in lower or "with a deadline" in lower:
            bonus += 0.1
        if lower.endswith("?"):
            bonus += 0.08
        return max(0.0, min(1.0, base + bonus))

    def _has_question_anchor(self, text: str) -> bool:
        lower = text.lower()
        anchors = (
            "tell me",
            "tell me about",
            "what about",
            "what made you apply",
            "what did you do",
            "when you were",
            "in charge of a project",
            "with a deadline",
            "development areas",
            "improvement",
            "why",
            "how",
            "when",
            "where",
            "who",
            "what",
        )
        return any(a in lower for a in anchors)

    async def _maybe_submit_question_on_silence(self) -> None:
        if self._question_group_parts:
            return
        if not self._recent_finalized_context:
            return

        tail = [x for x in self._recent_finalized_context if x[0] > self._last_silence_scan_sentence_id]
        if not tail:
            return

        window = tail[-SILENCE_QUESTION_LOOKBACK_LINES:]
        candidates: list[tuple[int, str]] = []
        for sentence_id, text, is_question, score in window:
            cleaned = self._clean_fragment(text)
            if not cleaned:
                continue
            if self._is_turn_boundary_sentence(cleaned):
                continue
            if (
                is_question
                or score >= SILENCE_QUESTION_MIN_SCORE
                or self._is_question_candidate_sentence(cleaned, score)
                or self._is_question_continuation_sentence(cleaned)
            ):
                candidates.append((sentence_id, cleaned))

        self._last_silence_scan_sentence_id = window[-1][0]
        if not candidates:
            return

        merged = self._dedupe_and_merge_fragments([text for _, text in candidates]).strip()
        if not merged:
            return
        if not merged.endswith("?"):
            merged = f"{merged}?"

        score = self._question_intent_score(merged)
        if len(merged.split()) < QUESTION_GROUP_MIN_WORDS:
            return
        if score < QUESTION_GROUP_ANCHORED_MIN_SCORE and not self._has_question_anchor(merged):
            return

        normalized = self._normalize_sentence(merged)
        now = time.perf_counter()
        if not normalized or self._is_duplicate_grouped_question(merged, normalized, now):
            return

        self._recent_grouped_questions.append(normalized)
        self._remember_grouped_question(merged, now)
        await self._submit_detected_question(candidates[-1][0], merged, force=False)

    def _remember_grouped_question(self, text: str, now: float) -> None:
        tokens = self._question_fingerprint_tokens(text)
        normalized = self._normalize_sentence(text)
        if not normalized:
            return
        self._recent_grouped_tokens.append((now, tokens, normalized))

    def _is_duplicate_grouped_question(self, text: str, normalized: str, now: float) -> bool:
        if not normalized:
            return True
        tokens = self._question_fingerprint_tokens(text)
        for previous in self._recent_grouped_questions:
            if normalized == previous:
                return True
            ratio = SequenceMatcher(None, normalized, previous).ratio()
            if ratio >= 0.9:
                return True
            if len(normalized) >= 28 and (normalized in previous or previous in normalized):
                return True

        while self._recent_grouped_tokens and (now - self._recent_grouped_tokens[0][0]) > QUESTION_DUPLICATE_WINDOW_SECONDS:
            self._recent_grouped_tokens.popleft()
        for _, prev_tokens, prev_norm in self._recent_grouped_tokens:
            if not tokens or not prev_tokens:
                continue
            overlap = len(tokens & prev_tokens)
            union = max(1, len(tokens | prev_tokens))
            jaccard = overlap / union
            if jaccard >= 0.56:
                return True
            if overlap >= 5 and (normalized.startswith(prev_norm[:24]) or prev_norm.startswith(normalized[:24])):
                return True
        return False

    def _question_fingerprint_tokens(self, text: str) -> set[str]:
        raw = re.findall(r"[a-z0-9]{3,}", text.lower())
        stop = {
            "the",
            "and",
            "you",
            "your",
            "with",
            "this",
            "that",
            "for",
            "are",
            "was",
            "what",
            "when",
            "where",
            "why",
            "how",
            "have",
            "has",
            "did",
            "from",
            "job",
            "today",
        }
        return {token for token in raw if token not in stop}

    async def _broadcast(self, data: dict[str, Any]) -> None:
        if not self._ui_clients:
            return
        await asyncio.gather(
            *[self._send_json(ws, data) for ws in list(self._ui_clients)],
            return_exceptions=True,
        )

    async def _send_json(self, ws: WebSocketServerProtocol, data: dict[str, Any]) -> None:
        try:
            await ws.send(json.dumps(data))
        except Exception:
            self._ui_clients.discard(ws)
