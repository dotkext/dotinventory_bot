"""Trilium-backed inventory under ``Workshop/Inventory``.

Each item is a child note of the inventory note, so the note tree doubles as
the table view: the note title is the ``Title`` column and the ``brand`` label
is the ``brand`` column. The transparent cutout is stored as an image
attachment on the item note, and free-form notes live in the note content.
"""

from __future__ import annotations

import html
import logging
import re
import threading
from datetime import datetime
from urllib.parse import quote

from ..errors import ProcessingError
from ..inventory import DuplicateItem, InventoryImage, InventoryItem, ItemNotFound
from .client import TriliumClient, TriliumError, TriliumNotFound

LOG = logging.getLogger(__name__)

ITEM_LABEL = "inventoryItem"
CATEGORY_LABEL = "category"
QUANTITY_LABEL = "quantity"
RESTOCK_LABEL = "isRestockRequired"
MARKER = "<!-- dotinventory:notes -->"
_DATE_RE = re.compile(r"Added:</b>\s*([^<]+)")
_FIGURE_RE = re.compile(r'<figure class="image">.*?</figure>', re.DOTALL)


def _now() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")


def _parse_quantity(value: object) -> int | None:
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return max(0, number)


def _truthy(value: object) -> bool:
    return str(value or "").strip().lower() in {"true", "yes", "1", "on"}


def render_content(added: str, notes: str, figure: str = "") -> str:
    lines = "".join(f"<p>{html.escape(line)}</p>" for line in notes.splitlines() if line.strip())
    body = f"<p><b>Added:</b> {html.escape(added)}</p>\n{MARKER}\n{lines or '<p></p>'}"
    return f"{body}\n{figure}" if figure else body


def image_figure(attachment_id: str, title: str) -> str:
    """The same figure markup Trilium writes when an image is pasted in."""
    return (
        f'<figure class="image"><img src="api/attachments/{attachment_id}/image/'
        f'{quote(title)}"></figure>'
    )


def parse_figure(content: str) -> str:
    match = _FIGURE_RE.search(content)
    return match.group(0) if match else ""


def parse_notes(content: str) -> str:
    body = content.split(MARKER, 1)[1] if MARKER in content else ""
    text = re.sub(r"<br\s*/?>", "\n", body, flags=re.IGNORECASE)
    text = re.sub(r"</p>\s*", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text).strip()


def parse_added(content: str) -> str:
    match = _DATE_RE.search(content)
    return html.unescape(match.group(1)).strip() if match else ""


def _short_date(value: str) -> str:
    """Trim ``2026-12-13 14:05:33.120+0100`` to ``2026-12-13 14:05``."""
    return value[:16] if len(value) >= 16 else value


class TriliumInventory:
    """Implements :class:`dotinventory.inventory.InventoryService`."""

    def __init__(
        self,
        client: TriliumClient,
        *,
        path: tuple[str, ...] | None = None,
        root_note_id: str | None = None,
        brand_field: str = "brand",
    ) -> None:
        self.client = client
        self.brand_field = brand_field
        self._segments = path or client.config.path_segments or ("Workshop", "Inventory")
        self._root_id = root_note_id or client.config.inventory_note_id
        self._lock = threading.Lock()

    # -- tree -------------------------------------------------------------- #

    def _root(self) -> str:
        if self._root_id:
            return self._root_id
        with self._lock:
            if self._root_id:
                return self._root_id
            parent = "root"
            for index, segment in enumerate(self._segments):
                child = self._find_child(parent, segment)
                if not child:
                    note = self.client.create_note(parent, segment, note_type="book")
                    child = note["noteId"]
                    if index == len(self._segments) - 1:
                        try:
                            self.client.create_label(child, "viewType", "table")
                        except TriliumError:
                            LOG.warning("Could not mark %s as a table view", segment)
                parent = child
            self._root_id = parent
        return self._root_id

    def _find_child(self, parent_id: str, title: str) -> str | None:
        try:
            results = self.client.search(
                f'"{title}"', ancestor_note_id=parent_id, depth="eq1", limit=50
            )
        except TriliumError:
            results = self.client.search(title, ancestor_note_id=parent_id, depth="eq1", limit=50)
        for note in results:
            if note.get("title") == title:
                return note.get("noteId")
        return None

    # -- mapping ----------------------------------------------------------- #

    def _labels(self, note: dict) -> dict[str, dict]:
        return {
            attribute.get("name"): attribute
            for attribute in note.get("attributes") or []
            if attribute.get("type") == "label"
        }

    def _to_item(self, note: dict, *, content: str | None = None, with_image: bool = False):
        labels = self._labels(note)
        brand = (labels.get(self.brand_field) or {}).get("value", "") or ""
        category = (labels.get(CATEGORY_LABEL) or {}).get("value", "") or ""
        quantity = _parse_quantity((labels.get(QUANTITY_LABEL) or {}).get("value"))
        restock = _truthy((labels.get(RESTOCK_LABEL) or {}).get("value"))
        added = _short_date(note.get("dateCreated", "") or "")
        notes = parse_notes(content) if content is not None else ""
        if content is not None:
            added = parse_added(content) or added

        image = None
        if with_image:
            image = self._image_for(note["noteId"])
        return InventoryItem(
            note_id=note["noteId"],
            name=note.get("title", ""),
            brand=brand,
            added=added,
            notes=notes,
            image=image,
            url=self.client.config.note_url(note["noteId"]),
            category=category,
            quantity=quantity,
            is_restock_required=restock,
        )

    def _image_for(self, note_id: str) -> InventoryImage | None:
        attachments = self.client.list_attachments(note_id)
        chosen = next(
            (a for a in attachments if a.get("role") == "image"),
            attachments[0] if attachments else None,
        )
        if not chosen:
            return None
        return InventoryImage(
            attachment_id=chosen["attachmentId"],
            title=chosen.get("title", ""),
            mime=chosen.get("mime", "application/octet-stream"),
        )

    # -- diagnostics ------------------------------------------------------- #

    def ping(self) -> str:
        """Human-readable confirmation that the server is reachable."""
        info = self.client.app_info()
        version = info.get("appVersion") or info.get("version") or "?"
        return f"Trilium {version} at {self.client.config.base_url}"

    # -- InventoryService -------------------------------------------------- #

    def list_items(self) -> list[InventoryItem]:
        """Every note under the inventory note, including rows added by hand.

        ETAPI has no children endpoint, but a note carries its childNoteIds,
        so the tree is the source of truth and no label is required.
        """
        root = self._root()
        parent = self.client.get_note(root)
        items: list[InventoryItem] = []
        for child_id in parent.get("childNoteIds") or []:
            try:
                child = self.client.get_note(child_id)
            except TriliumNotFound:
                continue
            if child.get("isDeleted"):
                continue
            items.append(self._to_item(child))
        return sorted(items, key=lambda item: item.name.casefold())

    def get_item(self, note_id: str) -> InventoryItem:
        try:
            note = self.client.get_note(note_id)
        except TriliumNotFound as exc:
            raise ItemNotFound(f"No inventory item with id {note_id}.") from exc
        try:
            content = self.client.note_content(note_id)
        except TriliumError:
            content = ""
        return self._to_item(note, content=content, with_image=True)

    def find_items(self, query: str) -> list[InventoryItem]:
        needle = query.strip().casefold()
        if not needle:
            return []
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
        name = name.strip()
        if not name:
            raise ProcessingError("An item needs a name.")
        if any(item.name.casefold() == name.casefold() for item in self.list_items()):
            raise DuplicateItem(f"An item called “{name}” already exists.")

        root = self._root()
        added = _now()
        note = self.client.create_note(root, name, content=render_content(added, notes))
        note_id = note["noteId"]

        try:
            self.client.create_label(note_id, ITEM_LABEL)
            if brand.strip():
                self.client.create_label(note_id, self.brand_field, brand.strip())
            if category.strip():
                self.client.create_label(note_id, CATEGORY_LABEL, category.strip())
            if quantity is not None:
                self.client.create_label(note_id, QUANTITY_LABEL, str(max(0, int(quantity))))
            if is_restock_required:
                self.client.create_label(note_id, RESTOCK_LABEL, "true")
            if image:
                attachment_id, title = self._attach(note_id, image, mime, name)
                self.client.set_note_content(
                    note_id, render_content(added, notes, image_figure(attachment_id, title))
                )
        except Exception:
            # Do not leave a half-made item behind when a later call fails.
            try:
                self.client.delete_note(note_id)
            except TriliumError:
                LOG.warning("Could not clean up the failed item %s", note_id)
            raise
        return self.get_item(note_id)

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
        note = self.client.get_note(note_id)
        if note.get("isDeleted"):
            raise ItemNotFound("That item was deleted in Trilium.")

        if name is not None:
            name = name.strip()
            if not name:
                raise ProcessingError("An item needs a name.")
            self.client.update_note(note_id, title=name)

        if brand is not None:
            self._upsert_label(note, self.brand_field, brand.strip())
        if category is not None:
            self._upsert_label(note, CATEGORY_LABEL, category.strip())
        if quantity is not None:
            self._upsert_label(note, QUANTITY_LABEL, str(max(0, int(quantity))))
        if is_restock_required is not None:
            self._upsert_label(note, RESTOCK_LABEL, "true" if is_restock_required else "false")

        if notes is not None:
            content = self.client.note_content(note_id)
            added = parse_added(content) or _now()
            self.client.set_note_content(
                note_id, render_content(added, notes, parse_figure(content))
            )

        return self.get_item(note_id)

    def delete_item(self, note_id: str) -> None:
        """Move the item to Trilium's trash, where it can still be restored."""
        try:
            self.client.delete_note(note_id)
        except TriliumNotFound as exc:
            raise ItemNotFound(f"No inventory item with id {note_id}.") from exc

    def image_bytes(self, item: InventoryItem) -> bytes | None:
        if item.image is None:
            return None
        return self.client.download_attachment(item.image.attachment_id)

    # -- helpers ----------------------------------------------------------- #

    def _upsert_label(self, note: dict, name: str, value: str) -> None:
        existing = self._labels(note).get(name)
        if existing:
            self.client.update_attribute(existing["attributeId"], value=value)
        else:
            self.client.create_label(note["noteId"], name, value)

    def _attach(self, note_id: str, image: bytes, mime: str, name: str) -> tuple[str, str]:
        extension = {"image/png": "png", "image/webp": "webp", "image/jpeg": "jpg"}.get(
            mime, "png"
        )
        safe = re.sub(r"[^A-Za-z0-9._ -]+", "", name).strip() or "item"
        title = f"{safe}.{extension}"
        attachment = self.client.create_attachment(note_id, title, mime, role="image")
        self.client.upload_attachment(attachment["attachmentId"], image)
        return attachment["attachmentId"], title