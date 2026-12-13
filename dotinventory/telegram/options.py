"""Bot behaviour, separate from imaging and storage."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from ..env import env_bool, env_float, env_ids, env_int, env_str
from ..images import PREVIEW_MAX_SIDE
from ..types import ProcessedImage
from .texts import Texts, default_caption


@dataclass(frozen=True)
class BotOptions:
    """Everything the Telegram layer needs, without touching the model."""

    max_concurrent: int = 2
    max_input_mb: float = 20.0
    send_preview: bool = True
    timeout_s: float = 180.0
    allowed_users: frozenset[int] = frozenset()

    group: int = 0
    """Handler group. Use ``-1`` to run before a host bot's own handlers."""

    start_command: str | None = "start"
    help_command: str | None = "help"
    add_command: str | None = "add"
    list_command: str | None = "list"
    details_command: str | None = "details"
    edit_command: str | None = "edit"
    delete_command: str | None = "delete"
    cancel_command: str | None = "cancel"
    skip_command: str | None = "skip"

    brand_prompt: bool = True
    page_size: int = 12
    register_commands: bool = True
    """Publish the command list to Telegram so it shows in the slash menu."""

    filename_template: str = "{stem}-no-bg.{ext}"
    preview_max_side: int = PREVIEW_MAX_SIDE
    install_error_handler: bool = False

    texts: Texts = field(default_factory=Texts)
    caption: Callable[[ProcessedImage], str] = default_caption

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> BotOptions:
        env = os.environ if env is None else env
        return cls(
            max_concurrent=env_int(env, "MAX_CONCURRENT", 2, minimum=1),
            max_input_mb=env_float(env, "MAX_INPUT_MB", 20.0, minimum=1.0),
            send_preview=env_bool(env, "SEND_PREVIEW", True),
            timeout_s=env_float(env, "INFER_TIMEOUT_S", 180.0, minimum=5.0),
            allowed_users=env_ids(env, "ALLOWED_USER_IDS"),
            brand_prompt=env_bool(env, "ASK_BRAND", True),
            page_size=env_int(env, "PAGE_SIZE", 12, minimum=1),
            register_commands=env_bool(env, "REGISTER_COMMANDS", True),
            start_command=env_str(env, "START_COMMAND", "start") or None,
            help_command=env_str(env, "HELP_COMMAND", "help") or None,
            add_command=env_str(env, "ADD_COMMAND", "add") or None,
            list_command=env_str(env, "LIST_COMMAND", "list") or None,
            details_command=env_str(env, "DETAILS_COMMAND", "details") or None,
            edit_command=env_str(env, "EDIT_COMMAND", "edit") or None,
            delete_command=env_str(env, "DELETE_COMMAND", "delete") or None,
            cancel_command=env_str(env, "CANCEL_COMMAND", "cancel") or None,
            skip_command=env_str(env, "SKIP_COMMAND", "skip") or None,
        )

    def with_error_handler(self) -> BotOptions:
        return self if self.install_error_handler else replace(self, install_error_handler=True)