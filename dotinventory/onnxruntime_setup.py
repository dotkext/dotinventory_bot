"""ONNX Runtime defaults that keep inference memory bounded."""

from __future__ import annotations

import logging
import threading

LOG = logging.getLogger(__name__)

_LOCK = threading.Lock()
_PATCHED = False


def session_options():
    """Session options without the CPU arena.

    The arena reserves memory for the worst case it might see and never gives
    it back. The withoutBG pipeline then sits on several GB after one photo
    even though each run needs a fraction of that.
    """
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.enable_cpu_mem_arena = False
    options.enable_mem_pattern = False
    return options


def install_session_defaults() -> bool:
    """Make sessions created afterwards use :func:`session_options`.

    withoutbg only accepts provider names, not provider options, so the
    defaults have to be injected where it calls ``onnxruntime.InferenceSession``.
    """
    global _PATCHED
    import onnxruntime as ort

    with _LOCK:
        if _PATCHED:
            return True
        original = ort.InferenceSession

        def patched(
            path_or_bytes,
            sess_options=None,
            providers=None,
            provider_options=None,
            **kwargs,
        ):
            if sess_options is None:
                sess_options = session_options()
            return original(
                path_or_bytes,
                sess_options=sess_options,
                providers=providers,
                provider_options=provider_options,
                **kwargs,
            )

        ort.InferenceSession = patched  # type: ignore[assignment]
        _PATCHED = True
    LOG.info("ONNX Runtime CPU arena disabled")
    return True