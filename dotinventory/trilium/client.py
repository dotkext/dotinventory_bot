"""Thin ETAPI client for Trilium.

Auth is the raw ETAPI token in the ``Authorization`` header, as documented at
https://docs.triliumnotes.org/user-guide/advanced-usage/etapi
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any

import requests

from ..env import env_bool, env_float, env_str
from ..errors import ProcessingError

LOG = logging.getLogger(__name__)

_DEFAULT_TIMEOUT = 20.0


class TriliumError(ProcessingError):
    """A Trilium call failed in a way worth telling the user about."""


class TriliumNotFound(TriliumError):
    """The requested note or attachment does not exist."""


@dataclass(frozen=True)
class TriliumConfig:
    url: str = ""
    token: str = ""
    inventory_path: str = "Workshop/Inventory"
    inventory_note_id: str | None = None
    public_url: str = ""
    """Browser-facing base URL; defaults to the API URL when empty."""
    verify_tls: bool = True
    timeout_s: float = _DEFAULT_TIMEOUT

    @property
    def configured(self) -> bool:
        return bool(self.url and self.token)

    @property
    def base_url(self) -> str:
        return self.url.rstrip("/")

    def note_url(self, note_id: str) -> str:
        base = self.public_url or self.url
        return f"{base}/#root/{note_id}" if base else ""

    @property
    def path_segments(self) -> tuple[str, ...]:
        return tuple(part.strip() for part in self.inventory_path.split("/") if part.strip())

    def __post_init__(self) -> None:
        """Accept a bare host:port as well as a full URL, and trim whitespace."""
        url = (self.url or "").strip().rstrip("/")
        if url and "://" not in url:
            url = f"http://{url}"
        public = (self.public_url or "").strip().rstrip("/")
        if public and "://" not in public:
            public = f"http://{public}"
        object.__setattr__(self, "url", url)
        object.__setattr__(self, "public_url", public)
        object.__setattr__(self, "token", (self.token or "").strip())

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> TriliumConfig:
        env = os.environ if env is None else env
        return cls(
            url=env_str(env, "TRILIUM_URL"),
            token=env_str(env, "TRILIUM_TOKEN"),
            inventory_path=env_str(env, "TRILIUM_INVENTORY_PATH", "Workshop/Inventory"),
            inventory_note_id=env_str(env, "TRILIUM_INVENTORY_NOTE_ID") or None,
            public_url=env_str(env, "TRILIUM_PUBLIC_URL"),
            verify_tls=env_bool(env, "TRILIUM_VERIFY_TLS", True),
            timeout_s=env_float(env, "TRILIUM_TIMEOUT_S", _DEFAULT_TIMEOUT, minimum=1.0),
        )


class TriliumClient:
    """Blocking ETAPI calls; keep one instance per process."""

    def __init__(self, config: TriliumConfig, session: requests.Session | None = None) -> None:
        self.config = config
        self._session = session or requests.Session()
        if config.token:
            self._session.headers["Authorization"] = config.token

    # -- plumbing ---------------------------------------------------------- #

    def _url(self, path: str) -> str:
        return f"{self.config.base_url}/etapi{path}"

    def _request(self, method: str, path: str, **kwargs: Any) -> requests.Response:
        try:
            response = self._session.request(
                method,
                self._url(path),
                timeout=self.config.timeout_s,
                verify=self.config.verify_tls,
                **kwargs,
            )
        except requests.RequestException as exc:
            raise TriliumError(f"Could not reach Trilium at {self.config.base_url}: {exc}") from exc

        if response.status_code == 401:
            raise TriliumError("Trilium rejected the token (HTTP 401). Check TRILIUM_TOKEN.")
        if response.status_code == 404:
            raise TriliumNotFound("That note does not exist in Trilium any more.")
        if response.status_code >= 400:
            raise TriliumError(
                f"Trilium returned HTTP {response.status_code}{self._detail(response)}"
            )
        return response

    @staticmethod
    def _detail(response: requests.Response) -> str:
        try:
            message = response.json().get("message")
        except (ValueError, AttributeError):
            return ""
        return f": {message}" if message else ""

    def _json(self, method: str, path: str, **kwargs: Any) -> Any:
        return self._request(method, path, **kwargs).json()

    # -- endpoints --------------------------------------------------------- #

    def app_info(self) -> dict:
        return self._json("GET", "/app-info")

    def search(
        self,
        query: str,
        *,
        ancestor_note_id: str | None = None,
        depth: str | None = None,
        limit: int | None = None,
    ) -> list[dict]:
        params: dict[str, Any] = {"search": query}
        if ancestor_note_id:
            params["ancestorNoteId"] = ancestor_note_id
            params["ancestorDepth"] = depth or "eq1"
        if limit:
            params["limit"] = limit
        body = self._json("GET", "/notes", params=params)
        results = body.get("results") if isinstance(body, dict) else None
        return results or []

    def get_note(self, note_id: str) -> dict:
        return self._json("GET", f"/notes/{note_id}")

    def create_note(
        self,
        parent_note_id: str,
        title: str,
        *,
        content: str = "",
        note_type: str = "text",
        mime: str | None = None,
    ) -> dict:
        body: dict[str, Any] = {
            "parentNoteId": parent_note_id,
            "title": title,
            "type": note_type,
            "content": content,
        }
        if mime:
            body["mime"] = mime
        return self._json("POST", "/create-note", json=body)["note"]

    def update_note(self, note_id: str, **fields: Any) -> dict:
        return self._json("PATCH", f"/notes/{note_id}", json=fields)

    def delete_note(self, note_id: str) -> None:
        self._request("DELETE", f"/notes/{note_id}")

    def note_content(self, note_id: str) -> str:
        return self._request("GET", f"/notes/{note_id}/content").text

    def set_note_content(self, note_id: str, content: str) -> None:
        # ETAPI only accepts text/plain for text notes and octet-stream for
        # binary ones; anything else arrives as a null body.
        self._request(
            "PUT",
            f"/notes/{note_id}/content",
            data=content.encode("utf-8"),
            headers={"Content-Type": "text/plain"},
        )

    def create_label(self, note_id: str, name: str, value: str = "") -> dict:
        body = {"noteId": note_id, "type": "label", "name": name, "value": value}
        return self._json("POST", "/attributes", json=body)

    def update_attribute(self, attribute_id: str, **fields: Any) -> dict:
        return self._json("PATCH", f"/attributes/{attribute_id}", json=fields)

    def list_attachments(self, note_id: str) -> list[dict]:
        body = self._json("GET", f"/notes/{note_id}/attachments")
        return body if isinstance(body, list) else body.get("attachments", [])

    def create_attachment(
        self, note_id: str, title: str, mime: str, *, role: str = "file", position: int = 10
    ) -> dict:
        body = {
            "ownerId": note_id,
            "role": role,
            "mime": mime,
            "title": title,
            "position": position,
        }
        return self._json("POST", "/attachments", json=body)

    def upload_attachment(self, attachment_id: str, data: bytes) -> None:
        self._request(
            "PUT",
            f"/attachments/{attachment_id}/content",
            data=data,
            headers={"Content-Type": "application/octet-stream"},
        )

    def download_attachment(self, attachment_id: str) -> bytes:
        return self._request("GET", f"/attachments/{attachment_id}/content").content