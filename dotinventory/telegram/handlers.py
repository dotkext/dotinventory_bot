"""Telegram commands and flows, written against the storage and imaging ports."""

from __future__ import annotations

import asyncio
import html
import io
import logging
from dataclasses import dataclass, field
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Message, Update
from telegram.constants import ChatAction, ParseMode
from telegram.error import TelegramError
from telegram.ext import (
    BaseHandler,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from ..errors import ProcessingError
from ..images import IMAGE_SUFFIXES, flatten_to_jpeg
from ..inventory import InventoryItem, InventoryService
from ..ports import ImageProcessor
from ..types import ProcessedImage
from .options import BotOptions
from .texts import render

LOG = logging.getLogger(__name__)

CALLBACK_PREFIX = "inv"
_NOOP = f"{CALLBACK_PREFIX}:noop"
MAX_CAPTION = 1000
MAX_NAME = 80


@dataclass
class _AddFlow:
    stage: str = "name"  # name -> image -> brand
    name: str = ""
    brand: str = ""
    image: bytes | None = None
    mime: str = "image/png"
    prompt_ids: list[int] = field(default_factory=list)


@dataclass
class _EditFlow:
    note_id: str
    field: str  # name | brand | notes


Pending = _AddFlow | _EditFlow


class InventoryHandlers:
    """All handlers for one bot registration.

    The class owns the per-chat conversation state; the processor and the
    inventory are injected, so the same flows work with any backend.
    """

    def __init__(
        self,
        processor: ImageProcessor,
        inventory: InventoryService | None = None,
        options: BotOptions | None = None,
    ) -> None:
        self.processor = processor
        self.inventory = inventory
        self.options = options or BotOptions()
        self.texts = self.options.texts
        self._pending: dict[int, Pending] = {}
        self._semaphore: asyncio.Semaphore | None = None

    @property
    def semaphore(self) -> asyncio.Semaphore:
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(max(1, self.options.max_concurrent))
        return self._semaphore

    # -- registration ------------------------------------------------------ #

    def handlers(self) -> list[BaseHandler]:
        options = self.options
        commands = (
            (options.start_command, self.cmd_start),
            (options.help_command, self.cmd_help),
            (options.add_command, self.cmd_add),
            (options.list_command, self.cmd_list),
            (options.details_command, self.cmd_details),
            (options.edit_command, self.cmd_edit),
            (options.delete_command, self.cmd_delete),
            (options.cancel_command, self.cmd_cancel),
            (options.skip_command, self.cmd_skip),
        )
        handlers: list[BaseHandler] = [
            CommandHandler(name, callback) for name, callback in commands if name
        ]
        handlers.append(MessageHandler(filters.PHOTO | filters.Document.ALL, self.on_image))
        handlers.append(MessageHandler(filters.TEXT & ~filters.COMMAND, self.on_text))
        handlers.append(
            CallbackQueryHandler(self.on_callback, pattern=rf"^{CALLBACK_PREFIX}:")
        )
        return handlers

    # -- access ------------------------------------------------------------ #

    def _allowed(self, update: Update) -> bool:
        if not self.options.allowed_users:
            return True
        user = update.effective_user
        return user is not None and user.id in self.options.allowed_users

    async def _denied(self, update: Update) -> bool:
        if self._allowed(update):
            return False
        message = update.effective_message
        if message is not None:
            await message.reply_text(self.texts.private)
        return True

    # -- commands ---------------------------------------------------------- #

    async def cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._denied(update):
            return
        await update.effective_message.reply_text(
            render(self.texts.start, max_mb=self.options.max_input_mb),
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )

    async def cmd_help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._denied(update):
            return
        await update.effective_message.reply_text(
            self._help_text(),
            parse_mode=ParseMode.HTML,
            reply_markup=self._help_keyboard(),
            disable_web_page_preview=True,
        )

    def _help_text(self) -> str:
        return render(
            self.texts.help,
            concurrency=self.options.max_concurrent,
            max_mb=self.options.max_input_mb,
        )

    def _help_keyboard(self) -> InlineKeyboardMarkup | None:
        if self.inventory is None:
            return None
        rows = [
            [
                InlineKeyboardButton(
                    self.texts.btn_add, callback_data=f"{CALLBACK_PREFIX}:menu:add"
                ),
                InlineKeyboardButton(
                    self.texts.btn_list, callback_data=f"{CALLBACK_PREFIX}:menu:list"
                ),
            ],
            [
                InlineKeyboardButton(
                    self.texts.btn_details, callback_data=f"{CALLBACK_PREFIX}:menu:details"
                ),
                InlineKeyboardButton(
                    self.texts.btn_edit, callback_data=f"{CALLBACK_PREFIX}:menu:edit"
                ),
            ],
            [
                InlineKeyboardButton(
                    self.texts.btn_delete, callback_data=f"{CALLBACK_PREFIX}:menu:delete"
                )
            ],
        ]
        return InlineKeyboardMarkup(rows)

    async def _menu_action(
        self, context: ContextTypes.DEFAULT_TYPE, query, choice: str
    ) -> None:
        if choice == "add":
            if self.inventory is None:
                await query.edit_message_text(self.texts.inventory_unavailable)
                return
            flow = _AddFlow(stage="name")
            self._pending[query.message.chat_id] = flow
            sent = await query.edit_message_text(self.texts.add_name_prompt)
            flow.prompt_ids.append(sent.message_id)
            return
        if choice in {"list", "details", "edit", "delete"}:
            mode = {"list": "view", "details": "view", "edit": "edit", "delete": "delete"}[choice]
            await self._show_page(context, query, mode, 0)
            return
        await query.edit_message_text(
            self._help_text(), parse_mode=ParseMode.HTML, reply_markup=self._help_keyboard()
        )

    async def cmd_cancel(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._denied(update):
            return
        message = update.effective_message
        pending = self._pending.pop(message.chat_id, None)
        if isinstance(pending, _AddFlow):
            await self._drop_prompts(context, message.chat_id, pending)
        await message.reply_text(self.texts.cancel_done if pending else self.texts.hint)

    async def cmd_add(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._denied(update):
            return
        message = update.effective_message
        if self.inventory is None:
            await message.reply_text(self.texts.inventory_unavailable)
            return
        previous = self._pending.get(message.chat_id)
        if isinstance(previous, _AddFlow):
            await self._drop_prompts(context, message.chat_id, previous)
        flow = _AddFlow(stage="name")
        self._pending[message.chat_id] = flow
        await self._ask(message, self.texts.add_name_prompt, flow)

    async def cmd_list(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._denied(update):
            return
        message = update.effective_message
        if self.inventory is None:
            await message.reply_text(self.texts.inventory_unavailable)
            return
        try:
            await self._send_picker(context, message.chat_id, "view", 0, message.message_id)
        except ProcessingError as exc:
            await message.reply_text(render(self.texts.request_failed, error=exc))

    async def cmd_details(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._denied(update):
            return
        message = update.effective_message
        if self.inventory is None:
            await message.reply_text(self.texts.inventory_unavailable)
            return
        query = " ".join(context.args or []).strip()
        if not query:
            await self._send_picker(context, message.chat_id, "view", 0, message.message_id)
            return
        try:
            matches = await asyncio.to_thread(self.inventory.find_items, query)
        except ProcessingError as exc:
            await message.reply_text(render(self.texts.request_failed, error=exc))
            return
        if not matches:
            await message.reply_text(render(self.texts.not_found, query=query))
            return
        if len(matches) > 1:
            await self._send_picker(
                context, message.chat_id, "view", 0, message.message_id, items=matches
            )
            return
        await self._send_details(context, message.chat_id, matches[0], message.message_id)

    async def cmd_edit(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._denied(update):
            return
        message = update.effective_message
        if self.inventory is None:
            await message.reply_text(self.texts.inventory_unavailable)
            return
        query = " ".join(context.args or []).strip()
        if not query:
            await self._send_picker(context, message.chat_id, "edit", 0, message.message_id)
            return
        try:
            matches = await asyncio.to_thread(self.inventory.find_items, query)
        except ProcessingError as exc:
            await message.reply_text(render(self.texts.request_failed, error=exc))
            return
        if not matches:
            await message.reply_text(render(self.texts.not_found, query=query))
            return
        if len(matches) > 1:
            await self._send_picker(
                context, message.chat_id, "edit", 0, message.message_id, items=matches
            )
            return
        await self._send_edit_menu(context, message.chat_id, matches[0], message.message_id)

    async def cmd_delete(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._denied(update):
            return
        message = update.effective_message
        if self.inventory is None:
            await message.reply_text(self.texts.inventory_unavailable)
            return
        query = " ".join(context.args or []).strip()
        if not query:
            await self._send_picker(context, message.chat_id, "delete", 0, message.message_id)
            return
        try:
            matches = await asyncio.to_thread(self.inventory.find_items, query)
        except ProcessingError as exc:
            await message.reply_text(render(self.texts.request_failed, error=exc))
            return
        if not matches:
            await message.reply_text(render(self.texts.not_found, query=query))
            return
        if len(matches) > 1:
            await self._send_picker(
                context, message.chat_id, "delete", 0, message.message_id, items=matches
            )
            return
        await self._send_delete_confirm(context, message.chat_id, matches[0], message.message_id)

    async def cmd_skip(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._denied(update):
            return
        message = update.effective_message
        pending = self._pending.get(message.chat_id)
        if isinstance(pending, _AddFlow) and pending.stage == "image":
            pending.image = None
            await self._drop_prompts(context, message.chat_id, pending)
            if self.options.brand_prompt:
                pending.stage = "brand"
                await self._ask(message, self.texts.add_brand_prompt, pending)
            else:
                await self._finish_add(message, context, pending)
            return
        if isinstance(pending, _AddFlow) and pending.stage == "brand":
            pending.brand = ""
            await self._drop_prompts(context, message.chat_id, pending)
            await self._finish_add(message, context, pending)
            return
        await message.reply_text(self.texts.hint)

    # -- plain text -------------------------------------------------------- #

    async def on_text(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._denied(update):
            return
        message = update.effective_message
        pending = self._pending.get(message.chat_id)
        if pending is None:
            await message.reply_text(self.texts.hint)
            return
        if isinstance(pending, _AddFlow):
            if pending.stage == "name":
                await self._take_name(message, context, pending)
            elif pending.stage == "brand":
                await self._take_brand(message, context, pending)
            else:
                await message.reply_text(self.texts.add_image_expected)
            return
        await self._take_edit_value(message, context, pending)

    async def _drop_prompts(
        self, context: ContextTypes.DEFAULT_TYPE, chat_id: int, flow: _AddFlow
    ) -> None:
        """Remove the questions the user already answered."""
        for message_id in flow.prompt_ids:
            try:
                await context.bot.delete_message(chat_id, message_id)
            except TelegramError:
                pass
        flow.prompt_ids.clear()

    async def _ask(
        self, message: Message, text: str, flow: _AddFlow, **kwargs
    ) -> Message:
        sent = await message.reply_text(text, **kwargs)
        flow.prompt_ids.append(sent.message_id)
        return sent

    async def _take_name(
        self, message: Message, context: ContextTypes.DEFAULT_TYPE, pending: _AddFlow
    ) -> None:
        name = (message.text or "").strip()
        if not 1 <= len(name) <= MAX_NAME:
            await message.reply_text(self.texts.add_bad_name)
            return
        if self.inventory and await self._name_taken(name):
            await message.reply_text(
                render(self.texts.add_duplicate, name=html.escape(name)),
                parse_mode=ParseMode.HTML,
            )
            return

        pending.name = name
        pending.stage = "image"
        await self._drop_prompts(context, message.chat_id, pending)
        await self._ask(
            message,
            render(self.texts.add_image_prompt, name=html.escape(name)),
            pending,
            parse_mode=ParseMode.HTML,
        )

    async def _take_brand(
        self, message: Message, context: ContextTypes.DEFAULT_TYPE, pending: _AddFlow
    ) -> None:
        brand = (message.text or "").strip()
        pending.brand = "" if brand in {"-", "—"} else brand[:80]
        await self._drop_prompts(context, message.chat_id, pending)
        await self._finish_add(message, context, pending)

    async def _name_taken(self, name: str, *, except_note_id: str | None = None) -> bool:
        assert self.inventory is not None
        items = await asyncio.to_thread(self.inventory.find_items, name)
        return any(
            item.name.casefold() == name.casefold() and item.note_id != except_note_id
            for item in items
        )

    # -- images ------------------------------------------------------------ #

    async def on_image(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._denied(update):
            return
        message = update.effective_message
        pending = self._pending.get(message.chat_id)
        if isinstance(pending, _AddFlow) and pending.stage == "image":
            image = await self._download(message)
            if image is None:
                return
            payload, _ = image
            if not await self._store_image(message, context, pending, payload):
                return
            await self._drop_prompts(context, message.chat_id, pending)
            if self.options.brand_prompt:
                pending.stage = "brand"
                await self._ask(message, self.texts.add_brand_prompt, pending)
            else:
                await self._finish_add(message, context, pending)
            return
        await self._cutout(message, context)

    async def _download(self, message: Message) -> tuple[bytes, str] | None:
        """Fetch an image from a photo or image document, telling the user about refusals."""
        limit = int(self.options.max_input_mb * 1024 * 1024)
        if not message.photo:
            document = message.document
            if document is None:
                return None
            suffix = Path(document.file_name or "").suffix.lower()
            if not (document.mime_type or "").lower().startswith("image/") and (
                suffix not in IMAGE_SUFFIXES
            ):
                await message.reply_text(self.texts.not_image)
                return None

        try:
            if message.photo:
                file = await message.photo[-1].get_file()
                mime = "image/jpeg"
            else:
                file = await message.document.get_file()
                mime = message.document.mime_type or "image/png"
        except TelegramError as exc:
            LOG.warning("Could not open file for chat %s: %s", message.chat_id, exc)
            await message.reply_text(self.texts.download_forbidden)
            return None

        if file.file_size and file.file_size > limit:
            await message.reply_text(
                render(
                    self.texts.too_large,
                    size=file.file_size / 1024 / 1024,
                    limit=self.options.max_input_mb,
                )
            )
            return None

        try:
            payload = bytes(await file.download_as_bytearray())
        except TelegramError as exc:
            LOG.warning("Download failed for chat %s: %s", message.chat_id, exc)
            await message.reply_text(self.texts.download_failed)
            return None
        return payload, mime

    async def _cutout(self, message: Message, context: ContextTypes.DEFAULT_TYPE) -> None:
        image = await self._download(message)
        if image is None:
            return
        payload, _ = image

        status = await message.reply_text(self.texts.processing)
        if getattr(self.processor, "loaded", True) is False:
            await _edit_status(status, self.texts.loading_model)
        await context.bot.send_chat_action(message.chat_id, ChatAction.UPLOAD_DOCUMENT)
        try:
            result = await self._process(payload)
        except asyncio.TimeoutError:
            LOG.warning("Processing timed out for chat %s", message.chat_id)
            await _edit_status(status, self.texts.timeout)
            return
        except ProcessingError as exc:
            await _edit_status(status, render(self.texts.request_failed, error=exc))
            return
        except Exception:
            LOG.exception("Unexpected failure for chat %s", message.chat_id)
            await _edit_status(status, self.texts.generic_error)
            return

        stem = _stem(message)
        filename = result.filename(stem, template=self.options.filename_template)
        document = io.BytesIO(result.data)
        document.name = filename
        caption = self._caption(result)

        try:
            target: Message = message
            if self.options.send_preview:
                preview = await asyncio.to_thread(
                    flatten_to_jpeg, result.data, self.options.preview_max_side
                )
                preview_file = io.BytesIO(preview)
                preview_file.name = f"{stem}-preview.jpg"
                target = await message.reply_photo(
                    photo=preview_file,
                    caption=caption,
                    reply_to_message_id=message.message_id,
                    allow_sending_without_reply=True,
                    read_timeout=120,
                )
            await target.reply_document(
                document=document,
                filename=filename,
                caption=None if self.options.send_preview else caption,
                reply_to_message_id=message.message_id,
                allow_sending_without_reply=True,
                write_timeout=180,
            )
        except TelegramError as exc:
            LOG.warning("Sending result failed for chat %s: %s", message.chat_id, exc)
            await _edit_status(status, self.texts.send_failed)
            return
        await _delete_quietly(status)

    async def _process(self, payload: bytes) -> ProcessedImage:
        async with self.semaphore:
            return await asyncio.wait_for(
                asyncio.to_thread(self.processor.process, payload),
                timeout=self.options.timeout_s,
            )

    async def _store_image(
        self,
        message: Message,
        context: ContextTypes.DEFAULT_TYPE,
        flow: _AddFlow,
        payload: bytes,
    ) -> bool:
        """Cut the background out and keep the result on the flow."""
        status = await message.reply_text(self.texts.processing)
        if getattr(self.processor, "loaded", True) is False:
            await _edit_status(status, self.texts.loading_model)
        await context.bot.send_chat_action(message.chat_id, ChatAction.UPLOAD_PHOTO)
        try:
            result = await self._process(payload)
        except asyncio.TimeoutError:
            await _edit_status(status, self.texts.timeout)
            return False
        except ProcessingError as exc:
            await _edit_status(status, render(self.texts.request_failed, error=exc))
            return False
        except Exception:
            LOG.exception("Unexpected failure for chat %s", message.chat_id)
            await _edit_status(status, self.texts.generic_error)
            return False
        await _delete_quietly(status)
        flow.image = result.data
        flow.mime = result.media_type
        return True

    async def _finish_add(
        self, message: Message, context: ContextTypes.DEFAULT_TYPE, flow: _AddFlow
    ) -> None:
        assert self.inventory is not None
        try:
            item = await asyncio.to_thread(
                self.inventory.create_item,
                flow.name,
                brand=flow.brand,
                image=flow.image,
                mime=flow.mime,
            )
        except ProcessingError as exc:
            await message.reply_text(render(self.texts.request_failed, error=exc))
            return

        self._pending.pop(message.chat_id, None)
        await message.reply_text(
            render(self.texts.item_added, name=html.escape(item.name)), parse_mode=ParseMode.HTML
        )
        await self._send_details(context, message.chat_id, item, message.message_id)

    # -- callbacks --------------------------------------------------------- #

    async def on_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None or query.message is None:
            return
        if not self._allowed(update):
            await query.answer(self.texts.private, show_alert=True)
            return

        parts = (query.data or "").split(":")
        action = parts[1] if len(parts) > 1 else ""
        await query.answer()

        try:
            if action == "noop":
                return
            if action == "page":
                await self._show_page(context, query, parts[2], int(parts[3]))
            elif action == "view":
                await self._open_details(context, query, parts[2])
            elif action == "edit":
                await self._open_edit_menu(context, query, parts[2])
            elif action == "set":
                await self._open_field_prompt(query, parts[2], parts[3])
            elif action == "del":
                await self._open_delete_confirm(query, parts[2])
            elif action == "delyes":
                await self._perform_delete(query, parts[2])
            elif action == "menu":
                await self._menu_action(context, query, parts[2])
            elif action == "cancel":
                self._pending.pop(query.message.chat_id, None)
                await query.edit_message_text(self.texts.cancel_done)
            else:
                LOG.debug("Unknown callback action %r", action)
        except ProcessingError as exc:
            LOG.warning("Callback %r failed: %s", query.data, exc)
            try:
                await query.edit_message_text(render(self.texts.request_failed, error=exc))
            except TelegramError:
                pass
        except (IndexError, ValueError):
            LOG.warning("Malformed callback data %r", query.data)
        except TelegramError as exc:
            LOG.debug("Callback could not update the message: %s", exc)

    async def _show_page(
        self, context: ContextTypes.DEFAULT_TYPE, query, mode: str, page: int
    ) -> None:
        if self.inventory is None:
            await query.edit_message_text(self.texts.inventory_unavailable)
            return
        items = await asyncio.to_thread(self.inventory.list_items)
        if not items:
            await query.edit_message_text(self.texts.list_empty)
            return
        text, keyboard = self._picker(items, mode, page)
        await query.edit_message_text(
            text, parse_mode=ParseMode.HTML, reply_markup=keyboard, disable_web_page_preview=True
        )

    async def _open_details(self, context: ContextTypes.DEFAULT_TYPE, query, note_id: str) -> None:
        item = await self._load_item(note_id)
        if item is None:
            await query.edit_message_text(self.texts.details_missing)
            return
        await self._send_details(context, query.message.chat_id, item)

    async def _open_edit_menu(
        self, context: ContextTypes.DEFAULT_TYPE, query, note_id: str
    ) -> None:
        item = await self._load_item(note_id)
        if item is None:
            await query.edit_message_text(self.texts.details_missing)
            return
        await self._send_edit_menu(context, query.message.chat_id, item)

    async def _open_field_prompt(self, query, note_id: str, field: str) -> None:
        item = await self._load_item(note_id)
        if item is None:
            await query.edit_message_text(self.texts.details_missing)
            return
        prompt = self._field_prompt(item, field)
        if prompt is None:
            return
        self._pending[query.message.chat_id] = _EditFlow(note_id=note_id, field=field)
        await query.edit_message_text(
            prompt,
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            self.texts.btn_cancel,
                            callback_data=f"{CALLBACK_PREFIX}:cancel",
                        )
                    ]
                ]
            ),
        )

    async def _take_edit_value(
        self, message: Message, context: ContextTypes.DEFAULT_TYPE, flow: _EditFlow
    ) -> None:
        assert self.inventory is not None
        value = (message.text or "").strip()
        update: dict[str, str] = {}

        if flow.field == "name":
            if not 1 <= len(value) <= MAX_NAME:
                await message.reply_text(self.texts.add_bad_name)
                return
            if await self._name_taken(value, except_note_id=flow.note_id):
                await message.reply_text(
                    render(self.texts.add_duplicate, name=html.escape(value)),
                    parse_mode=ParseMode.HTML,
                )
                return
            update["name"] = value
        elif flow.field == "brand":
            update["brand"] = "" if value in {"-", "—"} else value[:80]
        elif flow.field == "notes":
            update["notes"] = "" if value in {"-", "—"} else message.text or ""
        else:
            return

        try:
            item = await asyncio.to_thread(
                self.inventory.update_item, flow.note_id, **update
            )
        except ProcessingError as exc:
            await message.reply_text(render(self.texts.request_failed, error=exc))
            return
        self._pending.pop(message.chat_id, None)
        await message.reply_text(
            render(self.texts.updated, name=html.escape(item.name)), parse_mode=ParseMode.HTML
        )
        await self._send_details(context, message.chat_id, item)

    # -- rendering --------------------------------------------------------- #

    def _picker(
        self, items: list[InventoryItem], mode: str, page: int
    ) -> tuple[str, InlineKeyboardMarkup]:
        size = max(1, self.options.page_size)
        pages = max(1, (len(items) + size - 1) // size)
        page = min(max(page, 0), pages - 1)
        window = items[page * size : page * size + size]

        rows: list[list[InlineKeyboardButton]] = []
        action = {"view": "view", "edit": "edit", "delete": "del"}.get(mode, "view")
        for item in window:
            rows.append(
                [
                    InlineKeyboardButton(
                        item.label[:60], callback_data=f"{CALLBACK_PREFIX}:{action}:{item.note_id}"
                    )
                ]
            )
        if pages > 1:
            nav: list[InlineKeyboardButton] = []
            if page > 0:
                nav.append(
                    InlineKeyboardButton(
                        self.texts.btn_prev,
                        callback_data=f"{CALLBACK_PREFIX}:page:{mode}:{page - 1}",
                    )
                )
            nav.append(InlineKeyboardButton(f"{page + 1}/{pages}", callback_data=_NOOP))
            if page < pages - 1:
                nav.append(
                    InlineKeyboardButton(
                        self.texts.btn_next,
                        callback_data=f"{CALLBACK_PREFIX}:page:{mode}:{page + 1}",
                    )
                )
            rows.append(nav)

        title = render(self.texts.list_title, count=len(items))
        prompt = {
            "view": self.texts.pick_prompt,
            "edit": self.texts.pick_edit_prompt,
            "delete": self.texts.pick_delete_prompt,
        }.get(mode, self.texts.pick_prompt)
        return f"{title}\n{prompt}", InlineKeyboardMarkup(rows)

    async def _send_picker(
        self,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        mode: str,
        page: int,
        reply_to: int | None = None,
        *,
        items: list[InventoryItem] | None = None,
    ) -> None:
        if self.inventory is None:
            return
        if items is None:
            items = await asyncio.to_thread(self.inventory.list_items)
        if not items:
            await context.bot.send_message(chat_id, self.texts.list_empty)
            return
        text, keyboard = self._picker(items, mode, page)
        await context.bot.send_message(
            chat_id,
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
            disable_web_page_preview=True,
            reply_to_message_id=reply_to,
            allow_sending_without_reply=True,
        )

    def _details_text(self, item: InventoryItem) -> str:
        lines = [f"<b>{html.escape(item.name)}</b>"]
        if item.brand:
            lines.append(f"Brand: {html.escape(item.brand)}")
        if item.added:
            lines.append(f"Added: {html.escape(item.added)}")
        if item.notes:
            lines.append("")
            lines.append("<b>Notes</b>")
            lines.append(html.escape(item.notes))
        return "\n".join(lines)

    async def _send_details(
        self,
        context: ContextTypes.DEFAULT_TYPE | None,
        chat_id: int,
        item: InventoryItem,
        reply_to: int | None = None,
    ) -> None:
        if context is None:
            return
        text = self._details_text(item)
        actions = [
            InlineKeyboardButton(
                self.texts.btn_edit, callback_data=f"{CALLBACK_PREFIX}:edit:{item.note_id}"
            )
        ]
        if item.url:
            actions.append(InlineKeyboardButton(self.texts.btn_open, url=item.url))
        keyboard = InlineKeyboardMarkup([actions])

        preview = None
        if item.image is not None and self.inventory is not None:
            try:
                payload = await asyncio.to_thread(self.inventory.image_bytes, item)
            except ProcessingError as exc:
                LOG.warning("Could not read the image for %s: %s", item.note_id, exc)
                payload = None
            if payload:
                preview = await asyncio.to_thread(
                    flatten_to_jpeg, payload, self.options.preview_max_side
                )

        if preview is not None and len(text) <= MAX_CAPTION:
            photo = io.BytesIO(preview)
            photo.name = "item.jpg"
            await context.bot.send_photo(
                chat_id,
                photo=photo,
                caption=text,
                parse_mode=ParseMode.HTML,
                reply_markup=keyboard,
                reply_to_message_id=reply_to,
                allow_sending_without_reply=True,
                read_timeout=120,
            )
            return

        await context.bot.send_message(
            chat_id,
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
            disable_web_page_preview=True,
            reply_to_message_id=reply_to,
            allow_sending_without_reply=True,
        )
        if preview is not None:
            photo = io.BytesIO(preview)
            photo.name = "item.jpg"
            await context.bot.send_photo(
                chat_id,
                photo=photo,
                reply_to_message_id=reply_to,
                allow_sending_without_reply=True,
                read_timeout=120,
            )

    async def _send_edit_menu(
        self,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        item: InventoryItem,
        reply_to: int | None = None,
    ) -> None:
        rows = [
            [
                InlineKeyboardButton(
                    self.texts.btn_edit + " title",
                    callback_data=f"{CALLBACK_PREFIX}:set:{item.note_id}:name",
                )
            ],
            [
                InlineKeyboardButton(
                    self.texts.btn_edit + " brand",
                    callback_data=f"{CALLBACK_PREFIX}:set:{item.note_id}:brand",
                )
            ],
            [
                InlineKeyboardButton(
                    self.texts.btn_edit + " notes",
                    callback_data=f"{CALLBACK_PREFIX}:set:{item.note_id}:notes",
                )
            ],
            [
                InlineKeyboardButton(
                    self.texts.btn_delete,
                    callback_data=f"{CALLBACK_PREFIX}:del:{item.note_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    self.texts.btn_cancel, callback_data=f"{CALLBACK_PREFIX}:cancel"
                )
            ],
        ]
        await context.bot.send_message(
            chat_id,
            render(self.texts.edit_menu, name=html.escape(item.name)),
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(rows),
            reply_to_message_id=reply_to,
            allow_sending_without_reply=True,
        )

    async def _send_delete_confirm(
        self,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        item: InventoryItem,
        reply_to: int | None = None,
    ) -> None:
        await context.bot.send_message(
            chat_id,
            render(self.texts.delete_confirm, name=html.escape(item.name)),
            parse_mode=ParseMode.HTML,
            reply_markup=self._delete_keyboard(item.note_id),
            reply_to_message_id=reply_to,
            allow_sending_without_reply=True,
        )

    def _delete_keyboard(self, note_id: str) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        self.texts.btn_confirm_delete,
                        callback_data=f"{CALLBACK_PREFIX}:delyes:{note_id}",
                    ),
                    InlineKeyboardButton(
                        self.texts.btn_cancel,
                        callback_data=f"{CALLBACK_PREFIX}:cancel",
                    ),
                ]
            ]
        )

    async def _open_delete_confirm(self, query, note_id: str) -> None:
        item = await self._load_item(note_id)
        if item is None:
            await query.edit_message_text(self.texts.details_missing)
            return
        await query.edit_message_text(
            render(self.texts.delete_confirm, name=html.escape(item.name)),
            parse_mode=ParseMode.HTML,
            reply_markup=self._delete_keyboard(note_id),
        )

    async def _perform_delete(self, query, note_id: str) -> None:
        if self.inventory is None:
            await query.edit_message_text(self.texts.inventory_unavailable)
            return
        item = await self._load_item(note_id)
        if item is None:
            await query.edit_message_text(self.texts.details_missing)
            return
        try:
            await asyncio.to_thread(self.inventory.delete_item, note_id)
        except ProcessingError as exc:
            await query.edit_message_text(render(self.texts.request_failed, error=exc))
            return
        await query.edit_message_text(
            render(self.texts.deleted, name=html.escape(item.name)), parse_mode=ParseMode.HTML
        )

    def _field_prompt(self, item: InventoryItem, field: str) -> str | None:
        name = html.escape(item.name)
        if field == "name":
            return render(self.texts.edit_name_prompt, name=name, value=html.escape(item.name))
        if field == "brand":
            return render(self.texts.edit_brand_prompt, name=name, value=html.escape(item.brand))
        if field == "notes":
            value = item.notes or "—"
            if len(value) > 300:
                value = value[:297] + "…"
            return render(self.texts.edit_notes_prompt, name=name, value=html.escape(value))
        return None

    async def _load_item(self, note_id: str) -> InventoryItem | None:
        if self.inventory is None:
            return None
        try:
            return await asyncio.to_thread(self.inventory.get_item, note_id)
        except ProcessingError as exc:
            LOG.warning("Could not load %s: %s", note_id, exc)
            return None

    def _caption(self, result: ProcessedImage) -> str:
        try:
            return self.options.caption(result)
        except Exception:
            LOG.exception("Caption builder failed; using the default")
            from .texts import default_caption

            return default_caption(result)


def _stem(message: Message) -> str:
    if message.document and message.document.file_name:
        raw = Path(message.document.file_name).stem
    else:
        raw = "photo"
    cleaned = "".join(ch for ch in raw if ch.isalnum() or ch in " ._-").strip(" ._-")
    return (cleaned or "photo")[:48]


async def _edit_status(status: Message, text: str) -> None:
    try:
        await status.edit_text(text)
    except TelegramError:
        pass


async def _delete_quietly(message: Message) -> None:
    try:
        await message.delete()
    except TelegramError:
        pass


async def handle_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    LOG.error("Update %s caused an error", update, exc_info=context.error)