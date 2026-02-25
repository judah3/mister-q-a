from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from urllib import error as urlerror
from urllib import request as urlrequest

logger = logging.getLogger(__name__)


class QuestionRewriter:
    """Rewrite noisy ASR fragments into one clean interview question."""

    def __init__(self) -> None:
        self._api_key = os.getenv("OPENAI_API_KEY", "").strip()
        self._ollama_base_url = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").strip() or "http://127.0.0.1:11434"
        timeout = float(
            os.getenv(
                "QUESTION_REWRITE_TIMEOUT_SECONDS",
                os.getenv("OLLAMA_TIMEOUT_SECONDS", "8.0"),
            )
        )
        self._timeout_seconds = max(1.5, min(45.0, timeout))
        self._openai_client = None

        if self._api_key:
            try:
                from openai import AsyncOpenAI  # type: ignore

                self._openai_client = AsyncOpenAI(api_key=self._api_key)
            except Exception:
                logger.exception("OpenAI SDK unavailable for question rewriting")

    async def rewrite(self, text: str, *, provider: str, model: str, recent_context: str = "") -> str:
        source = " ".join(text.split()).strip()
        if not source:
            return ""

        chosen_provider = (provider or "ollama").strip().lower()
        rewrite_model = os.getenv("AI_REWRITE_MODEL", "").strip() or model

        if chosen_provider == "openai":
            rewritten = await self._rewrite_openai(source, rewrite_model, recent_context)
        else:
            rewritten = await self._rewrite_ollama(source, rewrite_model, recent_context)

        cleaned = self._clean_output(rewritten or source)
        return cleaned or source

    async def _rewrite_openai(self, text: str, model: str, recent_context: str) -> str:
        if self._openai_client is None:
            return text
        try:
            response = await asyncio.wait_for(
                self._openai_client.responses.create(
                    model=model,
                    input=[
                        {
                            "role": "system",
                            "content": (
                                "You rewrite noisy interview ASR fragments into ONE clear interviewer question. "
                                "Keep original intent. Remove duplicates and filler. Return only the question."
                            ),
                        },
                        {
                            "role": "user",
                            "content": (
                                f"ASR fragments:\n{text}\n\n"
                                f"Recent transcript context (optional):\n{recent_context or '(none)'}"
                            ),
                        },
                    ],
                    max_output_tokens=80,
                    temperature=0.0,
                ),
                timeout=self._timeout_seconds,
            )
            output_text = getattr(response, "output_text", None)
            return str(output_text or "").strip() or text
        except TimeoutError:
            logger.warning("OpenAI question rewrite timed out after %.1fs; using original question text.", self._timeout_seconds)
            return text
        except Exception:
            logger.exception("OpenAI question rewrite failed")
            return text

    async def _rewrite_ollama(self, text: str, model: str, recent_context: str) -> str:
        payload = {
            "model": model,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Rewrite noisy interview ASR fragments into ONE clear interviewer question. "
                        "Preserve intent. Remove repeated words and broken fragments. "
                        "Return only the final question sentence."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"ASR fragments:\n{text}\n\n"
                        f"Recent transcript context (optional):\n{recent_context or '(none)'}"
                    ),
                },
            ],
            "stream": False,
            "options": {
                "temperature": 0.0,
                "top_p": 0.3,
                "num_predict": 100,
            },
        }
        data = json.dumps(payload).encode("utf-8")
        url = f"{self._ollama_base_url.rstrip('/')}/api/chat"
        req = urlrequest.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
        try:
            raw = await asyncio.wait_for(
                asyncio.to_thread(urlrequest.urlopen, req, timeout=self._timeout_seconds),  # noqa: S310
                timeout=self._timeout_seconds + 0.6,
            )
            body = raw.read().decode("utf-8", errors="ignore")
            parsed = json.loads(body)
            message = parsed.get("message", {}) if isinstance(parsed, dict) else {}
            return str(message.get("content", "")).strip() or text
        except TimeoutError:
            logger.warning("Ollama question rewrite timed out after %.1fs; using original question text.", self._timeout_seconds)
            return text
        except urlerror.URLError:
            return text
        except Exception:
            logger.exception("Ollama question rewrite failed")
            return text

    def _clean_output(self, value: str) -> str:
        compact = " ".join(value.strip().split())
        if not compact:
            return ""
        compact = re.sub(r'^\s*["\']+', "", compact)
        compact = re.sub(r'["\']+\s*$', "", compact)
        compact = re.sub(r"^(question:|rewritten question:)\s*", "", compact, flags=re.IGNORECASE)
        if compact and not compact.endswith("?"):
            compact = f"{compact.rstrip('.!')}?"
        return compact
