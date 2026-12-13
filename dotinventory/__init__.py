"""dotInventory: an inventory that keeps background-free product photos.

The package is split so each layer can be used on its own:

``dotinventory``            imaging core (background removal, encoding)
``dotinventory.inventory``  item model and the storage contract
``dotinventory.trilium``    ETAPI client and the Trilium inventory
``dotinventory.telegram``   a mountable python-telegram-bot layer

    from dotinventory import BackgroundRemover

    remover = BackgroundRemover()
    remover.warmup()
    result = remover.process(image_bytes)
    open("cutout.png", "wb").write(result.data)
"""

from __future__ import annotations

from .errors import ProcessingError
from .images import flatten_to_jpeg
from .inventory import (
    DuplicateItem,
    InventoryImage,
    InventoryItem,
    InventoryService,
    ItemNotFound,
)
from .types import ProcessedImage

__all__ = [
    "BackgroundRemover",
    "DuplicateItem",
    "InventoryImage",
    "InventoryItem",
    "InventoryService",
    "ItemNotFound",
    "ProcessedImage",
    "ProcessingError",
    "RemoverConfig",
    "flatten_to_jpeg",
]

__version__ = "0.1.0"


def __getattr__(name: str):
    """Import the ONNX-backed remover only when it is actually asked for."""
    if name in {"BackgroundRemover", "RemoverConfig"}:
        from . import remover

        return getattr(remover, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")