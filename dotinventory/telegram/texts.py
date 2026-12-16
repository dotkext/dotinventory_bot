"""Every user-facing string, so a host bot can localise or rebrand."""

from __future__ import annotations

from dataclasses import dataclass

from ..types import ProcessedImage

BOT_NAME = "dotInventory"

DEFAULT_START = (
    f"<b>{BOT_NAME}</b>\n"
    "Inventory for things, with clean product photos.\n\n"
    "<b>/add</b> — add an item (AI can read the details from its photo)\n"
    "<b>/list</b> — browse the inventory\n"
    "<b>/details</b> — one item, with its photo\n"
    "<b>/edit</b> — change title, brand, category, quantity, restock or notes\n"
    "<b>/delete</b> — remove an item\n\n"
    "Or just send any photo: I'll ask whether to store it as an item or only remove "
    "the background."
)

DEFAULT_HELP = (
    "<b>How it works</b>\n\n"
    "• /add can take a photo, remove its background, and ask the AI to suggest the "
    "item's details from it before asking for a name and brand. The photo's background "
    "is removed before it is stored.\n"
    "• Send a photo at any time: choose to add it as a new item or to just get the "
    "transparent PNG back.\n"
    "• /list shows the items; tap one for its details and photo.\n"
    "• /edit changes a field, with the current value shown.\n"
    "• /delete moves an item to Trilium's trash after a confirmation.\n\n"
    "Up to {concurrency} image(s) are processed at a time, and files are "
    "limited to {max_mb:g} MB."
)


@dataclass(frozen=True)
class Texts:
    start: str = DEFAULT_START
    help: str = DEFAULT_HELP
    hint: str = "Use /add, /list or /details, or send a photo."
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

    incoming_choice: str = "What should I do with this photo?"
    btn_add_item: str = "➕ Add as new item"
    btn_just_cut: str = "✂️ Just remove background"
    incoming_expired: str = "That photo is no longer available. Send it again."

    ai_offer: str = "Gather information about the item with AI?"
    btn_ai_yes: str = "✨ Yes, use AI"
    btn_ai_no: str = "✏️ No, I'll type it"
    ai_button_expected: str = "Tap ✨ Yes or ✏️ No above."
    ai_image_prompt: str = (
        "Send a photo of the item. I'll remove the background first, then the AI will "
        "suggest its details from the cutout. Send /skip to type them manually."
    )
    ai_thinking: str = "✨ Asking the AI about the photo…"
    ai_failed: str = "⚠️ {error} Let's continue without AI."
    ai_suggestion: str = (
        "<b>✨ Suggested item</b>\n"
        "Title: <b>{title}</b>\n"
        "Brand: {brand}\n"
        "Category: {category}\n"
        "Quantity: {quantity}\n"
        "Restock required: {restock}\n"
        "Notes: {notes}"
    )
    btn_ai_accept: str = "✅ Use “{title}”"
    btn_ai_change: str = "✏️ Change title"
    ai_change_prompt: str = "Send the title you want to use instead."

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
    edit_category_prompt: str = (
        "Send the new category for <b>{name}</b> (currently “{value}”). Send - to clear it, "
        "/cancel to stop."
    )
    edit_quantity_prompt: str = (
        "Send the new quantity for <b>{name}</b> as a whole number (currently {value}). "
        "/cancel to stop."
    )
    edit_restock_prompt: str = (
        "Should <b>{name}</b> be restocked? Send yes or no (currently {value}). /cancel to stop."
    )
    edit_notes_prompt: str = (
        "Send the new notes for <b>{name}</b>. Send - to clear them, /cancel to stop.\n\n"
        "<i>Currently:</i> {value}"
    )
    bad_quantity: str = "Send a whole number, for example 3."
    bad_restock: str = "Send yes or no."
    updated: str = "✅ Updated <b>{name}</b>."
    inventory_unavailable: str = (
        "The inventory is not connected. Set TRILIUM_URL and TRILIUM_TOKEN, then restart."
    )
    stale_choice: str = "That question has expired. Start again with /add."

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