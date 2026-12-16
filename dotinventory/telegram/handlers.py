"""Telegram commands and flows, written against the storage and imaging ports."""

from __future__ import annotations

import asyncio
import html
import io
import logging
import secrets
import time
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

from ..ai import ItemAdvisor, ItemSuggestion
from ..errors import ProcessingError
from ..images import IMAGE_SUFFIXES, flatten_to_jpeg
from ..inventory import InventoryItem, InventoryService
from ..ports import ImageProcessor
from ..types import ProcessedImage
from .options import BotOptions
from .texts import default_caption, render

LOG = logging.getLogger(__name__)

CALLBACK_PREFIX = "inv"
_NOOP = f"{CALLBACK_PREFIX}:noop"
MAX_CAPTION = 1000
MAX_NAME = 80
_INCOMING_TTL_S = 3600.0
_INCOMING_MAX = 64
_MAX_QUANTITY = 1_000_000
_AI_IMAGE_SIDE = 1024
_YES = {"yes", "y", "true", "1", "on"}
_NO = {"no", "n", "false", "0", "off"}


@dataclass
class _AddFlow:
    stage: str = "name"  # ai -> image -> suggest -> name -> brand
    name: str = ""
    brand: str = ""
    category: str = ""
    quantity: int | None = None
    is_restock_required: bool = False
    notes: str = ""
    image: bytes | None = None
    mime: str = "image/png"
    preloaded: bytes | None = None
    ai_requested: bool = False
    no_image: bool = False
    suggestion: ItemSuggestion | None = None
    prompt_ids: list[int] = field(default_factory=list)


@dataclass
class _EditFlow:
    note_id: str
    field: str  # name | brand | category | quantity | restock | notes


@dataclass
class _Incoming:
    chat_id: int
    user_id: int
    file_id: str
    created: float


Pending = _AddFlow | _EditFlow


class InventoryHandlers:
    """All handlers for one bot registration.

    The class owns the per-chat conversation state; the processor, the
    inventory and the optional AI advisor are injected, so the same flows work
    with any backend.
    """

    def __init__(
        self,
        processor: ImageProcessor,
        inventory: InventoryService | None = None,
        options: BotOptions | None = None,
        advisor: ItemAdvisor | None = None,
    ) -> None:
        self.processor = processor
        self.inventory = inventory
        self.options = options or BotOptions()
        self.advisor = advisor
        self.texts = self.options.texts
        self._pending: dict[int, Pending] = {}
        self._incoming: dict[str, _Incoming] = {}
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
        chat_id = query.message.chat_id
        if choice == "add":
            if self.inventory is None:
                await query.edit_message_text(self.texts.inventory_unavailable)
                return
            previous = self._pending.get(chat_id)
            if isinstance(previous, _AddFlow):
                await self._drop_prompts(context, chat_id, previous)
            await self._start_add(context, chat_id, _AddFlow(), query=query)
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
        await self._start_add(context, message.chat_id, _AddFlow(), reply_to=message.message_id)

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
            await self._drop_prompts(context, message.chat_id, pending)
            if pending.ai_requested:
                # The AI works from a photo; without one the flow continues manually.
                pending.ai_requested = False
                pending.no_image = True
                pending.image = None
                pending.preloaded = None
                await self._fallback_to_name(
                    context, message.chat_id, pending, reply_to=message.message_id
                )
                return
            pending.image = None
            pending.preloaded = None
            await self._after_image(context, message.chat_id, pending, reply_to=message.message_id)
            return
        if isinstance(pending, _AddFlow) and pending.stage == "brand":
            pending.brand = ""
            await self._drop_prompts(context, message.chat_id, pending)
            await self._finish_add(context, message.chat_id, pending, reply_to=message.message_id)
            return
        await message.reply_text(self.texts.hint)

    # -- add flow ---------------------------------------------------------- #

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
        self,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        text: str,
        flow: _AddFlow,
        *,
        reply_to: int | None = None,
        **kwargs,
    ) -> Message:
        sent = await context.bot.send_message(
            chat_id,
            text,
            reply_to_message_id=reply_to,
            allow_sending_without_reply=True,
            **kwargs,
        )
        flow.prompt_ids.append(sent.message_id)
        return sent

    async def _start_add(
        self,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        flow: _AddFlow,
        *,
        reply_to: int | None = None,
        query=None,
    ) -> None:
        """First question of the add flow: AI suggestions or straight to the name."""
        self._pending[chat_id] = flow
        if self.advisor is not None:
            flow.stage = "ai"
            text, markup = self.texts.ai_offer, self._ai_keyboard()
        else:
            flow.stage = "name"
            text, markup = self.texts.add_name_prompt, None

        if query is not None:
            sent = await query.edit_message_text(
                text, parse_mode=ParseMode.HTML, reply_markup=markup
            )
            flow.prompt_ids.append(sent.message_id)
            return
        await self._ask(
            context,
            chat_id,
            text,
            flow,
            reply_to=reply_to,
            parse_mode=ParseMode.HTML,
            reply_markup=markup,
        )

    def _ai_keyboard(self) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        self.texts.btn_ai_yes, callback_data=f"{CALLBACK_PREFIX}:aichoice:yes"
                    ),
                    InlineKeyboardButton(
                        self.texts.btn_ai_no, callback_data=f"{CALLBACK_PREFIX}:aichoice:no"
                    ),
                ]
            ]
        )

    def _suggestion_keyboard(self, suggestion: ItemSuggestion) -> InlineKeyboardMarkup:
        title = suggestion.title if len(suggestion.title) <= 24 else suggestion.title[:23] + "…"
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        render(self.texts.btn_ai_accept, title=title),
                        callback_data=f"{CALLBACK_PREFIX}:aiapply:accept",
                    ),
                    InlineKeyboardButton(
                        self.texts.btn_ai_change, callback_data=f"{CALLBACK_PREFIX}:aiapply:change"
                    ),
                ]
            ]
        )

    def _suggestion_text(self, suggestion: ItemSuggestion) -> str:
        return render(
            self.texts.ai_suggestion,
            title=html.escape(suggestion.title or "—"),
            brand=html.escape(suggestion.brand or "—"),
            category=html.escape(suggestion.category or "—"),
            quantity=suggestion.quantity if suggestion.quantity is not None else "—",
            restock="yes" if suggestion.is_restock_required else "no",
            notes=html.escape(suggestion.notes or "—"),
        )

    @staticmethod
    def _apply_suggestion(
        flow: _AddFlow, suggestion: ItemSuggestion, *, include_title: bool
    ) -> None:
        if include_title:
            flow.name = suggestion.title[:MAX_NAME]
        flow.brand = suggestion.brand[:80]
        flow.category = suggestion.category[:60]
        flow.quantity = suggestion.quantity
        flow.is_restock_required = suggestion.is_restock_required
        flow.notes = suggestion.notes

    async def _handle_ai_choice(
        self, context: ContextTypes.DEFAULT_TYPE, query, choice: str
    ) -> None:
        chat_id = query.message.chat_id
        flow = self._pending.get(chat_id)
        if not isinstance(flow, _AddFlow) or flow.stage != "ai":
            await _edit_quietly(query, self.texts.stale_choice)
            return
        await self._drop_prompts(context, chat_id, flow)
        if choice != "yes":
            flow.stage = "name"
            await self._ask(context, chat_id, self.texts.add_name_prompt, flow)
            return

        flow.ai_requested = True
        if flow.image is None and flow.preloaded is not None:
            if not await self._store_image(context, chat_id, flow, flow.preloaded):
                flow.stage = "image"
                await self._ask(context, chat_id, self.texts.ai_image_prompt, flow)
                return
            flow.preloaded = None
        if flow.image is not None:
            await self._request_suggestion(context, chat_id, flow)
            return
        flow.stage = "image"
        await self._ask(context, chat_id, self.texts.ai_image_prompt, flow)

    async def _handle_ai_apply(
        self, context: ContextTypes.DEFAULT_TYPE, query, choice: str
    ) -> None:
        chat_id = query.message.chat_id
        flow = self._pending.get(chat_id)
        if not isinstance(flow, _AddFlow) or flow.stage != "suggest" or flow.suggestion is None:
            await _edit_quietly(query, self.texts.stale_choice)
            return
        await self._drop_prompts(context, chat_id, flow)

        if choice == "change":
            flow.stage = "name"
            await self._ask(context, chat_id, self.texts.ai_change_prompt, flow)
            return

        suggestion = flow.suggestion
        title = suggestion.title[:MAX_NAME]
        if await self._name_taken(title):
            flow.stage = "name"
            await self._ask(
                context,
                chat_id,
                render(self.texts.add_duplicate, name=html.escape(title))
                + "\n\n"
                + self.texts.ai_change_prompt,
                flow,
                parse_mode=ParseMode.HTML,
            )
            return
        self._apply_suggestion(flow, suggestion, include_title=True)
        await self._advance_to_image(context, chat_id, flow)

    async def _fallback_to_name(
        self,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        flow: _AddFlow,
        *,
        reply_to: int | None = None,
    ) -> None:
        flow.stage = "name"
        await self._ask(context, chat_id, self.texts.add_name_prompt, flow, reply_to=reply_to)

    async def _request_suggestion(
        self,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        flow: _AddFlow,
        *,
        reply_to: int | None = None,
    ) -> None:
        """Ask the AI about the cutout that is already on the flow."""
        assert self.advisor is not None and flow.image is not None
        status = await context.bot.send_message(
            chat_id,
            self.texts.ai_thinking,
            reply_to_message_id=reply_to,
            allow_sending_without_reply=True,
        )
        try:
            # The model gets the transparent cutout flattened onto white as JPEG.
            photo = await asyncio.to_thread(flatten_to_jpeg, flow.image, _AI_IMAGE_SIDE, 88)
            suggestion = await asyncio.to_thread(self.advisor.suggest_item, photo, "image/jpeg")
        except ProcessingError as exc:
            await _edit_status(status, render(self.texts.ai_failed, error=exc))
            await self._fallback_to_name(context, chat_id, flow, reply_to=reply_to)
            return
        except Exception:
            LOG.exception("Unexpected AI failure for chat %s", chat_id)
            await _edit_status(status, self.texts.generic_error)
            await self._fallback_to_name(context, chat_id, flow, reply_to=reply_to)
            return
        await _delete_quietly(status)

        flow.suggestion = suggestion
        if not suggestion.title.strip():
            await self._fallback_to_name(context, chat_id, flow, reply_to=reply_to)
            return
        flow.stage = "suggest"
        await self._ask(
            context,
            chat_id,
            self._suggestion_text(suggestion),
            flow,
            reply_to=reply_to,
            parse_mode=ParseMode.HTML,
            reply_markup=self._suggestion_keyboard(suggestion),
        )

    async def _advance_to_image(
        self,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        flow: _AddFlow,
        *,
        reply_to: int | None = None,
    ) -> None:
        if flow.image is None and flow.no_image:
            await self._after_image(context, chat_id, flow, reply_to=reply_to)
            return
        if flow.image is None and flow.preloaded is not None:
            if not await self._store_image(
                context, chat_id, flow, flow.preloaded, reply_to=reply_to
            ):
                flow.stage = "image"
                await self._ask(
                    context,
                    chat_id,
                    render(self.texts.add_image_prompt, name=html.escape(flow.name)),
                    flow,
                    reply_to=reply_to,
                    parse_mode=ParseMode.HTML,
                )
                return
            flow.preloaded = None

        if flow.image is not None:
            await self._after_image(context, chat_id, flow, reply_to=reply_to)
            return

        flow.stage = "image"
        await self._ask(
            context,
            chat_id,
            render(self.texts.add_image_prompt, name=html.escape(flow.name)),
            flow,
            reply_to=reply_to,
            parse_mode=ParseMode.HTML,
        )

    async def _after_image(
        self,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        flow: _AddFlow,
        *,
        reply_to: int | None = None,
    ) -> None:
        if self.options.brand_prompt and not flow.brand.strip():
            flow.stage = "brand"
            await self._ask(context, chat_id, self.texts.add_brand_prompt, flow, reply_to=reply_to)
            return
        await self._finish_add(context, chat_id, flow, reply_to=reply_to)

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
        if pending.suggestion is not None and not pending.brand.strip():
            # Changing the suggested title keeps the other AI-suggested fields.
            self._apply_suggestion(pending, pending.suggestion, include_title=False)
        await self._drop_prompts(context, message.chat_id, pending)
        await self._advance_to_image(context, message.chat_id, pending, reply_to=message.message_id)

    async def _take_brand(
        self, message: Message, context: ContextTypes.DEFAULT_TYPE, pending: _AddFlow
    ) -> None:
        brand = (message.text or "").strip()
        pending.brand = "" if brand in {"-", "—"} else brand[:80]
        await self._drop_prompts(context, message.chat_id, pending)
        await self._finish_add(context, message.chat_id, pending, reply_to=message.message_id)

    async def _name_taken(self, name: str, *, except_note_id: str | None = None) -> bool:
        if self.inventory is None:
            return False
        items = await asyncio.to_thread(self.inventory.find_items, name)
        return any(
            item.name.casefold() == name.casefold() and item.note_id != except_note_id
            for item in items
        )

    # -- images ------------------------------------------------------------ #

    def _looks_like_image(self, message: Message) -> bool:
        if message.photo:
            return True
        document = message.document
        if document is None:
            return False
        if (document.mime_type or "").lower().startswith("image/"):
            return True
        suffix = Path(document.file_name or "").suffix.lower()
        return suffix in IMAGE_SUFFIXES

    def _remember_incoming(self, token: str, entry: _Incoming) -> None:
        now = time.monotonic()
        for key in [k for k, v in self._incoming.items() if now - v.created > _INCOMING_TTL_S]:
            self._incoming.pop(key, None)
        while len(self._incoming) >= _INCOMING_MAX:
            oldest = min(self._incoming, key=lambda k: self._incoming[k].created)
            self._incoming.pop(oldest, None)
        self._incoming[token] = entry

    def _incoming_keyboard(self, token: str) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        self.texts.btn_add_item,
                        callback_data=f"{CALLBACK_PREFIX}:img:{token}:add",
                    ),
                    InlineKeyboardButton(
                        self.texts.btn_just_cut,
                        callback_data=f"{CALLBACK_PREFIX}:img:{token}:cut",
                    ),
                ]
            ]
        )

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
            if not await self._store_image(
                context, message.chat_id, pending, payload, reply_to=message.message_id
            ):
                return
            await self._drop_prompts(context, message.chat_id, pending)
            if pending.ai_requested:
                await self._request_suggestion(
                    context, message.chat_id, pending, reply_to=message.message_id
                )
                return
            await self._after_image(context, message.chat_id, pending, reply_to=message.message_id)
            return

        if not self._looks_like_image(message):
            await message.reply_text(self.texts.not_image)
            return

        file_id = message.photo[-1].file_id if message.photo else message.document.file_id
        token = secrets.token_hex(4)
        user = update.effective_user
        self._remember_incoming(
            token,
            _Incoming(
                chat_id=message.chat_id,
                user_id=user.id if user else 0,
                file_id=file_id,
                created=time.monotonic(),
            ),
        )
        await message.reply_text(
            self.texts.incoming_choice,
            reply_markup=self._incoming_keyboard(token),
            reply_to_message_id=message.message_id,
            allow_sending_without_reply=True,
        )

    async def _handle_incoming(
        self, context: ContextTypes.DEFAULT_TYPE, query, token: str, choice: str
    ) -> None:
        entry = self._incoming.pop(token, None)
        chat_id = query.message.chat_id
        user = query.from_user
        expired = (
            entry is None
            or entry.chat_id != chat_id
            or (user is not None and entry.user_id != user.id)
            or time.monotonic() - entry.created > _INCOMING_TTL_S
            or choice not in {"add", "cut"}
        )
        if expired or entry is None:
            await _edit_quietly(query, self.texts.incoming_expired)
            return

        try:
            file = await context.bot.get_file(entry.file_id)
            payload = bytes(await file.download_as_bytearray())
        except TelegramError as exc:
            LOG.warning("Could not fetch the incoming image for chat %s: %s", chat_id, exc)
            await _edit_quietly(query, self.texts.download_failed)
            return

        if choice == "add":
            if self.inventory is None:
                await _edit_quietly(query, self.texts.inventory_unavailable)
                return
            previous = self._pending.get(chat_id)
            if isinstance(previous, _AddFlow):
                await self._drop_prompts(context, chat_id, previous)
            await _delete_quietly(query.message)
            await self._start_add(context, chat_id, _AddFlow(preloaded=payload))
            return

        await query.edit_message_text(self.texts.processing)
        await self._cutout(query.message, context, payload, status=query.message)

    async def _download(self, message: Message) -> tuple[bytes, str] | None:
        """Fetch an image from a photo or image document, telling the user about refusals."""
        limit = int(self.options.max_input_mb * 1024 * 1024)
        if not message.photo:
            document = message.document
            if document is None:
                return None
            if not self._looks_like_image(message):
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

    async def _cutout(
        self,
        message: Message,
        context: ContextTypes.DEFAULT_TYPE,
        payload: bytes,
        *,
        stem: str = "photo",
        status: Message | None = None,
    ) -> None:
        chat_id = message.chat_id
        if status is None:
            status = await context.bot.send_message(
                chat_id,
                self.texts.processing,
                reply_to_message_id=message.message_id,
                allow_sending_without_reply=True,
            )
        if getattr(self.processor, "loaded", True) is False:
            await _edit_status(status, self.texts.loading_model)
        await context.bot.send_chat_action(chat_id, ChatAction.UPLOAD_DOCUMENT)
        try:
            result = await self._process(payload)
        except asyncio.TimeoutError:
            LOG.warning("Processing timed out for chat %s", chat_id)
            await _edit_status(status, self.texts.timeout)
            return
        except ProcessingError as exc:
            await _edit_status(status, render(self.texts.request_failed, error=exc))
            return
        except Exception:
            LOG.exception("Unexpected failure for chat %s", chat_id)
            await _edit_status(status, self.texts.generic_error)
            return

        filename = result.filename(stem, template=self.options.filename_template)
        document = io.BytesIO(result.data)
        document.name = filename
        caption = self._caption(result)

        try:
            target_id = message.message_id
            if self.options.send_preview:
                preview = await asyncio.to_thread(
                    flatten_to_jpeg, result.data, self.options.preview_max_side
                )
                preview_file = io.BytesIO(preview)
                preview_file.name = f"{stem}-preview.jpg"
                preview_message = await context.bot.send_photo(
                    chat_id,
                    photo=preview_file,
                    caption=caption,
                    reply_to_message_id=message.message_id,
                    allow_sending_without_reply=True,
                    read_timeout=120,
                )
                target_id = preview_message.message_id
            await context.bot.send_document(
                chat_id,
                document=document,
                filename=filename,
                caption=None if self.options.send_preview else caption,
                reply_to_message_id=target_id,
                allow_sending_without_reply=True,
                write_timeout=180,
            )
        except TelegramError as exc:
            LOG.warning("Sending result failed for chat %s: %s", chat_id, exc)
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
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        flow: _AddFlow,
        payload: bytes,
        *,
        reply_to: int | None = None,
    ) -> bool:
        """Cut the background out and keep the result on the flow."""
        status = await context.bot.send_message(
            chat_id,
            self.texts.processing,
            reply_to_message_id=reply_to,
            allow_sending_without_reply=True,
        )
        if getattr(self.processor, "loaded", True) is False:
            await _edit_status(status, self.texts.loading_model)
        await context.bot.send_chat_action(chat_id, ChatAction.UPLOAD_PHOTO)
        try:
            result = await self._process(payload)
        except asyncio.TimeoutError:
            await _edit_status(status, self.texts.timeout)
            return False
        except ProcessingError as exc:
            await _edit_status(status, render(self.texts.request_failed, error=exc))
            return False
        except Exception:
            LOG.exception("Unexpected failure for chat %s", chat_id)
            await _edit_status(status, self.texts.generic_error)
            return False
        await _delete_quietly(status)
        flow.image = result.data
        flow.mime = result.media_type
        flow.no_image = False
        return True

    async def _finish_add(
        self,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        flow: _AddFlow,
        *,
        reply_to: int | None = None,
    ) -> None:
        assert self.inventory is not None
        try:
            item = await asyncio.to_thread(
                self.inventory.create_item,
                flow.name,
                brand=flow.brand,
                notes=flow.notes,
                category=flow.category,
                quantity=flow.quantity,
                is_restock_required=flow.is_restock_required,
                image=flow.image,
                mime=flow.mime,
            )
        except ProcessingError as exc:
            await context.bot.send_message(
                chat_id,
                render(self.texts.request_failed, error=exc),
                reply_to_message_id=reply_to,
                allow_sending_without_reply=True,
            )
            return

        self._pending.pop(chat_id, None)
        await context.bot.send_message(
            chat_id,
            render(self.texts.item_added, name=html.escape(item.name)),
            parse_mode=ParseMode.HTML,
            reply_to_message_id=reply_to,
            allow_sending_without_reply=True,
        )
        await self._send_details(context, chat_id, item, reply_to)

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
            if pending.stage in {"name", "suggest"}:
                await self._take_name(message, context, pending)
            elif pending.stage == "brand":
                await self._take_brand(message, context, pending)
            elif pending.stage == "image":
                await message.reply_text(self.texts.add_image_expected)
            else:
                await message.reply_text(self.texts.ai_button_expected)
            return
        await self._take_edit_value(message, context, pending)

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
            elif action == "img":
                await self._handle_incoming(context, query, parts[2], parts[3])
            elif action == "aichoice":
                await self._handle_ai_choice(context, query, parts[2])
            elif action == "aiapply":
                await self._handle_ai_apply(context, query, parts[2])
            elif action == "cancel":
                self._pending.pop(query.message.chat_id, None)
                await query.edit_message_text(self.texts.cancel_done)
            else:
                LOG.debug("Unknown callback action %r", action)
        except ProcessingError as exc:
            LOG.warning("Callback %r failed: %s", query.data, exc)
            await _edit_quietly(query, render(self.texts.request_failed, error=exc))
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
        update: dict[str, object] = {}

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
        elif flow.field == "category":
            update["category"] = "" if value in {"-", "—"} else value[:60]
        elif flow.field == "quantity":
            try:
                quantity = int(value)
            except ValueError:
                await message.reply_text(self.texts.bad_quantity)
                return
            if not 0 <= quantity <= _MAX_QUANTITY:
                await message.reply_text(self.texts.bad_quantity)
                return
            update["quantity"] = quantity
        elif flow.field == "restock":
            lowered = value.casefold()
            if lowered in _YES:
                update["is_restock_required"] = True
            elif lowered in _NO:
                update["is_restock_required"] = False
            else:
                await message.reply_text(self.texts.bad_restock)
                return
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
        lines.append(f"Brand: {html.escape(item.brand) if item.brand else '—'}")
        lines.append(f"Category: {html.escape(item.category) if item.category else '—'}")
        lines.append(f"Quantity: {item.quantity if item.quantity is not None else '—'}")
        lines.append(f"Restock required: {'yes' if item.is_restock_required else 'no'}")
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

    def _edit_button(self, label: str, note_id: str, field: str) -> InlineKeyboardButton:
        return InlineKeyboardButton(
            f"{self.texts.btn_edit} {label}",
            callback_data=f"{CALLBACK_PREFIX}:set:{note_id}:{field}",
        )

    async def _send_edit_menu(
        self,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        item: InventoryItem,
        reply_to: int | None = None,
    ) -> None:
        fields = (
            ("title", "name"),
            ("brand", "brand"),
            ("category", "category"),
            ("quantity", "quantity"),
            ("restock", "restock"),
            ("notes", "notes"),
        )
        rows = [[self._edit_button(label, item.note_id, field)] for label, field in fields]
        rows.append(
            [
                InlineKeyboardButton(
                    self.texts.btn_delete,
                    callback_data=f"{CALLBACK_PREFIX}:del:{item.note_id}",
                )
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    self.texts.btn_cancel, callback_data=f"{CALLBACK_PREFIX}:cancel"
                )
            ]
        )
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
        if field == "category":
            return render(
                self.texts.edit_category_prompt, name=name, value=html.escape(item.category or "—")
            )
        if field == "quantity":
            value = str(item.quantity) if item.quantity is not None else "—"
            return render(self.texts.edit_quantity_prompt, name=name, value=value)
        if field == "restock":
            return render(
                self.texts.edit_restock_prompt,
                name=name,
                value="yes" if item.is_restock_required else "no",
            )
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
            return default_caption(result)


async def _edit_status(status: Message, text: str) -> None:
    try:
        await status.edit_text(text)
    except TelegramError:
        pass


async def _edit_quietly(query, text: str) -> None:
    try:
        await query.edit_message_text(text)
    except TelegramError:
        pass


async def _delete_quietly(message: Message) -> None:
    try:
        await message.delete()
    except TelegramError:
        pass


async def handle_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    LOG.error("Update %s caused an error", update, exc_info=context.error)