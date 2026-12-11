from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from typing import Any, Dict, Optional

import httpx
from google import genai
from google.genai import types

from app.config import (
    GEMINI_API_KEY,
    GEMINI_MODEL,
    LLM_PROVIDER,
    LOCAL_LLM_API_KEY,
    LOCAL_LLM_BASE_URL,
    LOCAL_LLM_MODEL,
)


class LLMConfigError(RuntimeError):
    """Ошибка конфигурации ИИ-провайдера (например, не задан ключ в .env)."""


class BaseLLMProvider(ABC):
    @abstractmethod
    def generate_json(self, system_prompt: str, user_prompt: str) -> Dict[str, Any]:
        """Отправляет системный и пользовательский промпты и возвращает разобранный JSON."""

    @abstractmethod
    def info(self) -> Dict[str, str]:
        """Возвращает информацию о текущем провайдере и модели."""


def _extract_json_object(raw_text: str) -> Dict[str, Any]:
    """Надёжно извлекает JSON-объект из ответа LLM (включая ответы с <think>...</think> и ```json ... ```)."""
    text = (raw_text or "").strip()
    if not text:
        return {}
    # Убираем рассуждения reasoning-моделей (например, qwen3 <think>...</think>)
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    # Убираем markdown code fences
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    if fence_match:
        text = fence_match.group(1).strip()
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            text = text[start : end + 1]
    return json.loads(text)


class GeminiProvider(BaseLLMProvider):
    def __init__(self, api_key: str, model_name: str) -> None:
        if not api_key or api_key == "your_gemini_api_key_here":
            raise LLMConfigError(
                "Не задан GEMINI_API_KEY в файле .env. Скопируйте .env.example в .env и укажите ваш API-ключ."
            )
        self._model = model_name or "gemini-2.5-flash"
        self._client = genai.Client(api_key=api_key)

    def info(self) -> Dict[str, str]:
        return {"provider": "gemini", "model": self._model}

    def generate_json(self, system_prompt: str, user_prompt: str) -> Dict[str, Any]:
        response = self._client.models.generate_content(
            model=self._model,
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=0.1,
                response_mime_type="application/json",
            ),
        )
        return _extract_json_object(response.text or "")


class OpenAICompatibleProvider(BaseLLMProvider):
    """Провайдер для локальных моделей (Ollama, vLLM, LM Studio) по OpenAI-совместимому API."""

    def __init__(self, base_url: str, model_name: str, api_key: str = "local") -> None:
        self._base_url = base_url.rstrip("/")
        self._model = model_name
        self._api_key = api_key

    def info(self) -> Dict[str, str]:
        return {"provider": "openai_compatible", "model": self._model}

    def generate_json(self, system_prompt: str, user_prompt: str) -> Dict[str, Any]:
        url = f"{self._base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self._model,
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        with httpx.Client(timeout=120.0) as client:
            resp = client.post(url, headers=headers, json=payload)
            if resp.status_code in (400, 422):
                # Некоторые OpenAI-совместимые шлюзы не поддерживают response_format
                payload.pop("response_format", None)
                resp = client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
        content = data["choices"][0]["message"]["content"]
        return _extract_json_object(content)


class LLMClient:
    """Единая точка входа для всех вызовов ИИ. Модель и провайдер задаются через .env."""

    def __init__(self) -> None:
        self._provider: Optional[BaseLLMProvider] = None

    def _ensure_provider(self) -> BaseLLMProvider:
        if self._provider is not None:
            return self._provider
        if LLM_PROVIDER == "openai_compatible":
            self._provider = OpenAICompatibleProvider(
                base_url=LOCAL_LLM_BASE_URL,
                model_name=LOCAL_LLM_MODEL,
                api_key=LOCAL_LLM_API_KEY,
            )
        else:
            self._provider = GeminiProvider(
                api_key=GEMINI_API_KEY,
                model_name=GEMINI_MODEL,
            )
        return self._provider

    def is_configured(self) -> bool:
        if LLM_PROVIDER == "openai_compatible":
            return bool(LOCAL_LLM_BASE_URL and LOCAL_LLM_MODEL)
        return bool(GEMINI_API_KEY and GEMINI_API_KEY != "your_gemini_api_key_here")

    def get_status(self) -> Dict[str, Any]:
        return {
            "provider": LLM_PROVIDER,
            "model": LOCAL_LLM_MODEL if LLM_PROVIDER == "openai_compatible" else GEMINI_MODEL,
            "configured": self.is_configured(),
        }

    def generate_json(self, system_prompt: str, user_prompt: str) -> Dict[str, Any]:
        provider = self._ensure_provider()
        return provider.generate_json(system_prompt, user_prompt)


llm_client = LLMClient()
