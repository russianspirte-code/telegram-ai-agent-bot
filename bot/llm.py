"""Асинхронный клиент к любому OpenAI-совместимому API (/chat/completions)."""

from __future__ import annotations

import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)


class LLMError(Exception):
    """Ошибка обращения к LLM: таймаут, сетевой сбой, HTTP-ошибка или некорректный ответ."""


class LLMClient:
    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        *,
        timeout: float = 30.0,
        temperature: float = 0.7,
        max_tokens: int = 800,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(timeout))

    @property
    def endpoint(self) -> str:
        return f"{self.base_url}/chat/completions"

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def build_messages(
        self,
        history: list[dict[str, str]],
        system_prompt: str,
    ) -> list[dict[str, str]]:
        messages = [{"role": "system", "content": system_prompt}]
        for item in history:
            role = item.get("role")
            content = item.get("content")
            if role in ("user", "assistant") and content:
                messages.append({"role": role, "content": content})
        return messages

    async def complete(self, history: list[dict[str, str]], system_prompt: str) -> str:
        """Возвращает ответ модели на диалог history с системным промптом."""
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": self.build_messages(history, system_prompt),
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        try:
            response = await self._client.post(self.endpoint, json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            logger.warning("LLM timeout: %s", exc)
            raise LLMError("Превышено время ожидания ответа LLM") from exc
        except httpx.HTTPError as exc:
            logger.warning("LLM network error: %s", exc)
            raise LLMError("Сетевая ошибка при обращении к LLM") from exc

        if response.status_code >= 400:
            logger.warning("LLM HTTP %s: %s", response.status_code, response.text[:300])
            raise LLMError(f"LLM вернул ошибку HTTP {response.status_code}")

        try:
            data = response.json()
            content = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            logger.warning("Unexpected LLM response: %s", response.text[:300])
            raise LLMError("Некорректный ответ LLM") from exc

        if isinstance(content, list):  # некоторые провайдеры возвращают content частями
            content = "".join(
                part.get("text", "") for part in content if isinstance(part, dict)
            )
        if not isinstance(content, str) or not content.strip():
            raise LLMError("LLM вернул пустой ответ")
        return content.strip()

    async def ask(self, question: str, system_prompt: str) -> str:
        """Одиночный вопрос без истории (для админ-команды /ask)."""
        return await self.complete([{"role": "user", "content": question}], system_prompt)
