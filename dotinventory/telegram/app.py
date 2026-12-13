"""Wiring helpers: build a standalone app or mount handlers into an existing one."""

from __future__ import annotations

import asyncio
import logging

from telegram.ext import Application, ApplicationBuilder, BaseHandler

from ..inventory import InventoryService
from ..ports import ImageProcessor
from .handlers import InventoryHandlers, handle_error
from .options import BotOptions

LOG = logging.getLogger(__name__)


def build_handlers(
    processor: ImageProcessor,
    inventory: InventoryService | None = None,
    options: BotOptions | None = None,
) -> list[BaseHandler]:
    """Handlers for a host bot to register itself."""
    return InventoryHandlers(processor, inventory, options).handlers()


def register_handlers(
    app: Application,
    processor: ImageProcessor,
    inventory: InventoryService | None = None,
    options: BotOptions | None = None,
    *,
    group: int | None = None,
) -> list[BaseHandler]:
    """Add the inventory handlers to an existing python-telegram-bot app."""
    options = options or BotOptions()
    handlers = build_handlers(processor, inventory, options)
    target_group = options.group if group is None else group
    for handler in handlers:
        app.add_handler(handler, group=target_group)
    if options.install_error_handler:
        app.add_error_handler(handle_error)
    return handlers


def _make_post_init(processor: ImageProcessor, inventory: InventoryService | None = None):
    async def post_init(app: Application) -> None:
        warmup = getattr(processor, "warmup", None)
        if callable(warmup):
            LOG.info("Warming up %s…", type(processor).__name__)
            await asyncio.to_thread(warmup)

        ping = getattr(inventory, "ping", None)
        if callable(ping):
            try:
                LOG.info("Notes server: %s", await asyncio.to_thread(ping))
            except Exception as exc:
                LOG.warning("The notes server is not reachable: %s", exc)
        try:
            me = await app.bot.get_me()
        except Exception:  # pragma: no cover - only happens on a bad token
            LOG.warning("Could not fetch the bot identity", exc_info=True)
        else:
            LOG.info("Bot @%s is up.", me.username)

    return post_init


def build_application(
    token: str,
    processor: ImageProcessor,
    inventory: InventoryService | None = None,
    options: BotOptions | None = None,
    *,
    install_error_handler: bool = True,
) -> Application:
    """Standalone bot: builds the app, warms the model and wires everything."""
    options = options or BotOptions()
    if install_error_handler:
        options = options.with_error_handler()

    app = (
        ApplicationBuilder()
        .token(token)
        .concurrent_updates(max(2, options.max_concurrent + 2))
        .read_timeout(60)
        .write_timeout(180)
        .connect_timeout(30)
        .pool_timeout(30)
        .post_init(_make_post_init(processor, inventory))
        .build()
    )
    register_handlers(app, processor, inventory, options)
    return app