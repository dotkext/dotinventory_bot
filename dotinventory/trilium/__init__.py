"""Trilium storage: ETAPI client plus the inventory implementation."""

from __future__ import annotations

from .client import TriliumClient, TriliumConfig, TriliumError, TriliumNotFound
from .inventory import (
    TriliumInventory,
    image_figure,
    parse_added,
    parse_figure,
    parse_notes,
    render_content,
)

__all__ = [
    "TriliumClient",
    "TriliumConfig",
    "TriliumError",
    "TriliumNotFound",
    "TriliumInventory",
    "build_inventory",
    "image_figure",
    "parse_added",
    "parse_figure",
    "parse_notes",
    "render_content",
]


def build_inventory(
    config: TriliumConfig | None = None,
    *,
    brand_field: str = "brand",
) -> TriliumInventory | None:
    """Return an inventory when Trilium is configured, else ``None``."""
    config = config or TriliumConfig.from_env()
    if not config.configured:
        return None
    return TriliumInventory(
        TriliumClient(config),
        path=config.path_segments,
        root_note_id=config.inventory_note_id,
        brand_field=brand_field,
    )