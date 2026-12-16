"""OpenAI-compatible chat completions client for inventory suggestions.

Works with OpenAI and any compatible endpoint such as DeepSeek: configure
``AI_BASE_URL``, ``AI_API_KEY`` and ``AI_MODEL``.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

import requests

from .env import env_float, env_str
from .errors import ProcessingError

LOG = logging.getLogger(__name__)

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)

SYSTEM_PROMPT = (
    "You catalogue workshop inventory items from a product photo. "
    "The photo shows one item with its background removed. "
    "Reply with a JSON object only, no prose, using exactly these keys:\n"
    '{"title": string, "brand": string, "category": string, "quantity": integer, '
    '"is_restock_required": boolean, "notes": string}\n'
    "- title: short item name, at most 60 characters, without the brand; use the language "
    "visible on the item or its packaging, otherwise English\n"
    "- brand: manufacturer you can read on the item or recognise, or an empty string if unknown\n"
    "- category: one or two words such as 'Power tools', 'Drill bits' or 'Fasteners'\n"
    "- quantity: whole number, 1 unless the photo clearly shows several identical items\n"
    "- is_restock_required: true only when the photo suggests the item is damaged, empty or "
    "nearly used up; otherwise false\n"
    "- notes: one short sentence with the useful visible details such as size, voltage or "
    "material, or an empty string"
)

USER_PROMPT = "Identify the item in this photo and fill the JSON object."


class AiError(ProcessingError):
    """The AI request failed in a way worth showing the user."""


@dataclass(frozen=True)
class AiConfig:
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    model: str = "gpt-4o-mini"
    timeout_s: float = 30.0

    def __post_init__(self) -> None:
        base = (self.base_url or "https://api.openai.com/v1").strip().rstrip("/")
        if base and "://" not in base:
            base = f"https://{base}"
        object.__setattr__(self, "base_url", base)
        object.__setattr__(self, "api_key", (self.api_key or "").strip())
        object.__setattr__(self, "model", (self.model or "gpt-4o-mini").strip())

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> AiConfig:
        env = os.environ if env is None else env
        return cls(
            base_url=env_str(env, "AI_BASE_URL", "https://api.openai.com/v1"),
            api_key=env_str(env, "AI_API_KEY"),
            model=env_str(env, "AI_MODEL", "gpt-4o-mini"),
            timeout_s=env_float(env, "AI_TIMEOUT_S", 30.0, minimum=2.0),
        )


@dataclass(frozen=True)
class ItemSuggestion:
    title: str = ""
    brand: str = ""
    category: str = ""
    quantity: int | None = None
    is_restock_required: bool = False
    notes: str = ""


@runtime_checkable
class ItemAdvisor(Protocol):
    """Turns a product image into suggested item fields. Blocking."""

    def suggest_item(self, image: bytes, mime: str = "image/png") -> ItemSuggestion: ...


class AiClient:
    """Blocking client; one instance per process."""

    def __init__(self, config: AiConfig, session: requests.Session | None = None) -> None:
        self.config = config
        self._session = session or requests.Session()

    def suggest_item(self, image: bytes, mime: str = "image/png") -> ItemSuggestion:
        if not image:
            raise AiError("There is no image to analyse.")
        if not self.config.configured:
            raise AiError("AI is not configured. Set AI_API_KEY.")

        encoded = base64.b64encode(image).decode("ascii")
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": USER_PROMPT},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{mime};base64,{encoded}"},
                    },
                ],
            },
        ]
        body = self._chat(messages)
        content = _content_of(body)
        try:
            data = _load_json(content)
        except ValueError as exc:
            raise AiError("The AI answered with something unreadable. Try again.") from exc
        return _to_suggestion(data)

    def _chat(self, messages: list[dict[str, str]]) -> dict:
        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
        }
        response = self._post(payload)
        if response.status_code == 400:
            # Some compatible servers reject response_format; ask again without it.
            retry = {key: value for key, value in payload.items() if key != "response_format"}
            response = self._post(retry)

        if response.status_code == 401:
            raise AiError("The AI service rejected the key (HTTP 401). Check AI_API_KEY.")
        if response.status_code >= 400:
            raise AiError(
                f"The AI service returned HTTP {response.status_code}{_detail(response)}"
            )
        try:
            body = response.json()
        except ValueError as exc:
            raise AiError("The AI service returned a non-JSON response.") from exc
        if not isinstance(body, dict):
            raise AiError("The AI service returned an unexpected answer.")
        return body

    def _post(self, payload: dict[str, Any]) -> requests.Response:
        try:
            return self._session.post(
                f"{self.config.base_url}/chat/completions",
                json=payload,
                headers={"Authorization": f"Bearer {self.config.api_key}"},
                timeout=self.config.timeout_s,
            )
        except requests.RequestException as exc:
            raise AiError(f"Could not reach the AI service: {exc}") from exc


def _detail(response: requests.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return ""
    if not isinstance(body, dict):
        return ""
    error = body.get("error")
    if isinstance(error, dict):
        message = error.get("message")
    elif isinstance(error, str):
        message = error
    else:
        message = body.get("message")
    return f": {message}" if message else ""


def _content_of(body: dict) -> str:
    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise AiError("The AI service returned an unexpected answer.") from exc
    if isinstance(content, list):
        content = "".join(
            part.get("text", "") for part in content if isinstance(part, dict)
        )
    return content or ""


def _load_json(content: str) -> dict:
    text = _FENCE_RE.sub("", content.strip())
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("not an object")
    return data


def _as_int(value: object) -> int | None:
    if isinstance(value, bool):
        return int(value)
    try:
        number = int(float(value))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return max(0, min(number, 1_000_000))


def _as_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"true", "yes", "1", "y", "on"}
    return False


def _to_suggestion(data: dict) -> ItemSuggestion:
    return ItemSuggestion(
        title=str(data.get("title") or "").strip()[:80],
        brand=str(data.get("brand") or "").strip()[:80],
        category=str(data.get("category") or "").strip()[:60],
        quantity=_as_int(data.get("quantity")),
        is_restock_required=_as_bool(data.get("is_restock_required")),
        notes=str(data.get("notes") or "").strip()[:600],
    )