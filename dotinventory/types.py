"""Data handed between the processor and whatever consumes it."""

from __future__ import annotations

from dataclasses import dataclass

_MEDIA_TYPES = {
    "png": "image/png",
    "webp": "image/webp",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
}


@dataclass(frozen=True)
class ProcessedImage:
    """One finished image: the bytes plus facts a transport may want to show."""

    data: bytes
    extension: str
    width: int
    height: int
    elapsed_s: float
    subject_ratio: float | None = None
    """Share of pixels kept, when the processor knows it."""
    notes: tuple[str, ...] = ()
    """Short human-readable extras, such as ``("scaled to fit",)``."""

    @property
    def media_type(self) -> str:
        return _MEDIA_TYPES.get(self.extension.lower(), "application/octet-stream")

    def filename(self, stem: str = "image", *, template: str = "{stem}-no-bg.{ext}") -> str:
        return template.format(stem=stem, ext=self.extension)