"""Telegram layer: mount the inventory flows into any python-telegram-bot app."""

from __future__ import annotations

from .app import build_application, build_handlers, register_handlers
from .handlers import InventoryHandlers, handle_error
from .options import BotOptions
from .texts import BOT_NAME, Texts, default_caption, render

__all__ = [
    "BOT_NAME",
    "BotOptions",
    "InventoryHandlers",
    "Texts",
    "build_application",
    "build_handlers",
    "default_caption",
    "handle_error",
    "register_handlers",
    "render",
]