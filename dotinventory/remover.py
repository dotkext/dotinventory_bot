"""The withoutBG open-weights processor."""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path

from PIL import Image
from withoutbg import WithoutBG, WithoutBGError

from .env import env_bool, env_float, env_int, env_list, env_str
from .errors import ProcessingError
from .images import decode_image, encode_alpha, subject_ratio
from .onnxruntime_setup import install_session_defaults
from .types import ProcessedImage

LOG = logging.getLogger(__name__)

_SCALE_NOTE = "scaled to fit"


@dataclass(frozen=True)
class RemoverConfig:
    """Tuning knobs, independent of how the remover is driven."""

    max_side: int = 4096
    """Longest side fed to the model; bigger images are scaled down first."""

    max_output_mb: float = 49.0
    """Cap for the encoded result."""

    model_path: str | Path | None = None
    """Explicit ONNX path; otherwise the default cached download is used."""

    providers: tuple[str, ...] | None = None
    """ONNX Runtime providers, e.g. ``("CUDAExecutionProvider",)``."""

    low_memory: bool = True
    """Keep ONNX Runtime's CPU arena off so peaks stay near the model size."""

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> RemoverConfig:
        env = os.environ if env is None else env
        providers = env_list(env, "ONNX_PROVIDERS")
        return cls(
            max_side=env_int(env, "MAX_SIDE", 4096, minimum=256),
            max_output_mb=env_float(env, "MAX_OUTPUT_MB", 49.0, minimum=1.0),
            model_path=env_str(env, "WITHOUTBG_MODEL_PATH") or None,
            providers=providers or None,
            low_memory=env_bool(env, "MODEL_LOW_MEMORY", True),
        )


class BackgroundRemover:
    """Cuts the background out of encoded images with the local ONNX model.

    One instance owns one model session, so build it once and reuse it. The
    session is created lazily by ``warmup``/``process``.
    """

    name = "withoutbg"

    def __init__(self, config: RemoverConfig | None = None) -> None:
        self.config = config or RemoverConfig()
        if self.config.low_memory:
            install_session_defaults()
        self._model = WithoutBG.open_weights(
            model_path=str(self.config.model_path) if self.config.model_path else None,
            providers=list(self.config.providers) if self.config.providers else None,
        )

    def warmup(self) -> None:
        """Download the weights on first use and build the inference session."""
        started = time.perf_counter()
        self._model.preload()
        LOG.info("Background model ready in %.1f s", time.perf_counter() - started)

    def process(self, payload: bytes) -> ProcessedImage:
        """Remove the background from encoded image bytes. Blocking, CPU-bound."""
        started = time.perf_counter()
        image = decode_image(payload)

        notes: list[str] = []
        if max(image.size) > self.config.max_side:
            image.thumbnail(
                (self.config.max_side, self.config.max_side), Image.Resampling.LANCZOS
            )
            notes.append(_SCALE_NOTE)

        try:
            cutout = self._model.remove_background(image.convert("RGB"))
        except WithoutBGError as exc:
            raise ProcessingError(f"The background model failed: {exc}") from exc
        except MemoryError as exc:
            raise ProcessingError("That image is too big to process.") from exc

        cutout = cutout.convert("RGBA")
        data, extension = encode_alpha(cutout, int(self.config.max_output_mb * 1024 * 1024))
        return ProcessedImage(
            data=data,
            extension=extension,
            width=cutout.width,
            height=cutout.height,
            elapsed_s=time.perf_counter() - started,
            subject_ratio=subject_ratio(cutout.getchannel("A")),
            notes=tuple(notes),
        )