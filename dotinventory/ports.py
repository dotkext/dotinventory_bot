"""Contracts a host project can implement or satisfy without inheritance."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from .types import ProcessedImage


@runtime_checkable
class ImageProcessor(Protocol):
    """Turns encoded image bytes into a finished image."""

    def process(self, payload: bytes) -> ProcessedImage:
        """Blocking; callers run this off the event loop."""