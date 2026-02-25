from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import deque
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Awaitable, Callable

logger = logging.getLogger(__name__)

QUESTION_START_WORDS = {
    "who",
    "what",
    "when",
    "where",
    "why",
    "how",
    "is",
    "are",
    "am",
    "was",
    "were",
    "do",
    "does",
    "did",
    "can",
    "could",
    "would",
    "should",
    "will",
    "have",
    "has",
    "had",
    "may",
    "might",
}

START_WORD_RE = re.compile(r"^\s*([a-z']+)", flags=re.IGNORECASE)
POLITE_QUESTION_RE = re.compile(
    r"\b(can|could|would|will)\s+you\b|\bdo\s+you\b|\bis\s+there\b|\bare\s+there\b",
    flags=re.IGNORECASE,
)


@dataclass(slots=True)
class QuestionDetection:
    text: str
    is_question: bool
    score: float
    reason: str


class RealtimeQuestionDetector:
    """Low-latency detector with optional sklearn classifier fallback."""

    def __init__(self, model_path: str | None = None) -> None:
        self._model = None
        if not model_path:
            return
        candidate = Path(model_path)
        if not candidate.exists():
            return
        try:
            import joblib  # type: ignore

            self._model = joblib.load(candidate)
            logger.info("Question classifier loaded from %s", candidate)
        except Exception:
            logger.exception("Failed to load question classifier from %s", candidate)

    def detect(self, text: str, *, is_final: bool) -> QuestionDetection:
        normalized = " ".join(text.split()).strip()
        if not normalized:
            return QuestionDetection(text="", is_question=False, score=0.0, reason="empty")

        heuristic_score = self._heuristic_score(normalized, is_final=is_final)
        score = heuristic_score
        reason = "heuristic"

        if self._model is not None:
            try:
                model_score = float(self._model.predict_proba([normalized])[0][1])
                score = (0.7 * heuristic_score) + (0.3 * model_score)
                reason = f"hybrid(h={heuristic_score:.2f},ml={model_score:.2f})"
            except Exception:
                logger.exception("Question classifier inference failed")

        threshold = 0.62 if is_final else 0.72
        return QuestionDetection(
            text=normalized,
            is_question=score >= threshold,
            score=max(0.0, min(1.0, score)),
            reason=reason,
        )

    def _heuristic_score(self, text: str, *, is_final: bool) -> float:
        score = 0.0
        lower = text.lower()

        if lower.endswith("?"):
            score += 0.65

        start_match = START_WORD_RE.match(lower)
        if start_match and start_match.group(1) in QUESTION_START_WORDS:
            score += 0.35

        if POLITE_QUESTION_RE.search(lower):
            score += 0.22

        if is_final and lower.endswith("."):
            score -= 0.12

        return max(0.0, min(1.0, score))


class QuestionSuggestionWorker:
    """Async worker that decouples AI calls from the transcription loop."""

    def __init__(
        self,
        ai_func: Callable[[str], Awaitable[str]],
        emit_func: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        cooldown_seconds: float = 1.2,
    ) -> None:
        self._ai_func = ai_func
        self._emit_func = emit_func
        self._cooldown_seconds = cooldown_seconds
        self._queue: asyncio.Queue[tuple[int, str]] = asyncio.Queue(maxsize=1)
        self._task: asyncio.Task[None] | None = None
        self._last_question = ""
        self._last_emit_ts = 0.0
        self._recent_questions: deque[tuple[float, str]] = deque(maxlen=48)
        self._recent_raw_questions: deque[tuple[float, str]] = deque(maxlen=48)

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="question-suggestion-worker")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None

    async def submit(self, sentence_id: int, question: str) -> None:
        value = question.strip()
        if not value:
            return

        normalized = self._normalize_question(value)
        now = time.perf_counter()
        if normalized == self._last_question.lower():
            return
        if (now - self._last_emit_ts) < self._cooldown_seconds:
            return
        if self._seen_recently(normalized, now):
            return
        if self._is_fuzzy_duplicate(normalized, value, now):
            return

        self._last_question = normalized
        self._last_emit_ts = now
        self._recent_questions.append((now, normalized))
        self._recent_raw_questions.append((now, value))

        await self._emit_status(sentence_id, value, status="queued")
        while not self._queue.empty():
            _ = self._queue.get_nowait()
        await self._queue.put((sentence_id, value))

    async def _run(self) -> None:
        while True:
            sentence_id, question = await self._queue.get()
            try:
                await self._emit_status(sentence_id, question, status="processing")
                suggestion = await self._ai_func(question)
                await self._emit_func(
                    {
                        "type": "question_suggestion",
                        "payload": {
                            "sentenceId": sentence_id,
                            "question": question,
                            "suggestion": suggestion,
                        },
                    }
                )
                await self._emit_status(sentence_id, question, status="answered")
                logger.info("Question suggestion generated for sentenceId=%s", sentence_id)
            except Exception as exc:
                await self._emit_status(sentence_id, question, status="error", message=str(exc))
                logger.exception("Question suggestion generation failed")

    def _seen_recently(self, normalized: str, now: float) -> bool:
        keep_seconds = 45.0
        while self._recent_questions and (now - self._recent_questions[0][0]) > keep_seconds:
            self._recent_questions.popleft()
        while self._recent_raw_questions and (now - self._recent_raw_questions[0][0]) > keep_seconds:
            self._recent_raw_questions.popleft()
        for _, previous in self._recent_questions:
            if previous == normalized:
                return True
        return False

    def _normalize_question(self, value: str) -> str:
        lowered = value.strip().lower()
        compact = " ".join(lowered.split())
        return "".join(ch for ch in compact if ch.isalnum() or ch.isspace())

    def _is_fuzzy_duplicate(self, normalized: str, raw_question: str, now: float) -> bool:
        if not normalized:
            return True

        tokens = self._fingerprint_tokens(normalized)
        # Compare against only recent items so we don't block legitimate future repeats.
        for ts, prev_norm in reversed(self._recent_questions):
            if (now - ts) > 45.0:
                break
            ratio = SequenceMatcher(None, normalized, prev_norm).ratio()
            if ratio >= 0.82:
                return True
            prev_tokens = self._fingerprint_tokens(prev_norm)
            if not tokens or not prev_tokens:
                continue
            overlap = len(tokens & prev_tokens)
            union = max(1, len(tokens | prev_tokens))
            jaccard = overlap / union
            if jaccard >= 0.55:
                return True
            if overlap >= 5:
                return True

        # Guard against repeated stuttered fragments in raw ASR text.
        raw_norm = self._normalize_question(raw_question)
        for ts, prev_raw in reversed(self._recent_raw_questions):
            if (now - ts) > 45.0:
                break
            prev_raw_norm = self._normalize_question(prev_raw)
            if SequenceMatcher(None, raw_norm, prev_raw_norm).ratio() >= 0.78:
                return True
        return False

    def _fingerprint_tokens(self, normalized: str) -> set[str]:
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
            "about",
            "time",
        }
        raw = re.findall(r"[a-z0-9]{3,}", normalized)
        return {token for token in raw if token not in stop}

    async def _emit_status(self, sentence_id: int, question: str, *, status: str, message: str | None = None) -> None:
        payload: dict[str, Any] = {
            "sentenceId": sentence_id,
            "question": question,
            "status": status,
        }
        if message:
            payload["message"] = message
        try:
            await self._emit_func({"type": "question_status", "payload": payload})
        except Exception:
            logger.exception("Failed to emit question_status event")
