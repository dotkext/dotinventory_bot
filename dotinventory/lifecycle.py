"""Load the model when it is needed and give the memory back when idle."""

from __future__ import annotations

import ctypes
import gc
import logging
import os
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .env import env_bool, env_float
from .ports import ImageProcessor
from .types import ProcessedImage

LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class LifecycleConfig:
    idle_s: float = 120.0
    """Unload after this long without work; 0 keeps the model loaded."""

    min_lifetime_s: float = 30.0
    """Never unload sooner than this after a load, so bursts stay warm."""

    eager: bool = False
    """Load at startup instead of with the first image."""

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> LifecycleConfig:
        env = os.environ if env is None else env
        return cls(
            idle_s=env_float(env, "MODEL_IDLE_S", 120.0, minimum=0.0),
            min_lifetime_s=env_float(env, "MODEL_MIN_LIFETIME_S", 30.0, minimum=0.0),
            eager=env_bool(env, "MODEL_EAGER", False),
        )


def _rss_mb() -> int | None:
    """Resident memory in MB where the platform exposes it."""
    try:
        with open("/proc/self/statm", encoding="ascii") as handle:
            resident = int(handle.read().split()[1])
        return resident * os.sysconf("SC_PAGE_SIZE") // (1024 * 1024)
    except (OSError, ValueError, IndexError):
        pass

    if sys.platform == "win32":
        try:
            from ctypes import wintypes

            class _Counters(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = _Counters()
            counters.cb = ctypes.sizeof(_Counters)
            get_info = ctypes.windll.psapi.GetProcessMemoryInfo
            get_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Counters), wintypes.DWORD]
            get_info.restype = wintypes.BOOL
            handle = ctypes.windll.kernel32.GetCurrentProcess()
            if get_info(handle, ctypes.byref(counters), counters.cb):
                return counters.WorkingSetSize // (1024 * 1024)
        except (AttributeError, OSError, ValueError):
            pass
    return None


def _release_memory() -> None:
    gc.collect()
    if sys.platform.startswith("linux"):
        try:
            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except (OSError, AttributeError):
            pass


class ModelLifecycle:
    """A blocking processor that owns the model's lifetime.

    It satisfies the same ``process`` contract as the real processor, so the
    bot does not need to know whether a model is resident. Requests are
    reference counted: an idle timer is only armed once the last one returns.
    """

    def __init__(
        self,
        factory: Callable[[], ImageProcessor],
        config: LifecycleConfig | None = None,
    ) -> None:
        self._factory = factory
        self.config = config or LifecycleConfig()
        self._lock = threading.RLock()
        self._load_lock = threading.Lock()
        self._model: ImageProcessor | None = None
        self._active = 0
        self._loaded_at = 0.0
        self._timer: threading.Timer | None = None
        self._loads = 0
        self._unloads = 0

    # -- state ------------------------------------------------------------- #

    @property
    def loaded(self) -> bool:
        with self._lock:
            return self._model is not None

    @property
    def active(self) -> int:
        with self._lock:
            return self._active

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "loaded": self._model is not None,
                "active": self._active,
                "loads": self._loads,
                "unloads": self._unloads,
                "idle_s": self.config.idle_s,
                "rss_mb": _rss_mb(),
            }

    def describe(self) -> str:
        state = "loaded" if self.loaded else "unloaded"
        idle = (
            f", unloads after {self.config.idle_s:.0f} s idle"
            if self.config.idle_s > 0
            else ", stays loaded"
        )
        return f"model {state} (loads={self._loads}, unloads={self._unloads}{idle})"

    # -- processing -------------------------------------------------------- #

    def warmup(self) -> None:
        if not self.config.eager:
            LOG.info(
                "Model loads with the first image; unloads after %.0f s idle",
                self.config.idle_s,
            )
            return
        self._load()
        with self._lock:
            self._schedule_unload()

    def process(self, payload: bytes) -> ProcessedImage:
        model = self._load()
        with self._lock:
            self._active += 1
            self._cancel_timer()
        try:
            return model.process(payload)
        finally:
            with self._lock:
                self._active -= 1
                if self._active == 0:
                    self._schedule_unload()

    def close(self) -> None:
        with self._lock:
            self._cancel_timer()
        self._unload(reason="shutdown", force=True)

    # -- internals --------------------------------------------------------- #

    def _load(self) -> ImageProcessor:
        with self._lock:
            if self._model is not None:
                return self._model

        with self._load_lock:
            with self._lock:
                if self._model is not None:
                    return self._model

            LOG.info("Loading the background model…")
            started = time.perf_counter()
            model = self._factory()
            with self._lock:
                self._model = model
                self._loaded_at = time.monotonic()
                self._loads += 1
            LOG.info(
                "Model loaded in %.1f s (rss %s MB)",
                time.perf_counter() - started,
                _rss_mb(),
            )
            return model

    def _schedule_unload(self) -> None:
        self._cancel_timer()
        if self.config.idle_s <= 0:
            return
        age = time.monotonic() - self._loaded_at if self._loaded_at else 0.0
        delay = max(self.config.idle_s, self.config.min_lifetime_s - age)
        timer = threading.Timer(delay, self._unload_if_idle)
        timer.daemon = True
        self._timer = timer
        timer.start()

    def _cancel_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _unload_if_idle(self) -> None:
        with self._lock:
            self._timer = None
            if self._model is None or self._active > 0:
                return
        self._unload(reason="idle")

    def _unload(self, *, reason: str, force: bool = False) -> None:
        with self._lock:
            if self._model is None or (self._active > 0 and not force):
                return
            age = time.monotonic() - self._loaded_at
            if not force and age < self.config.min_lifetime_s:
                self._schedule_unload()
                return
            model, self._model = self._model, None
            self._loaded_at = 0.0
            self._unloads += 1

        before = _rss_mb()
        del model
        _release_memory()
        LOG.info(
            "Model unloaded (%s) after %.0f s; rss %s -> %s MB",
            reason,
            age,
            before,
            _rss_mb(),
        )