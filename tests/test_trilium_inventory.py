import unittest

from dotinventory.inventory import DuplicateItem, ItemNotFound
from dotinventory.trilium import TriliumInventory, parse_added, parse_notes, render_content
from tests.fakes import FakeTriliumClient, TriliumError, cutout_png


class PathTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeTriliumClient()
        self.inventory = TriliumInventory(self.client)

    def test_creates_workshop_then_inventory_then_item(self):
        self.inventory.create_item("Drill")

        workshop = self.client.notes[self.client.children["root"][0]]
        self.assertEqual(workshop["title"], "Workshop")

        inventory_id = self.client.children[workshop["noteId"]][0]
        inventory = self.client.notes[inventory_id]
        self.assertEqual(inventory["title"], "Inventory")
        self.assertIn(
            ("viewType", "table"),
            [(a["name"], a["value"]) for a in self.client.attributes[inventory_id]],
        )

        item_id = self.client.children[inventory_id][0]
        self.assertEqual(self.client.notes[item_id]["title"], "Drill")

    def test_existing_path_is_reused(self):
        workshop = self.client.create_note("root", "Workshop")["noteId"]
        self.client.create_note(workshop, "Inventory")

        self.inventory.create_item("Drill")

        self.assertEqual(len(self.client.children["root"]), 1)
        self.assertEqual(len(self.client.children[workshop]), 1)

    def test_pinned_note_id_skips_lookup(self):
        inventory_id = self.client.create_note("root", "Elsewhere")["noteId"]
        inventory = TriliumInventory(self.client, root_note_id=inventory_id)
        inventory.create_item("Drill")
        self.assertEqual(len(self.client.children[inventory_id]), 1)


class ItemTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeTriliumClient()
        self.inventory = TriliumInventory(self.client)

    def test_round_trip_with_brand_notes_and_image(self):
        image = cutout_png()
        created = self.inventory.create_item(
            "Cordless drill", brand="Makita", notes="Two batteries\nCase included", image=image
        )

        self.assertIn(
            ("brand", "Makita"),
            [(a["name"], a["value"]) for a in self.client.attributes[created.note_id]],
        )
        self.assertEqual(created.brand, "Makita")
        self.assertEqual(created.notes, "Two batteries\nCase included")
        self.assertIsNotNone(created.image)
        self.assertEqual(created.image.role if hasattr(created.image, "role") else "image", "image")
        self.assertEqual(self.inventory.image_bytes(created), image)

        fetched = self.inventory.get_item(created.note_id)
        self.assertEqual(fetched.name, "Cordless drill")
        self.assertEqual(fetched.brand, "Makita")
        self.assertTrue(fetched.added)

    def test_list_is_sorted_and_find_matches_brand(self):
        self.inventory.create_item("Zebra brush", brand="Acme")
        self.inventory.create_item("Drill", brand="Makita")

        self.assertEqual(
            [item.name for item in self.inventory.list_items()], ["Drill", "Zebra brush"]
        )
        self.assertEqual([item.name for item in self.inventory.find_items("makita")], ["Drill"])

    def test_duplicate_names_are_refused_case_insensitively(self):
        self.inventory.create_item("Drill")
        with self.assertRaises(DuplicateItem):
            self.inventory.create_item("drill")

    def test_update_keeps_the_added_date(self):
        item = self.inventory.create_item("Drill", notes="old")
        before = parse_added(self.client.contents[item.note_id])

        updated = self.inventory.update_item(
            item.note_id, name="Rotary drill", brand="Bosch", notes="new"
        )

        self.assertEqual(updated.name, "Rotary drill")
        self.assertEqual(updated.brand, "Bosch")
        self.assertEqual(updated.notes, "new")
        self.assertEqual(parse_added(self.client.contents[item.note_id]), before)

    def test_image_is_embedded_in_the_note_content(self):
        created = self.inventory.create_item("Drill", image=cutout_png())

        content = self.client.contents[created.note_id]
        self.assertIn("api/attachments/", content)
        self.assertIn(created.image.attachment_id, content)
        self.assertIn("<figure", content)

    def test_a_failed_attachment_does_not_leave_a_half_made_item(self):
        class Broken(FakeTriliumClient):
            def set_note_content(self, note_id, content):
                raise TriliumError("boom")

        inventory = TriliumInventory(Broken())
        with self.assertRaises(TriliumError):
            inventory.create_item("Drill", image=cutout_png())
        self.assertEqual(inventory.list_items(), [])

    def test_editing_notes_keeps_the_image(self):
        created = self.inventory.create_item("Drill", image=cutout_png())
        self.inventory.update_item(created.note_id, notes="new notes")

        content = self.client.contents[created.note_id]
        self.assertIn("api/attachments/", content)
        self.assertIn("new notes", content)

    def test_category_quantity_and_restock_are_labels(self):
        created = self.inventory.create_item(
            "Drill", brand="Makita", category="Power tools", quantity=3, is_restock_required=True
        )
        self.assertEqual(created.category, "Power tools")
        self.assertEqual(created.quantity, 3)
        self.assertTrue(created.is_restock_required)

        labels = {a["name"]: a["value"] for a in self.client.attributes[created.note_id]}
        self.assertEqual(labels["category"], "Power tools")
        self.assertEqual(labels["quantity"], "3")
        self.assertEqual(labels["isRestockRequired"], "true")

        updated = self.inventory.update_item(
            created.note_id, category="Bits", quantity=0, is_restock_required=False
        )
        self.assertEqual(updated.category, "Bits")
        self.assertEqual(updated.quantity, 0)
        self.assertFalse(updated.is_restock_required)
        labels = {a["name"]: a["value"] for a in self.client.attributes[created.note_id]}
        self.assertEqual(labels["category"], "Bits")
        self.assertEqual(labels["quantity"], "0")
        self.assertEqual(labels["isRestockRequired"], "false")

    def test_lists_rows_added_by_hand(self):
        self.inventory.create_item("Drill")
        inventory_id = self.inventory._root()
        self.client.create_note(inventory_id, "Saw")

        self.assertEqual([item.name for item in self.inventory.list_items()], ["Drill", "Saw"])

    def test_delete_removes_the_item(self):
        item = self.inventory.create_item("Drill")
        self.inventory.delete_item(item.note_id)

        self.assertEqual(self.inventory.list_items(), [])
        with self.assertRaises(ItemNotFound):
            self.inventory.get_item(item.note_id)

    def test_missing_item_raises(self):
        with self.assertRaises(ItemNotFound):
            self.inventory.get_item("nope")

    def test_notes_are_escaped_and_parsed_back(self):
        content = render_content("2026-01-02 03:04", "a <b>tag</b> & more\nsecond line")
        self.assertIn("&lt;b&gt;", content)
        self.assertEqual(parse_notes(content), "a <b>tag</b> & more\nsecond line")
        self.assertEqual(parse_added(content), "2026-01-02 03:04")


if __name__ == "__main__":
    unittest.main()