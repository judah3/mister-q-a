from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence
from urllib import error as urlerror
from urllib import request as urlrequest

logger = logging.getLogger(__name__)

TOKEN_RE = re.compile(r"[a-z0-9]{2,}", flags=re.IGNORECASE)
STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "been",
    "for",
    "from",
    "has",
    "have",
    "how",
    "i",
    "in",
    "is",
    "it",
    "me",
    "my",
    "of",
    "on",
    "or",
    "the",
    "to",
    "was",
    "what",
    "when",
    "where",
    "who",
    "why",
    "with",
    "you",
    "your",
}


@dataclass(slots=True)
class ContextChunk:
    source: str
    ordinal: int
    text: str
    tokens: set[str]


class ContextSnippetStore:
    """Preload context files and return top small chunks by token overlap."""

    def __init__(self, context_dir: Path, *, chunk_chars: int = 520) -> None:
        self._context_dir = context_dir
        self._chunk_chars = chunk_chars
        self._chunks: list[ContextChunk] = []
        self._token_df: dict[str, int] = {}
        self._load()

    def lookup(self, query: str, *, top_k: int = 2) -> list[ContextChunk]:
        if not query.strip() or not self._chunks:
            return []
        q_tokens = self._tokens(query) - STOPWORDS
        if not q_tokens:
            return self._default_chunks(top_k)

        scored: list[tuple[float, ContextChunk]] = []
        lower_query = query.lower()
        for chunk in self._chunks:
            overlap_tokens = q_tokens & chunk.tokens
            overlap = len(overlap_tokens)
            if overlap == 0:
                continue

            idf_overlap = sum(1.0 / max(1, self._token_df.get(token, 1)) for token in overlap_tokens)
            score = (overlap / max(1, len(q_tokens))) + (1.8 * idf_overlap)
            score += (0.25 / max(1, len(chunk.tokens)))
            score += max(0.0, 0.2 - (0.01 * chunk.ordinal))

            lower_chunk = chunk.text.lower()
            if self._is_self_intro_query(lower_query) and (
                "professional summary" in lower_chunk or "full stack developer" in lower_chunk
            ):
                score += 2.2
            if "experience" in lower_query and (
                "work experience" in lower_chunk
                or "software engineer" in lower_chunk
                or "full stack developer" in lower_chunk
                or "professional summary" in lower_chunk
            ):
                score += 1.7
            if "skills" in lower_query and "skills" in lower_chunk:
                score += 1.2
            scored.append((score, chunk))

        if not scored:
            return self._default_chunks(top_k)
        scored.sort(key=lambda item: item[0], reverse=True)
        return [chunk for _, chunk in scored[:top_k]]

    def _load(self) -> None:
        if not self._context_dir.exists():
            logger.info("Context directory not found: %s", self._context_dir)
            return
        files = sorted(p for p in self._context_dir.glob("*.txt") if p.is_file())
        ordinal = 0
        for file_path in files:
            try:
                content = file_path.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                logger.exception("Unable to load context file: %s", file_path)
                continue

            for piece in self._split_content(content):
                tokens = self._tokens(piece)
                if not tokens:
                    continue
                self._chunks.append(ContextChunk(source=file_path.name, ordinal=ordinal, text=piece, tokens=tokens))
                ordinal += 1
                for token in tokens:
                    self._token_df[token] = self._token_df.get(token, 0) + 1

        logger.info("Loaded %s context chunks from %s", len(self._chunks), self._context_dir)

    def _split_content(self, text: str) -> list[str]:
        compact = re.sub(r"\r\n?", "\n", text)
        blocks = [b.strip() for b in re.split(r"\n\s*\n", compact) if b.strip()]
        chunks: list[str] = []
        for block in blocks:
            if len(block) <= self._chunk_chars:
                chunks.append(block)
                continue
            cursor = 0
            while cursor < len(block):
                next_cursor = min(len(block), cursor + self._chunk_chars)
                chunks.append(block[cursor:next_cursor].strip())
                cursor = next_cursor
        return chunks

    def _tokens(self, value: str) -> set[str]:
        return {token.lower() for token in TOKEN_RE.findall(value)}

    def _is_self_intro_query(self, query: str) -> bool:
        return (
            "who are you" in query
            or "tell me about yourself" in query
            or "introduce yourself" in query
            or "about yourself" in query
        )

    def _default_chunks(self, top_k: int) -> list[ContextChunk]:
        prioritized: list[ContextChunk] = []
        for chunk in self._chunks:
            lower = chunk.text.lower()
            if "professional summary" in lower or "work experience" in lower or "skills" in lower:
                prioritized.append(chunk)
        if len(prioritized) >= top_k:
            return prioritized[:top_k]
        merged = prioritized + [c for c in self._chunks if c not in prioritized]
        return merged[:top_k]


class OpenAIQuestionAnswerer:
    """Provider switcher with shared context retrieval for OpenAI or Ollama."""

    def __init__(self) -> None:
        self._api_key = os.getenv("OPENAI_API_KEY", "").strip()
        self._openai_default_model = os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini"
        self._ollama_base_url = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").strip() or "http://127.0.0.1:11434"
        openai_timeout = float(os.getenv("OPENAI_TIMEOUT_SECONDS", os.getenv("AI_TIMEOUT_SECONDS", "3.5")))
        ollama_timeout = float(os.getenv("OLLAMA_TIMEOUT_SECONDS", os.getenv("AI_TIMEOUT_SECONDS", "20.0")))
        ollama_retry_timeout = float(os.getenv("OLLAMA_RETRY_TIMEOUT_SECONDS", "35.0"))
        ollama_warmup_timeout = float(os.getenv("OLLAMA_WARMUP_TIMEOUT_SECONDS", "45.0"))
        self._openai_timeout_seconds = max(1.0, min(20.0, openai_timeout))
        self._ollama_timeout_seconds = max(3.0, min(45.0, ollama_timeout))
        self._ollama_retry_timeout_seconds = max(self._ollama_timeout_seconds, min(90.0, ollama_retry_timeout))
        self._ollama_warmup_timeout_seconds = max(self._ollama_timeout_seconds, min(120.0, ollama_warmup_timeout))
        self._use_context = False
        self._system_prompt = self._load_system_prompt()
        self._session_lock = asyncio.Lock()
        self._ollama_bootstrapped = False
        self._ollama_active_model = ""
        self._ollama_warmed_model = ""
        self._ollama_messages: list[dict[str, str]] = []
        self._ollama_answer_count = 0
        self._ollama_refresh_every = 6

        self._openai_client = None
        if self._api_key:
            try:
                from openai import AsyncOpenAI  # type: ignore

                self._openai_client = AsyncOpenAI(api_key=self._api_key)
            except Exception:
                logger.exception("OpenAI SDK unavailable. Install dependency and verify environment.")

    async def reset_session(self) -> None:
        async with self._session_lock:
            self._ollama_bootstrapped = False
            self._ollama_active_model = ""
            self._ollama_warmed_model = ""
            self._ollama_messages = []
            self._ollama_answer_count = 0

    async def warmup_provider(self, *, provider: str, model: str) -> None:
        chosen_provider = (provider or "ollama").strip().lower()
        if chosen_provider != "ollama":
            return
        chosen_model = model.strip() if model else "llama3.1:8b"
        async with self._session_lock:
            await self._warmup_ollama_model(chosen_model)

    async def answer(self, question: str, *, provider: str, model: str, recent_context: str = "") -> str:
        normalized = " ".join(question.split()).strip()
        if not normalized:
            return ""

        chosen_provider = (provider or "ollama").strip().lower()
        chosen_model = model.strip() if model else ""
        context: list[ContextChunk] = []

        if chosen_provider == "openai":
            return await self._answer_openai(
                normalized,
                model=chosen_model or self._openai_default_model,
                context=context,
                recent_context=recent_context,
            )
        return await self._answer_ollama(
            normalized,
            model=chosen_model or "llama3.1:8b",
            context=context,
            recent_context=recent_context,
        )

    async def _answer_openai(self, question: str, *, model: str, context: Sequence[ContextChunk], recent_context: str) -> str:
        if self._openai_client is None:
            return "OpenAI is not configured. Set OPENAI_API_KEY or switch provider to Ollama."

        system_message = self._system_prompt
        user_prompt = self._build_prompt(question, context, recent_context=recent_context)

        try:
            response = await asyncio.wait_for(
                self._openai_client.responses.create(
                    model=model,
                    input=[
                        {"role": "system", "content": system_message},
                        {"role": "user", "content": user_prompt},
                    ],
                    max_output_tokens=160,
                    temperature=0.2,
                ),
                timeout=self._openai_timeout_seconds,
            )
            answer = self._extract_openai_response_text(response).strip()
            return answer or self._fallback_answer(question, context)
        except Exception as exc:
            logger.exception("OpenAI answer request failed")
            friendly = self._friendly_openai_failure_answer(exc)
            return friendly or self._fallback_answer(question, context)

    async def _answer_ollama(self, question: str, *, model: str, context: Sequence[ContextChunk], recent_context: str) -> str:
        async with self._session_lock:
            if self._ollama_active_model != model:
                self._ollama_bootstrapped = False
                self._ollama_messages = []
                self._ollama_answer_count = 0
                self._ollama_active_model = model
                self._ollama_warmed_model = ""

            if not self._ollama_bootstrapped:
                self._bootstrap_ollama_session(model)
            if self._ollama_warmed_model != model:
                await self._warmup_ollama_model(model)

            if self._ollama_answer_count > 0 and (self._ollama_answer_count % self._ollama_refresh_every) == 0:
                self._append_context_refresh_message()

            prompt = self._build_prompt(question, context, recent_context=recent_context)
            self._ollama_messages.append(
                {
                    "role": "user",
                    "content": (
                        "Use the session context and the relevant snippets below. "
                        "Provide a concise, first-person answer.\n\n"
                        f"{prompt}"
                    ),
                }
            )
            self._trim_ollama_messages()

            payload = {
                "model": model,
                "messages": self._ollama_messages,
                "stream": False,
                "options": {
                    "temperature": 0.0,
                    "top_p": 0.4,
                    "repeat_penalty": 1.08,
                    "num_predict": 180,
                },
            }
            try:
                answer = await self._call_ollama_chat(payload, timeout_seconds=self._ollama_timeout_seconds)
                if context and answer and not self._is_answer_grounded(answer, context):
                    answer = self._fallback_answer(question, context)
                if not answer:
                    answer = self._fallback_answer(question, context)

                self._ollama_messages.append({"role": "assistant", "content": answer})
                self._ollama_answer_count += 1
                self._trim_ollama_messages()
                return answer
            except urlerror.URLError:
                return "Ollama is unreachable. Start Ollama and make sure it is listening on 127.0.0.1:11434."
            except TimeoutError:
                logger.warning(
                    "Ollama answer timed out after %.1fs for model '%s'; retrying once with %.1fs timeout.",
                    self._ollama_timeout_seconds,
                    model,
                    self._ollama_retry_timeout_seconds,
                )
                try:
                    answer = await self._call_ollama_chat(payload, timeout_seconds=self._ollama_retry_timeout_seconds)
                    if context and answer and not self._is_answer_grounded(answer, context):
                        answer = self._fallback_answer(question, context)
                    if not answer:
                        answer = self._fallback_answer(question, context)
                    self._ollama_messages.append({"role": "assistant", "content": answer})
                    self._ollama_answer_count += 1
                    self._trim_ollama_messages()
                    return answer
                except TimeoutError:
                    return (
                        "Ollama request timed out. The local model may still be loading; try again or increase "
                        "OLLAMA_TIMEOUT_SECONDS/OLLAMA_RETRY_TIMEOUT_SECONDS."
                    )
            except Exception:
                logger.exception("Ollama answer request failed")
                return self._fallback_answer(question, context)

    async def _warmup_ollama_model(self, model: str) -> None:
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": "Warmup call. Reply with 'ok' only."},
                {"role": "user", "content": "ok"},
            ],
            "stream": False,
            "options": {
                "temperature": 0.0,
                "num_predict": 4,
            },
        }
        try:
            _ = await self._call_ollama_chat(payload, timeout_seconds=self._ollama_warmup_timeout_seconds)
            self._ollama_warmed_model = model
            logger.info("Ollama model warmed: %s", model)
        except Exception as exc:
            logger.warning("Ollama warmup skipped for model '%s': %s", model, exc)

    async def _call_ollama_chat(self, payload: dict[str, Any], *, timeout_seconds: float) -> str:
        data = json.dumps(payload).encode("utf-8")
        url = f"{self._ollama_base_url.rstrip('/')}/api/chat"
        req = urlrequest.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
        raw = await asyncio.wait_for(
            asyncio.to_thread(urlrequest.urlopen, req, timeout=timeout_seconds),  # noqa: S310
            timeout=timeout_seconds + 0.8,
        )
        body = raw.read().decode("utf-8", errors="ignore")
        parsed = json.loads(body)
        message = parsed.get("message", {}) if isinstance(parsed, dict) else {}
        return str(message.get("content", "")).strip()

    def _build_prompt(self, question: str, context: Sequence[ContextChunk], *, recent_context: str = "") -> str:
        if not context:
            return (
                f"Question: {question}\n\n"
                f"Recent transcript context (optional):\n{recent_context or '(none)'}\n\n"
                "Answer in first person and keep it concise."
            )
        context_text = "\n\n".join(f"[{chunk.source}]\n{chunk.text[:460]}" for chunk in context)
        return (
            f"Question: {question}\n\n"
            f"Recent transcript context (optional):\n{recent_context or '(none)'}\n\n"
            f"Context (may be partial):\n{context_text}\n\n"
            "Answer in first person."
        )

    def _extract_openai_response_text(self, response: object) -> str:
        output_text = getattr(response, "output_text", None)
        if isinstance(output_text, str) and output_text.strip():
            return output_text
        output = getattr(response, "output", None)
        if not isinstance(output, list):
            return ""
        collected: list[str] = []
        for item in output:
            content = getattr(item, "content", None)
            if not isinstance(content, list):
                continue
            for part in content:
                text = getattr(part, "text", None)
                if isinstance(text, str):
                    collected.append(text)
        return " ".join(collected).strip()

    def _fallback_answer(self, question: str, context: Sequence[ContextChunk]) -> str:
        _ = context
        return "AI answer is unavailable right now. Check provider/model availability and retry."

    def _is_answer_grounded(self, answer: str, context: Sequence[ContextChunk]) -> bool:
        if not answer.strip() or not context:
            return False
        answer_tokens = self._tokens(answer) - STOPWORDS
        if len(answer_tokens) < 4:
            return False
        context_tokens: set[str] = set()
        for chunk in context:
            context_tokens |= chunk.tokens
        overlap = len(answer_tokens & context_tokens)
        ratio = overlap / max(1, len(answer_tokens))
        # Require enough lexical grounding in provided context.
        return overlap >= 4 and ratio >= 0.22

    def _tokens(self, value: str) -> set[str]:
        return {token.lower() for token in TOKEN_RE.findall(value)}

    def _dynamic_context_answer(self, question: str, context: Sequence[ContextChunk]) -> str:
        q_tokens = self._tokens(question) - STOPWORDS
        candidates: list[tuple[float, str]] = []
        for chunk in context:
            parts = re.split(r"(?<=[.!?])\s+|\n+", chunk.text)
            for part in parts:
                sentence = " ".join(part.split()).strip()
                if len(sentence) < 24:
                    continue
                s_tokens = self._tokens(sentence) - STOPWORDS
                if not s_tokens:
                    continue
                overlap = len(q_tokens & s_tokens) if q_tokens else 0
                base = overlap / max(1, len(q_tokens)) if q_tokens else 0.0
                # Slightly prefer denser sentences and stable profile cues.
                density = min(0.25, len(s_tokens) / 120.0)
                cue = 0.0
                lower = sentence.lower()
                if any(k in lower for k in ("experience", "skills", "developer", "software engineer", "education")):
                    cue += 0.12
                score = base + density + cue
                candidates.append((score, sentence))

        if not candidates:
            compact = " ".join(context[0].text.split())
            return f"Based on my context, {compact[:220]}..."

        candidates.sort(key=lambda item: item[0], reverse=True)
        picked: list[str] = []
        seen_norm: set[str] = set()
        for _, sentence in candidates:
            norm = self._normalize_text(sentence)
            if not norm or norm in seen_norm:
                continue
            seen_norm.add(norm)
            picked.append(sentence)
            if len(picked) >= 2:
                break

        if not picked:
            compact = " ".join(context[0].text.split())
            return f"Based on my context, {compact[:220]}..."

        merged = " ".join(picked)
        return f"Based on my background, {merged}"

    def _normalize_text(self, value: str) -> str:
        lowered = value.strip().lower()
        compact = " ".join(lowered.split())
        return "".join(ch for ch in compact if ch.isalnum() or ch.isspace())

    def _friendly_openai_failure_answer(self, exc: Exception) -> str:
        name = type(exc).__name__
        message = str(exc).lower()
        if name == "RateLimitError" or "insufficient_quota" in message or "exceeded your current quota" in message:
            return "OpenAI quota limit reached (429). Switch to Ollama or add OpenAI billing credits."
        if name == "AuthenticationError" or "invalid_api_key" in message:
            return "OpenAI authentication failed. Check OPENAI_API_KEY in .env and restart the app."
        if name == "APIConnectionError" or "timed out" in message:
            return "OpenAI connection timeout. Check internet/network and try again."
        return ""

    def _bootstrap_ollama_session(self, model: str) -> None:
        system_message = self._system_prompt
        primer_message = (
            "Session bootstrap instruction. Keep response style consistent in this interview session."
        )
        self._ollama_messages = [
            {"role": "system", "content": system_message},
            {"role": "user", "content": primer_message},
            {"role": "assistant", "content": "Understood. I will answer using this context and relevant snippets."},
        ]
        self._ollama_bootstrapped = True
        self._ollama_active_model = model

    def _append_context_refresh_message(self) -> None:
        return

    def _trim_ollama_messages(self) -> None:
        if len(self._ollama_messages) <= 18:
            return
        head = self._ollama_messages[:3]
        tail = self._ollama_messages[-15:]
        self._ollama_messages = head + tail

    def _resolve_context_dir(self) -> Path:
        explicit = os.getenv("SUGGEST_AI_CONTEXT_DIR", "").strip()
        if explicit:
            return Path(explicit)

        cwd = Path.cwd()
        candidates = [
            cwd / "model_context",
            cwd.parent / "model_context",
            Path(__file__).resolve().parents[3] / "model_context",
        ]
        for candidate in candidates:
            if candidate.exists():
                return candidate
        return candidates[0]

    def _resolve_system_prompt_dir(self) -> Path:
        explicit = os.getenv("SUGGEST_AI_SYSTEM_PROMPT_DIR", "").strip()
        if explicit:
            return Path(explicit)
        cwd = Path.cwd()
        candidates = [
            cwd / "system_prompt",
            cwd.parent / "system_prompt",
            Path(__file__).resolve().parents[3] / "system_prompt",
        ]
        for candidate in candidates:
            if candidate.exists():
                return candidate
        return candidates[0]

    def _load_system_prompt(self) -> str:
        fallback = (
            "You are an interview assistant answering as the candidate in first person. "
            "Use only provided context, do not invent facts, and keep answers concise (1-3 sentences). "
            "If uncertain, say so briefly."
        )
        prompt_dir = self._resolve_system_prompt_dir()
        candidates = [
            prompt_dir / "system_prompt.txt",
            *sorted(prompt_dir.glob("*.txt")),
        ]
        for path in candidates:
            if not path.exists() or not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="ignore").strip()
            except Exception:
                logger.exception("Unable to load system prompt file: %s", path)
                continue
            if text:
                logger.info("Loaded system prompt from %s", path)
                return text
        logger.warning("No non-empty system prompt file found in %s. Using fallback prompt.", prompt_dir)
        return fallback
