"""dotInventory — Telegram bot for an inventory with transparent photos."""

from __future__ import annotations

import argparse
import io
import logging
import os
import sys
from pathlib import Path

from PIL import Image, ImageDraw
from telegram import Update

from dotinventory import BackgroundRemover, RemoverConfig, __version__
from dotinventory.ai import AiClient, AiConfig
from dotinventory.lifecycle import LifecycleConfig, ModelLifecycle
from dotinventory.telegram import BOT_NAME, BotOptions, build_application
from dotinventory.trilium import build_inventory

try:
    from dotenv import load_dotenv
except ImportError:  # python-dotenv is optional
    load_dotenv = None  # type: ignore[assignment]

LOG = logging.getLogger("dotinventory")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=f"{BOT_NAME} Telegram bot")
    parser.add_argument(
        "--selftest",
        nargs="?",
        const="",
        metavar="IMAGE",
        help="process one image locally (a generated one if omitted) and exit",
    )
    parser.add_argument("--log-level", default=os.environ.get("LOG_LEVEL", "INFO"))
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)

    if load_dotenv is not None:
        load_dotenv(Path(__file__).with_name(".env"))

    if args.selftest is not None:
        return _selftest(args.selftest or None)

    token = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if not token:
        LOG.error(
            "TELEGRAM_BOT_TOKEN is not set. Create a bot with @BotFather and put the "
            "token in .env or the environment."
        )
        return 2

    options = BotOptions.from_env()
    lifecycle_config = LifecycleConfig.from_env()
    remover = ModelLifecycle(
        lambda: BackgroundRemover(RemoverConfig.from_env()), lifecycle_config
    )
    inventory = build_inventory(brand_field="brand")
    if inventory is None:
        LOG.warning("Trilium is not configured; /add, /list, /details and /edit are disabled.")

    ai_config = AiConfig.from_env()
    advisor = AiClient(ai_config) if ai_config.configured else None

    build = (os.environ.get("DOTINVENTORY_BUILD") or "dev")[:7]
    LOG.info(
        "%s %s (%s) starting: concurrency=%d max_input=%gMB preview=%s "
        "inventory=%s ai=%s model_idle=%gs eager=%s",
        BOT_NAME,
        __version__,
        build,
        options.max_concurrent,
        options.max_input_mb,
        options.send_preview,
        "trilium" if inventory is not None else "none",
        f"{ai_config.model} @ {ai_config.base_url}" if advisor else "off",
        lifecycle_config.idle_s,
        lifecycle_config.eager,
    )
    app = build_application(token, remover, inventory, options, advisor=advisor)
    app.run_polling(allowed_updates=Update.ALL_TYPES)
    return 0


def _selftest(image_path: str | None) -> int:
    """Run the imaging pipeline without Telegram, to prove the setup works."""
    if image_path:
        payload = Path(image_path).read_bytes()
        label = Path(image_path).name
    else:
        canvas = Image.new("RGB", (1024, 768), (238, 240, 246))
        draw = ImageDraw.Draw(canvas)
        draw.ellipse((330, 170, 700, 540), fill=(220, 92, 60))
        draw.rectangle((470, 500, 560, 700), fill=(60, 92, 160))
        buffer = io.BytesIO()
        canvas.save(buffer, format="JPEG", quality=92)
        payload = buffer.getvalue()
        label = "synthetic test image"

    remover = BackgroundRemover(RemoverConfig.from_env())
    remover.warmup()
    result = remover.process(payload)

    target = Path(__file__).with_name(f"selftest-out.{result.extension}")
    target.write_bytes(result.data)

    with Image.open(target) as out:
        alpha = out.getchannel("A")
        corners = [
            alpha.getpixel(point)
            for point in ((0, 0), (out.width - 1, 0), (0, out.height - 1))
        ]
        low, high = alpha.getextrema()

    print(f"input        : {label}")
    print(f"output       : {target}  ({len(result.data) / 1024:.0f} KB)")
    print(f"size         : {result.width}x{result.height}")
    print(f"alpha range  : {low}-{high}")
    print(f"corner alpha : {corners}")
    print(f"subject      : {(result.subject_ratio or 0) * 100:.1f}%")
    print(f"elapsed      : {result.elapsed_s:.2f} s")

    if high < 128:
        print("FAIL: the model kept nothing (alpha never above 50%).")
        return 1
    if all(value > 32 for value in corners):
        print("WARN: corners are opaque; the background may not be fully removed.")
    else:
        print("OK: transparent corners, opaque subject.")
    return 0


if __name__ == "__main__":
    sys.exit(main())