"""Inventory domain: items, the service contract, and nothing Telegram-shaped."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from .errors import ProcessingError


class ItemNotFound(ProcessingError):
    """No inventory item matched."""


class DuplicateItem(ProcessingError):
    """An item with that name already exists."""


@dataclass(frozen=True)
class InventoryImage:
    attachment_id: str
    title: str
    mime: str


@dataclass(frozen=True)
class InventoryItem:
    note_id: str
    name: str
    brand: str = ""
    added: str = ""
    notes: str = ""
    image: InventoryImage | None = None
    url: str = ""
    category: str = ""
    quantity: int | None = None
    is_restock_required: bool = False

    @property
    def label(self) -> str:
        """Single-line name used in menus."""
        if self.brand:
            return f"{self.name} · {self.brand}"
        return self.name


@runtime_checkable
class InventoryService(Protocol):
    """What the bot needs from a storage backend.

    Any object with these methods can be plugged in: Trilium, SQLite, an HTTP
    API. All calls are blocking and are run off the event loop by the bot.
    """

    def list_items(self) -> list[InventoryItem]: ...

    def get_item(self, note_id: str) -> InventoryItem: ...

    def find_items(self, query: str) -> list[InventoryItem]: ...

    def create_item(
        self,
        name: str,
        *,
        brand: str = "",
        notes: str = "",
        category: str = "",
        quantity: int | None = None,
        is_restock_required: bool = False,
        image: bytes | None = None,
        mime: str = "image/png",
    ) -> InventoryItem: ...

    def update_item(
        self,
        note_id: str,
        *,
        name: str | None = None,
        brand: str | None = None,
        notes: str | None = None,
        category: str | None = None,
        quantity: int | None = None,
        is_restock_required: bool | None = None,
    ) -> InventoryItem: ...

    def delete_item(self, note_id: str) -> None: ...

    def image_bytes(self, item: InventoryItem) -> bytes | None: ...