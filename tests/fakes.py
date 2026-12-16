"""Test doubles: an in-memory inventory, a stub processor and a fake bot API."""

from __future__ import annotations

import io
from dataclasses import replace
from datetime import datetime, timezone

from PIL import Image, ImageDraw
from telegram import Chat, File, Message, Update
from telegram.ext import CallbackContext

from dotinventory import InventoryImage, InventoryItem, ProcessedImage
from dotinventory.ai import ItemSuggestion
from dotinventory.inventory import DuplicateItem, ItemNotFound
from dotinventory.trilium import TriliumConfig, TriliumError, TriliumNotFound


def cutout_png(size=(64, 48)) -> bytes:
    """A transparent PNG with an opaque subject, like the model returns."""
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rectangle((16, 8, size[0] - 16, size[1] - 8), fill=(30, 120, 200, 255))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


class StubProcessor:
    """Stands in for BackgroundRemover: no model, no wait."""

    def __init__(self) -> None:
        self.calls = 0
        self.payloads: list[bytes] = []

    def process(self, payload: bytes) -> ProcessedImage:
        self.calls += 1
        self.payloads.append(payload)
        return ProcessedImage(
            data=cutout_png(),
            extension="png",
            width=64,
            height=48,
            elapsed_s=0.02,
            subject_ratio=0.25,
        )


class FakeInventory:
    """In-memory InventoryService, mirroring the rules of the Trilium one."""

    def __init__(self) -> None:
        self.items: dict[str, InventoryItem] = {}
        self.blobs: dict[str, bytes] = {}
        self._seq = 0

    def _id(self) -> str:
        self._seq += 1
        return f"note{self._seq}"

    def seed(
        self,
        name: str,
        brand: str = "",
        notes: str = "",
        image: bytes | None = None,
        url: str = "",
        category: str = "",
        quantity: int | None = None,
        is_restock_required: bool = False,
    ):
        item = InventoryItem(
            note_id=self._id(),
            name=name,
            brand=brand,
            added="2026-12-13 10:00",
            notes=notes,
            url=url,
            category=category,
            quantity=quantity,
            is_restock_required=is_restock_required,
        )
        if image:
            attachment = f"att{self._seq}"
            self.blobs[attachment] = image
            item = replace(item, image=InventoryImage(attachment, f"{name}.png", "image/png"))
        self.items[item.note_id] = item
        return item

    def list_items(self) -> list[InventoryItem]:
        return sorted(self.items.values(), key=lambda item: item.name.casefold())

    def get_item(self, note_id: str) -> InventoryItem:
        if note_id not in self.items:
            raise ItemNotFound("missing")
        return self.items[note_id]

    def find_items(self, query: str) -> list[InventoryItem]:
        needle = query.casefold()
        return [
            item
            for item in self.list_items()
            if needle in item.name.casefold() or needle in item.brand.casefold()
        ]

    def create_item(
        self,
        name: str,
        *,
        brand: str = "",
        notes: str = "",
        category: str = "",
        quantity: int | None = None,
        is_restock_required: bool = False,
        image: bytes | None = None,
        mime: str = "image/png",
    ) -> InventoryItem:
        if any(item.name.casefold() == name.casefold() for item in self.items.values()):
            raise DuplicateItem(f"{name} exists")
        return self.seed(
            name,
            brand=brand,
            notes=notes,
            image=image,
            category=category,
            quantity=quantity,
            is_restock_required=is_restock_required,
        )

    def update_item(
        self,
        note_id: str,
        *,
        name: str | None = None,
        brand: str | None = None,
        notes: str | None = None,
        category: str | None = None,
        quantity: int | None = None,
        is_restock_required: bool | None = None,
    ) -> InventoryItem:
        item = self.get_item(note_id)
        changes: dict[str, object] = {}
        if name is not None:
            changes["name"] = name
        if brand is not None:
            changes["brand"] = brand
        if notes is not None:
            changes["notes"] = notes
        if category is not None:
            changes["category"] = category
        if quantity is not None:
            changes["quantity"] = quantity
        if is_restock_required is not None:
            changes["is_restock_required"] = is_restock_required
        updated = replace(item, **changes)
        self.items[note_id] = updated
        return updated

    def delete_item(self, note_id: str) -> None:
        if note_id not in self.items:
            raise ItemNotFound("missing")
        self.items.pop(note_id)

    def image_bytes(self, item: InventoryItem) -> bytes | None:
        if item.image is None:
            return None
        return self.blobs.get(item.image.attachment_id)


class FakeTriliumClient:
    """The subset of TriliumClient that TriliumInventory uses, in memory."""

    def __init__(self, path=("Workshop", "Inventory")) -> None:
        self.config = TriliumConfig(
            url="http://trilium:8080", token="t", inventory_path="/".join(path)
        )
        self.notes: dict[str, dict] = {}
        self.children: dict[str, list[str]] = {"root": []}
        self.contents: dict[str, str] = {}
        self.attributes: dict[str, list[dict]] = {}
        self.attachments: dict[str, list[dict]] = {}
        self.blobs: dict[str, bytes] = {}
        self._seq = 0

    def _next(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}{self._seq}"

    def _pojo(self, note_id: str) -> dict:
        note = dict(self.notes[note_id])
        note["attributes"] = list(self.attributes.get(note_id, []))
        note["childNoteIds"] = list(self.children.get(note_id, []))
        return note

    # -- client surface ---------------------------------------------------- #

    def search(self, query, *, ancestor_note_id=None, depth=None, limit=None):
        parent = ancestor_note_id or "root"
        results = []
        for note_id in self.children.get(parent, []):
            note = self.notes[note_id]
            if query.startswith("#"):
                if not any(a["name"] == query[1:] for a in self.attributes.get(note_id, [])):
                    continue
            else:
                needle = query.strip('"').casefold()
                if needle not in note["title"].casefold():
                    continue
            results.append(self._pojo(note_id))
        return results[:limit] if limit else results

    def get_note(self, note_id):
        if note_id not in self.notes:
            raise TriliumNotFound("Trilium returned HTTP 404")
        return self._pojo(note_id)

    def create_note(self, parent_note_id, title, *, content="", note_type="text", mime=None):
        note_id = self._next("note")
        self.notes[note_id] = {
            "noteId": note_id,
            "title": title,
            "type": note_type,
            "dateCreated": "2026-12-13 10:00:00.000+0000",
        }
        self.children.setdefault(parent_note_id, []).append(note_id)
        self.contents[note_id] = content
        return {"noteId": note_id}

    def update_note(self, note_id, **fields):
        self.notes[note_id].update(fields)
        return self._pojo(note_id)

    def delete_note(self, note_id):
        if note_id not in self.notes:
            raise TriliumNotFound("missing")
        del self.notes[note_id]
        for children in self.children.values():
            if note_id in children:
                children.remove(note_id)

    def note_content(self, note_id):
        return self.contents.get(note_id, "")

    def set_note_content(self, note_id, content):
        self.contents[note_id] = content

    def create_label(self, note_id, name, value=""):
        attribute = {
            "attributeId": self._next("attr"),
            "noteId": note_id,
            "type": "label",
            "name": name,
            "value": value,
        }
        self.attributes.setdefault(note_id, []).append(attribute)
        return attribute

    def update_attribute(self, attribute_id, **fields):
        for attributes in self.attributes.values():
            for attribute in attributes:
                if attribute["attributeId"] == attribute_id:
                    attribute.update(fields)
                    return attribute
        raise TriliumError("missing attribute")

    def list_attachments(self, note_id):
        return list(self.attachments.get(note_id, []))

    def create_attachment(self, note_id, title, mime, *, role="file", position=10):
        attachment = {
            "attachmentId": self._next("att"),
            "ownerId": note_id,
            "title": title,
            "mime": mime,
            "role": role,
            "position": position,
        }
        self.attachments.setdefault(note_id, []).append(attachment)
        return attachment

    def upload_attachment(self, attachment_id, data):
        self.blobs[attachment_id] = data

    def download_attachment(self, attachment_id):
        return self.blobs[attachment_id]


class FakeBot:
    """Records Bot API traffic and returns real Message objects."""

    def __init__(self) -> None:
        self.username = "testbot"
        self.chat = Chat(id=42, type=Chat.PRIVATE)
        self.messages: list[dict] = []
        self.photos: list[dict] = []
        self.documents: list[dict] = []
        self.edits: list[dict] = []
        self.answers: list[dict] = []
        self.deleted: list[int] = []
        self._message_id = 100

    def next_message(self) -> Message:
        self._message_id += 1
        message = Message(
            message_id=self._message_id,
            date=datetime.now(timezone.utc),
            chat=self.chat,
        )
        message.set_bot(self)  # type: ignore[arg-type]
        return message

    async def send_message(self, chat_id, text, **kwargs):
        message = self.next_message()
        self.messages.append(
            {"chat_id": chat_id, "text": text, "message_id": message.message_id, **kwargs}
        )
        return message

    async def send_photo(self, chat_id, photo, **kwargs):
        self.photos.append({"chat_id": chat_id, "data": _read(photo), **kwargs})
        return self.next_message()

    async def send_document(self, chat_id, document, **kwargs):
        self.documents.append({"chat_id": chat_id, "data": _read(document), **kwargs})
        return self.next_message()

    async def send_chat_action(self, *args, **kwargs):
        return True

    async def delete_message(self, chat_id, message_id, **kwargs):
        self.deleted.append(message_id)
        return True

    async def edit_message_text(self, text=None, **kwargs):
        self.edits.append({"text": text, **kwargs})
        return self.next_message()

    async def answer_callback_query(self, callback_query_id, **kwargs):
        self.answers.append(kwargs)
        return True

    async def get_file(self, file_id, **kwargs):
        return File(file_id=file_id, file_unique_id="u", file_size=1024)

    @property
    def last_message(self) -> dict:
        assert self.messages, "no message was sent"
        return self.messages[-1]


def _read(handle) -> bytes:
    if hasattr(handle, "read"):
        handle.seek(0)
        return handle.read()
    return bytes(handle)


def _update(bot, payload: dict) -> Update:
    return Update.de_json(payload, bot)


def photo_update(bot, user_id: int = 42, document: dict | None = None) -> Update:
    message = {
        "message_id": 10,
        "date": 1765000000,
        "chat": {"id": 42, "type": "private"},
        "from": {"id": user_id, "is_bot": False, "first_name": "Test"},
    }
    if document is not None:
        message["document"] = document
    else:
        message["photo"] = [
            {
                "file_id": "photo-file",
                "file_unique_id": "u",
                "width": 64,
                "height": 48,
                "file_size": 2048,
            }
        ]
    return _update(bot, {"update_id": 1, "message": message})


def text_update(bot, text: str, user_id: int = 42) -> Update:
    entities = []
    if text.startswith("/"):
        entities.append({"type": "bot_command", "offset": 0, "length": len(text.split()[0])})
    return _update(
        bot,
        {
            "update_id": 2,
            "message": {
                "message_id": 11,
                "date": 1765000000,
                "chat": {"id": 42, "type": "private"},
                "from": {"id": user_id, "is_bot": False, "first_name": "Test"},
                "text": text,
                "entities": entities,
            },
        },
    )


def callback_update(bot, data: str, user_id: int = 42) -> Update:
    return _update(
        bot,
        {
            "update_id": 3,
            "callback_query": {
                "id": "callback1",
                "from": {"id": user_id, "is_bot": False, "first_name": "Test"},
                "chat_instance": "instance",
                "data": data,
                "message": {
                    "message_id": 12,
                    "date": 1765000000,
                    "chat": {"id": 42, "type": "private"},
                    "text": "menu",
                },
            },
        },
    )


class FakeAdvisor:
    """Stands in for the AI: returns a canned suggestion and records hints."""

    def __init__(
        self, suggestion: ItemSuggestion | None = None, error: Exception | None = None
    ) -> None:
        self.suggestion = suggestion or ItemSuggestion(
            title="Cordless drill",
            brand="Makita",
            category="Power tools",
            quantity=2,
            is_restock_required=True,
            notes="18 V, two batteries",
        )
        self.error = error
        self.images: list[bytes] = []
        self.mimes: list[str] = []

    def suggest_item(self, image: bytes, mime: str = "image/png") -> ItemSuggestion:
        self.images.append(image)
        self.mimes.append(mime)
        if self.error is not None:
            raise self.error
        return self.suggestion


def handler_for(app, update: Update):
    for handlers in app.handlers.values():
        for handler in handlers:
            if handler.check_update(update):
                return handler
    raise AssertionError(f"no handler matched {update}")


def context_for(app, update: Update) -> CallbackContext:
    context = CallbackContext.from_update(update, app)
    text = update.effective_message.text if update.effective_message else None
    if text and text.startswith("/"):
        context.args = text.split()[1:]
    return context