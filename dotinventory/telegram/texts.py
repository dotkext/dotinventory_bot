"""Every user-facing string, so a host bot can localise or rebrand."""

from __future__ import annotations

from dataclasses import dataclass

from ..types import ProcessedImage

BOT_NAME = "dotInventory"

DEFAULT_START = (
    f"<b>{BOT_NAME}</b>\n"
    "Inventory for things, with clean product photos.\n\n"
    "<b>/add</b> — name an item, then send a photo (optional)\n"
    "<b>/list</b> — browse the inventory\n"
    "<b>/details</b> — one item, with its photo\n"
    "<b>/edit</b> — change an item's title, brand or notes\n"
    "<b>/delete</b> — remove an item\n\n"
    "Or just send any photo: I'll remove its background and send it back."
)

DEFAULT_HELP = (
    "<b>How it works</b>\n\n"
    "• /add asks for a name, an optional photo, then a brand. The photo's "
    "background is removed before it is stored.\n"
    "• /list shows the items; tap one for its details and photo.\n"
    "• /edit changes a field, with the current value shown.\n"
    "• /delete moves an item to Trilium's trash after a confirmation.\n"
    "• Send a bare photo to get a transparent PNG back without storing it.\n\n"
    "Up to {concurrency} image(s) are processed at a time, and files are "
    "limited to {max_mb:g} MB."
)


@dataclass(frozen=True)
class Texts:
    start: str = DEFAULT_START
    help: str = DEFAULT_HELP
    hint: str = "Use /add, /list or /details, or send a photo to cut out."
    private: str = "Sorry, this bot is private."
    cancel_done: str = "Cancelled."

    processing: str = "🪄 Removing background…"
    loading_model: str = "🧠 Loading the model, this first image takes about 30 s…"
    timeout: str = "⏱ That image took too long. Try a smaller one."
    too_large: str = "⚠️ That image is {size:.1f} MB; the limit is {limit:g} MB."
    not_image: str = "That file is not an image. Send a JPG, PNG, WebP, BMP or TIFF."
    download_failed: str = "⚠️ I could not download that image."
    download_forbidden: str = (
        "⚠️ Telegram will not hand that file over. Bots cannot fetch files above 20 MB."
    )
    generic_error: str = "⚠️ Something broke while processing that image."
    send_failed: str = "⚠️ Telegram rejected the result, probably because of its size."
    request_failed: str = "⚠️ {error}"

    add_name_prompt: str = "What is the item called?"
    add_brand_prompt: str = "Which brand is it? Send /skip to leave it empty."
    add_image_prompt: str = "Send a photo of <b>{name}</b>, or /skip to store it without one."
    add_image_expected: str = "Send a photo, or /skip to continue without one."
    add_duplicate: str = "“<b>{name}</b>” is already in the inventory. Pick another name."
    add_bad_name: str = "Use a name between 1 and 80 characters."
    item_added: str = "✅ Added <b>{name}</b>."

    list_title: str = "<b>Inventory</b> · {count} item(s)"
    list_empty: str = "The inventory is empty. Add the first item with /add."
    pick_prompt: str = "Choose an item:"
    pick_edit_prompt: str = "Choose the item to edit:"
    pick_delete_prompt: str = "Choose the item to delete:"
    delete_confirm: str = (
        "Delete <b>{name}</b>?\n\nIt moves to Trilium's trash, where it can still be restored."
    )
    deleted: str = "🗑 Deleted <b>{name}</b>."
    not_found: str = "Nothing matches “{query}”."

    details_missing: str = "That item is no longer in the inventory."
    edit_menu: str = "<b>{name}</b>\nWhat should change?"
    edit_name_prompt: str = (
        "Send the new title for <b>{name}</b> (currently “{value}”). /cancel to stop."
    )
    edit_brand_prompt: str = (
        "Send the new brand for <b>{name}</b> (currently “{value}”). Send - to clear it, "
        "/cancel to stop."
    )
    edit_notes_prompt: str = (
        "Send the new notes for <b>{name}</b>. Send - to clear them, /cancel to stop.\n\n"
        "<i>Currently:</i> {value}"
    )
    updated: str = "✅ Updated <b>{name}</b>."
    inventory_unavailable: str = (
        "The inventory is not connected. Set TRILIUM_URL and TRILIUM_TOKEN, then restart."
    )
    unchanged: str = "Nothing changed."

    btn_add: str = "➕ Add item"
    btn_list: str = "📋 List items"
    btn_details: str = "🔎 Details"
    btn_edit: str = "✏️ Edit"
    btn_open: str = "🔗 Open in Trilium"
    btn_delete: str = "🗑 Delete"
    btn_confirm_delete: str = "🗑 Yes, delete"
    btn_cancel: str = "✖️ Cancel"
    btn_prev: str = "◀️"
    btn_next: str = "▶️"
    btn_close: str = "✖️ Close"


def render(template: str, **values: object) -> str:
    """Format a template, leaving it untouched if a host supplied odd braces."""
    try:
        return template.format(**values)
    except (KeyError, IndexError, ValueError):
        return template


def default_caption(image: ProcessedImage) -> str:
    parts = [f"✅ {image.width}×{image.height}", f"{image.elapsed_s:.1f} s"]
    if image.subject_ratio is not None:
        parts.append(f"{image.subject_ratio * 100:.0f}% subject")
    parts.extend(image.notes)
    return " · ".join(parts)