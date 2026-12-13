"""Diagnose what the bot sees in Trilium.

    python scripts/check_inventory.py

Prints the resolved Workshop/Inventory note, its child notes, and what /list
would show, so a missing row can be traced to the tree or to the bot.
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))  # noqa: E402

from dotenv import load_dotenv  # noqa: E402

from dotinventory.trilium import TriliumClient, TriliumConfig, TriliumInventory  # noqa: E402
from dotinventory.trilium.client import TriliumError  # noqa: E402


def main() -> int:
    load_dotenv(PROJECT / ".env")
    config = TriliumConfig.from_env()
    print(f"Trilium : {config.base_url}")
    print(f"Token   : {'set' if config.token else 'MISSING'}")
    print(f"Path    : {'/'.join(config.path_segments)}")
    if not config.configured:
        print("\nSet TRILIUM_URL and TRILIUM_TOKEN in .env first.")
        return 2

    client = TriliumClient(config)
    try:
        info = client.app_info()
    except TriliumError as exc:
        print(f"\nUnreachable: {exc}")
        return 1
    print(f"Server  : {info.get('appVersion')}")

    parent = "root"
    for segment in config.path_segments:
        matches = client.search(segment, ancestor_note_id=parent, depth="eq1", limit=50)
        exact = [note for note in matches if note.get("title") == segment]
        print(f"\n{segment!r} under {parent}: {len(matches)} match(es)")
        for note in matches:
            marker = "->" if any(note is hit for hit in exact) else "  "
            print(f"  {marker} {note.get('noteId')} {note.get('title')!r} ({note.get('type')})")
        if not exact:
            print("  not found; the bot would create it")
            return 1
        parent = exact[0]["noteId"]

    note = client.get_note(parent)
    children = note.get("childNoteIds") or []
    print(f"\nInventory: {note.get('title')!r} ({note.get('type')}), {len(children)} child note(s)")
    if note.get("type") == "search":
        print("This is a saved search: its rows are not child notes, so /list cannot see them.")
        return 1

    for child_id in children:
        try:
            child = client.get_note(child_id)
        except TriliumError as exc:
            print(f"  ! {child_id}: {exc}")
            continue
        labels = child.get("attributes") or []
        brand = next((a.get("value") for a in labels if a.get("name") == "brand"), "")
        print(
            f"  {child_id} {child.get('title')!r} brand={brand!r} "
            f"deleted={bool(child.get('isDeleted'))}"
        )

    items = TriliumInventory(client).list_items()
    print(f"\n/list would show {len(items)} item(s):")
    for item in items:
        print(f"  - {item.label}")

    missing = set(children) - {item.note_id for item in items}
    if missing:
        print(f"\nNOT LISTED: {sorted(missing)}")
        return 1
    print("\nEvery child note is listed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())