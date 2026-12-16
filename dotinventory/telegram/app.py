"""Wiring helpers: build a standalone app or mount handlers into an existing one."""

from __future__ import annotations

import asyncio
import logging

from telegram import BotCommand
from telegram.error import TelegramError
from telegram.ext import Application, ApplicationBuilder, BaseHandler

from ..ai import ItemAdvisor
from ..inventory import InventoryService
from ..ports import ImageProcessor
from .handlers import InventoryHandlers, handle_error
from .options import BotOptions

LOG = logging.getLogger(__name__)


def build_handlers(
    processor: ImageProcessor,
    inventory: InventoryService | None = None,
    options: BotOptions | None = None,
    advisor: ItemAdvisor | None = None,
) -> list[BaseHandler]:
    """Handlers for a host bot to register itself."""
    return InventoryHandlers(processor, inventory, options, advisor).handlers()


def register_handlers(
    app: Application,
    processor: ImageProcessor,
    inventory: InventoryService | None = None,
    options: BotOptions | None = None,
    *,
    advisor: ItemAdvisor | None = None,
    group: int | None = None,
) -> list[BaseHandler]:
    """Add the inventory handlers to an existing python-telegram-bot app."""
    options = options or BotOptions()
    handlers = build_handlers(processor, inventory, options, advisor)
    target_group = options.group if group is None else group
    for handler in handlers:
        app.add_handler(handler, group=target_group)
    if options.install_error_handler:
        app.add_error_handler(handle_error)
    return handlers


def command_menu(options: BotOptions) -> list[tuple[str, str]]:
    """The command list shown when a user types a slash."""
    entries = (
        (options.start_command, "Start the bot"),
        (options.help_command, "What this bot can do, with buttons"),
        (options.add_command, "Add an inventory item"),
        (options.list_command, "Browse the inventory"),
        (options.details_command, "Show one item with its photo"),
        (options.edit_command, "Change an item or delete it"),
        (options.delete_command, "Delete an item"),
        (options.cancel_command, "Abandon the current question"),
        (options.skip_command, "Skip the optional photo or brand"),
    )
    return [(name, description) for name, description in entries if name]


async def _sync_commands(app: Application, options: BotOptions) -> None:
    if not options.register_commands:
        return
    wanted = command_menu(options)
    if not wanted:
        return
    try:
        current = await app.bot.get_my_commands()
    except TelegramError as exc:
        LOG.warning("Could not read the Telegram command menu: %s", exc)
        return

    if [(item.command, item.description) for item in current] == wanted:
        LOG.info("Telegram command menu already up to date")
        return

    try:
        await app.bot.set_my_commands([BotCommand(name, text) for name, text in wanted])
    except TelegramError as exc:
        LOG.warning("Could not register the command menu: %s", exc)
    else:
        LOG.info("Registered %d commands with Telegram", len(wanted))


def _make_post_init(
    processor: ImageProcessor,
    inventory: InventoryService | None = None,
    options: BotOptions | None = None,
):
    options = options or BotOptions()

    async def post_init(app: Application) -> None:
        await _sync_commands(app, options)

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
    advisor: ItemAdvisor | None = None,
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
        .post_init(_make_post_init(processor, inventory, options))
        .build()
    )
    register_handlers(app, processor, inventory, options, advisor=advisor)
    return app