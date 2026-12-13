"""Pillow work that is not specific to the background model."""

from __future__ import annotations

import io

from PIL import Image, ImageOps, UnidentifiedImageError

from .errors import ProcessingError

PREVIEW_MAX_SIDE = 1280
PREVIEW_QUALITY = 88
IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"})

Source = bytes | Image.Image

# Cheap first, heavier later: plain PNG, lossless WebP, then lossy WebP.
_ALPHA_FORMATS = (
    ("PNG", "png", {"compress_level": 6}),
    ("WEBP", "webp", {"quality": 100, "method": 4}),
    ("WEBP", "webp", {"quality": 90, "method": 4}),
)


def decode_image(payload: bytes) -> Image.Image:
    """Decode bytes, honouring EXIF rotation, with user-safe failures."""
    try:
        with Image.open(io.BytesIO(payload)) as opened:
            opened.load()
            return ImageOps.exif_transpose(opened)
    except UnidentifiedImageError as exc:
        raise ProcessingError("That file could not be read as an image.") from exc
    except Image.DecompressionBombError as exc:
        raise ProcessingError("That image is too large to open safely.") from exc
    except OSError as exc:
        raise ProcessingError(f"That image is damaged and could not be decoded: {exc}") from exc


def encode_alpha(image: Image.Image, max_bytes: int) -> tuple[bytes, str]:
    """Encode an image that keeps its alpha channel within ``max_bytes``."""
    for fmt, extension, params in _ALPHA_FORMATS:
        buffer = io.BytesIO()
        image.save(buffer, format=fmt, **params)
        data = buffer.getvalue()
        if len(data) <= max_bytes:
            return data, extension
    raise ProcessingError("The result is too large for the transport limit. Try a smaller image.")


def flatten_to_jpeg(
    source: Source,
    max_side: int = PREVIEW_MAX_SIDE,
    quality: int = PREVIEW_QUALITY,
    background: tuple[int, int, int] = (255, 255, 255),
) -> bytes:
    """Composite onto a solid colour and shrink, for transports without alpha."""
    image = decode_image(source) if isinstance(source, bytes) else source
    image = image.convert("RGBA")
    image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", image.size, background)
    canvas.paste(image, mask=image.getchannel("A"))
    buffer = io.BytesIO()
    canvas.save(buffer, format="JPEG", quality=quality, optimize=True)
    return buffer.getvalue()


def subject_ratio(alpha: Image.Image) -> float:
    """Share of pixels the model kept (alpha of 50% or more)."""
    histogram = alpha.histogram()
    kept = sum(histogram[128:256])
    total = alpha.width * alpha.height
    return kept / total if total else 0.0