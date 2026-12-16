import unittest
from types import SimpleNamespace

from telegram import BotCommand, File
from telegram.ext import ApplicationBuilder

from dotinventory.ai import AiError
from dotinventory.telegram import BotOptions, command_menu, register_handlers
from dotinventory.telegram.app import _sync_commands
from dotinventory.trilium import TriliumError
from tests.fakes import (
    FakeAdvisor,
    FakeBot,
    FakeInventory,
    StubProcessor,
    callback_update,
    context_for,
    cutout_png,
    handler_for,
    photo_update,
    text_update,
)

DOWNLOAD = {"data": b"fake-upload"}


async def _fake_download(self, *args, **kwargs):
    return bytearray(DOWNLOAD["data"])


class FlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = FakeBot()
        self.app = ApplicationBuilder().token("123:TEST").build()
        self.app.bot = self.bot  # type: ignore[assignment]
        self.processor = StubProcessor()
        self.inventory = FakeInventory()
        register_handlers(self.app, self.processor, self.inventory, BotOptions())
        self._original_download = File.download_as_bytearray
        File.download_as_bytearray = _fake_download  # type: ignore[assignment]

    async def asyncTearDown(self):
        File.download_as_bytearray = self._original_download  # type: ignore[assignment]

    async def send(self, update):
        handler = handler_for(self.app, update)
        context = context_for(self.app, update)
        await handler.callback(update, context)

    def register(self, advisor=None) -> None:
        self.bot = FakeBot()
        self.app = ApplicationBuilder().token("123:TEST").build()
        self.app.bot = self.bot  # type: ignore[assignment]
        self.processor = StubProcessor()
        self.inventory = FakeInventory()
        self.advisor = advisor
        register_handlers(self.app, self.processor, self.inventory, BotOptions(), advisor=advisor)

    async def test_bare_photo_asks_then_cuts_out(self):
        await self.send(photo_update(self.bot))

        buttons = self.bot.last_message["reply_markup"].inline_keyboard[0]
        self.assertTrue(buttons[0].callback_data.endswith(":add"))
        self.assertTrue(buttons[1].callback_data.endswith(":cut"))
        self.assertEqual(self.processor.calls, 0, "nothing runs before the user chooses")

        await self.send(callback_update(self.bot, buttons[1].callback_data))

        self.assertEqual(self.processor.calls, 1)
        document = self.bot.documents[-1]
        self.assertEqual(document["filename"], "photo-no-bg.png")
        self.assertEqual(document["data"], cutout_png())
        self.assertTrue(self.bot.photos, "a preview should be sent")
        self.assertTrue(self.bot.deleted, "the status message should be cleaned up")

    async def test_photo_choice_add_stores_that_photo(self):
        await self.send(photo_update(self.bot))
        add_data = self.bot.last_message["reply_markup"].inline_keyboard[0][0].callback_data
        await self.send(callback_update(self.bot, add_data))

        self.assertIn("called", self.bot.last_message["text"])
        await self.send(text_update(self.bot, "Cordless drill"))
        self.assertIn("brand", self.bot.last_message["text"])
        self.assertEqual(self.processor.calls, 1, "the photo from the chat is reused")
        await self.send(text_update(self.bot, "Makita"))

        item = self.inventory.list_items()[0]
        self.assertEqual(item.name, "Cordless drill")
        self.assertEqual(item.brand, "Makita")
        self.assertIsNotNone(item.image)

    async def test_ai_flow_analyses_the_cutout_and_accepts_the_suggestion(self):
        self.register(FakeAdvisor())
        await self.send(text_update(self.bot, "/add"))
        self.assertIn("AI", self.bot.last_message["text"])

        await self.send(callback_update(self.bot, "inv:aichoice:yes"))
        self.assertIn("photo", self.bot.last_message["text"].lower())
        self.assertEqual(len(self.advisor.images), 0, "the AI must not run before the photo")

        await self.send(photo_update(self.bot))
        self.assertEqual(self.processor.calls, 1, "the background is removed first")
        self.assertEqual(self.advisor.mimes, ["image/jpeg"])
        self.assertTrue(self.advisor.images[0].startswith(b"\xff\xd8"), "a JPEG reaches the AI")

        suggestion = self.bot.last_message
        self.assertIn("Cordless drill", suggestion["text"])
        self.assertIn("Power tools", suggestion["text"])

        await self.send(callback_update(self.bot, "inv:aiapply:accept"))

        items = self.inventory.list_items()
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item.name, "Cordless drill")
        self.assertEqual(item.brand, "Makita")
        self.assertEqual(item.category, "Power tools")
        self.assertEqual(item.quantity, 2)
        self.assertTrue(item.is_restock_required)
        self.assertEqual(item.notes, "18 V, two batteries")
        self.assertIsNotNone(item.image)

    async def test_ai_flow_change_title_keeps_image_and_other_fields(self):
        self.register(FakeAdvisor())
        await self.send(text_update(self.bot, "/add"))
        await self.send(callback_update(self.bot, "inv:aichoice:yes"))
        await self.send(photo_update(self.bot))
        await self.send(callback_update(self.bot, "inv:aiapply:change"))
        self.assertIn("title you want", self.bot.last_message["text"].lower())

        await self.send(text_update(self.bot, "My Bosch drill"))

        item = self.inventory.list_items()[0]
        self.assertEqual(item.name, "My Bosch drill")
        self.assertEqual(item.brand, "Makita")
        self.assertEqual(item.category, "Power tools")
        self.assertIsNotNone(item.image)

    async def test_ai_declined_goes_straight_to_the_name(self):
        self.register(FakeAdvisor())
        await self.send(text_update(self.bot, "/add"))
        await self.send(callback_update(self.bot, "inv:aichoice:no"))

        self.assertIn("called", self.bot.last_message["text"])
        self.assertEqual(self.advisor.images, [])

    async def test_ai_failure_falls_back_to_manual_name(self):
        self.register(FakeAdvisor(error=AiError("The AI service refused (HTTP 500)")))
        await self.send(text_update(self.bot, "/add"))
        await self.send(callback_update(self.bot, "inv:aichoice:yes"))
        await self.send(photo_update(self.bot))

        self.assertTrue(any("AI service refused" in edit["text"] for edit in self.bot.edits))
        self.assertIn("called", self.bot.last_message["text"])
        await self.send(text_update(self.bot, "Manual item"))
        self.assertIn("brand", self.bot.last_message["text"])
        await self.send(text_update(self.bot, "/skip"))

        item = self.inventory.list_items()[0]
        self.assertEqual(item.name, "Manual item")
        self.assertIsNotNone(item.image, "the cutout survives an AI failure")

    async def test_ai_without_a_photo_falls_back_to_manual(self):
        self.register(FakeAdvisor())
        await self.send(text_update(self.bot, "/add"))
        await self.send(callback_update(self.bot, "inv:aichoice:yes"))
        await self.send(text_update(self.bot, "/skip"))
        self.assertIn("called", self.bot.last_message["text"])

        await self.send(text_update(self.bot, "Ladder"))
        self.assertIn("brand", self.bot.last_message["text"])
        await self.send(text_update(self.bot, "/skip"))

        item = self.inventory.list_items()[0]
        self.assertEqual(item.name, "Ladder")
        self.assertIsNone(item.image)
        self.assertEqual(self.advisor.images, [])

    async def test_photo_choice_add_with_ai_uses_that_photo(self):
        self.register(FakeAdvisor())
        await self.send(photo_update(self.bot))
        add_data = self.bot.last_message["reply_markup"].inline_keyboard[0][0].callback_data
        await self.send(callback_update(self.bot, add_data))
        self.assertIn("AI", self.bot.last_message["text"])

        await self.send(callback_update(self.bot, "inv:aichoice:yes"))
        self.assertEqual(self.processor.calls, 1)
        self.assertEqual(len(self.advisor.images), 1)
        self.assertIn("Cordless drill", self.bot.last_message["text"])

        await self.send(callback_update(self.bot, "inv:aiapply:accept"))
        item = self.inventory.list_items()[0]
        self.assertEqual(item.name, "Cordless drill")
        self.assertEqual(item.brand, "Makita")
        self.assertIsNotNone(item.image)

    async def test_edit_updates_category_quantity_and_restock(self):
        item = self.inventory.seed("Drill")

        await self.send(callback_update(self.bot, f"inv:set:{item.note_id}:category"))
        await self.send(text_update(self.bot, "Drill bits"))
        self.assertEqual(self.inventory.get_item(item.note_id).category, "Drill bits")

        await self.send(callback_update(self.bot, f"inv:set:{item.note_id}:quantity"))
        await self.send(text_update(self.bot, "seven"))
        self.assertIn("whole number", self.bot.last_message["text"])
        await self.send(text_update(self.bot, "7"))
        self.assertEqual(self.inventory.get_item(item.note_id).quantity, 7)

        await self.send(callback_update(self.bot, f"inv:set:{item.note_id}:restock"))
        await self.send(text_update(self.bot, "yes"))
        self.assertTrue(self.inventory.get_item(item.note_id).is_restock_required)

    async def test_details_show_the_new_fields(self):
        self.inventory.seed(
            "Drill", "Makita", category="Power tools", quantity=3, is_restock_required=True
        )
        await self.send(text_update(self.bot, "/details Drill"))

        text = self.bot.last_message["text"]
        self.assertIn("Power tools", text)
        self.assertIn("Quantity: 3", text)
        self.assertIn("Restock required: yes", text)

    async def test_add_asks_for_name_then_photo_then_brand(self):
        await self.send(text_update(self.bot, "/add"))
        self.assertIn("called", self.bot.last_message["text"])

        await self.send(text_update(self.bot, "Cordless drill"))
        self.assertIn("photo", self.bot.last_message["text"])

        await self.send(photo_update(self.bot))
        self.assertIn("brand", self.bot.last_message["text"])

        await self.send(text_update(self.bot, "Makita"))

        items = self.inventory.list_items()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].name, "Cordless drill")
        self.assertEqual(items[0].brand, "Makita")
        self.assertIsNotNone(items[0].image)
        self.assertEqual(self.processor.calls, 1)

        details = self.bot.photos[-1]
        self.assertIn("Cordless drill", details["caption"])
        self.assertIn("Makita", details["caption"])

    async def test_skip_skips_photo_and_brand(self):
        await self.send(text_update(self.bot, "/add"))
        await self.send(text_update(self.bot, "Ladder"))
        await self.send(text_update(self.bot, "/skip"))
        self.assertIn("brand", self.bot.last_message["text"])
        await self.send(text_update(self.bot, "/skip"))

        item = self.inventory.list_items()[0]
        self.assertEqual(item.brand, "")
        self.assertIsNone(item.image)
        self.assertEqual(self.processor.calls, 0)

    async def test_duplicate_name_is_rejected_without_losing_the_flow(self):
        self.inventory.seed("Drill")
        await self.send(text_update(self.bot, "/add"))
        await self.send(text_update(self.bot, "drill"))

        self.assertIn("already", self.bot.last_message["text"])
        await self.send(text_update(self.bot, "Rotary drill"))
        self.assertIn("photo", self.bot.last_message["text"])

    async def test_list_then_tap_shows_details_with_the_photo(self):
        item = self.inventory.seed("Drill", "Makita", notes="18 V", image=cutout_png())
        await self.send(text_update(self.bot, "/list"))

        markup = self.bot.last_message["reply_markup"]
        self.assertEqual(markup.inline_keyboard[0][0].callback_data, f"inv:view:{item.note_id}")

        await self.send(callback_update(self.bot, f"inv:view:{item.note_id}"))

        self.assertTrue(self.bot.answers)
        caption = self.bot.photos[-1]["caption"]
        self.assertIn("Drill", caption)
        self.assertIn("Makita", caption)
        self.assertIn("18 V", caption)

    async def test_edit_menu_changes_the_brand(self):
        item = self.inventory.seed("Drill", "Makita")
        await self.send(text_update(self.bot, "/edit"))

        markup = self.bot.last_message["reply_markup"]
        self.assertEqual(markup.inline_keyboard[0][0].callback_data, f"inv:edit:{item.note_id}")

        await self.send(callback_update(self.bot, f"inv:edit:{item.note_id}"))
        rows = self.bot.last_message["reply_markup"].inline_keyboard
        callbacks = [button.callback_data for row in rows for button in row]
        self.assertIn(f"inv:del:{item.note_id}", callbacks, "the edit menu should offer delete")
        brand_button = next(
            button
            for row in rows
            for button in row
            if button.callback_data.endswith(":brand")
        )

        await self.send(callback_update(self.bot, brand_button.callback_data))
        self.assertIn("brand", self.bot.edits[-1]["text"].lower())

        await self.send(text_update(self.bot, "Bosch"))
        self.assertEqual(self.inventory.get_item(item.note_id).brand, "Bosch")
        self.assertTrue(any("Updated" in message["text"] for message in self.bot.messages))
        # The refreshed details follow the confirmation, brand included.
        self.assertTrue(any("Bosch" in message["text"] for message in self.bot.messages[1:]))

    async def test_help_shows_an_action_menu(self):
        await self.send(text_update(self.bot, "/help"))

        markup = self.bot.last_message["reply_markup"]
        callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]
        self.assertEqual(
            callbacks,
            [
                "inv:menu:add",
                "inv:menu:list",
                "inv:menu:details",
                "inv:menu:edit",
                "inv:menu:delete",
            ],
        )

    async def test_help_list_button_opens_the_picker(self):
        self.inventory.seed("Drill")
        await self.send(text_update(self.bot, "/help"))
        await self.send(callback_update(self.bot, "inv:menu:list"))
        self.assertIn("Inventory", self.bot.edits[-1]["text"])

    async def test_help_add_button_starts_the_flow(self):
        await self.send(text_update(self.bot, "/help"))
        await self.send(callback_update(self.bot, "inv:menu:add"))
        await self.send(text_update(self.bot, "Lamp"))
        self.assertIn("photo", self.bot.last_message["text"])

    async def test_prompts_are_deleted_once_answered(self):
        await self.send(text_update(self.bot, "/add"))
        name_prompt = self.bot.last_message["message_id"]

        await self.send(text_update(self.bot, "Drill"))
        self.assertIn(name_prompt, self.bot.deleted)
        photo_prompt = self.bot.last_message["message_id"]

        await self.send(photo_update(self.bot))
        self.assertIn(photo_prompt, self.bot.deleted)
        brand_prompt = self.bot.last_message["message_id"]

        await self.send(text_update(self.bot, "Makita"))
        self.assertIn(brand_prompt, self.bot.deleted)

    async def test_details_offer_a_trilium_link_after_edit(self):
        url = "http://trilium:8080/#root/note1"
        self.inventory.seed("Drill", "Makita", url=url)

        await self.send(text_update(self.bot, "/details Drill"))

        buttons = self.bot.last_message["reply_markup"].inline_keyboard[0]
        self.assertIn("Edit", buttons[0].text)
        self.assertEqual(buttons[1].url, url)

    async def test_delete_needs_a_confirmation(self):
        item = self.inventory.seed("Drill", "Makita")

        await self.send(text_update(self.bot, "/delete"))
        markup = self.bot.last_message["reply_markup"]
        self.assertEqual(markup.inline_keyboard[0][0].callback_data, f"inv:del:{item.note_id}")

        await self.send(callback_update(self.bot, f"inv:del:{item.note_id}"))
        self.assertIn("trash", self.bot.edits[-1]["text"])
        self.assertEqual(len(self.inventory.list_items()), 1, "nothing may be deleted yet")

        await self.send(callback_update(self.bot, f"inv:delyes:{item.note_id}"))
        self.assertEqual(self.inventory.list_items(), [])
        self.assertIn("Deleted", self.bot.edits[-1]["text"])

    async def test_details_command_accepts_a_name(self):
        item = self.inventory.seed("Drill", "Makita", image=cutout_png())
        await self.send(text_update(self.bot, "/details Drill"))

        self.assertIn("Drill", self.bot.photos[-1]["caption"])
        self.assertEqual(item.note_id, self.inventory.list_items()[0].note_id)

    async def test_a_pdf_is_politely_refused(self):
        document = {
            "file_id": "doc",
            "file_unique_id": "u",
            "file_name": "report.pdf",
            "mime_type": "application/pdf",
            "file_size": 100,
        }
        await self.send(photo_update(self.bot, document=document))

        self.assertIn("not an image", self.bot.last_message["text"])
        self.assertEqual(self.processor.calls, 0)


class UnreachableInventory(FakeInventory):
    def list_items(self):
        raise TriliumError("Could not reach Trilium at http://trilium:8080: Connection refused")


class FailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_unreachable_trilium_is_explained_in_chat(self):
        bot = FakeBot()
        app = ApplicationBuilder().token("123:TEST").build()
        app.bot = bot  # type: ignore[assignment]
        register_handlers(app, StubProcessor(), UnreachableInventory(), BotOptions())

        update = text_update(bot, "/list")
        handler = handler_for(app, update)
        await handler.callback(update, context_for(app, update))

        self.assertIn("Could not reach Trilium", bot.last_message["text"])


class _CommandBot:
    def __init__(self, current):
        self.current = list(current)
        self.set_calls = []

    async def get_my_commands(self):
        return [BotCommand(name, description) for name, description in self.current]

    async def set_my_commands(self, commands):
        self.set_calls.append([(item.command, item.description) for item in commands])


class CommandMenuTests(unittest.IsolatedAsyncioTestCase):
    async def test_menu_covers_every_enabled_command(self):
        names = [name for name, _ in command_menu(BotOptions())]
        self.assertEqual(
            names,
            ["start", "help", "add", "list", "details", "edit", "delete", "cancel", "skip"],
        )
        self.assertEqual(command_menu(BotOptions(edit_command=None))[5][0], "delete")

    async def test_menu_is_sent_when_it_differs(self):
        bot = _CommandBot([])
        await _sync_commands(SimpleNamespace(bot=bot), BotOptions())

        self.assertEqual(len(bot.set_calls), 1)
        self.assertEqual(bot.set_calls[0][0], ("start", "Start the bot"))

    async def test_menu_is_left_alone_when_identical(self):
        bot = _CommandBot(command_menu(BotOptions()))
        await _sync_commands(SimpleNamespace(bot=bot), BotOptions())

        self.assertEqual(bot.set_calls, [])

    async def test_registration_can_be_disabled(self):
        bot = _CommandBot([])
        await _sync_commands(SimpleNamespace(bot=bot), BotOptions(register_commands=False))

        self.assertEqual(bot.set_calls, [])


class AccessTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_allowed_users_are_served(self):
        bot = FakeBot()
        app = ApplicationBuilder().token("123:TEST").build()
        app.bot = bot  # type: ignore[assignment]
        register_handlers(app, StubProcessor(), FakeInventory(), BotOptions(allowed_users={1}))

        update = text_update(bot, "/list", user_id=42)
        handler = handler_for(app, update)
        await handler.callback(update, context_for(app, update))

        self.assertIn("private", bot.last_message["text"])


if __name__ == "__main__":
    unittest.main()