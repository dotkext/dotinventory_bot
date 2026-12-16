# dotInventory

Telegram bot **@dotinventory_bot** for a small inventory of things, where every
item photo has its background removed locally. Items live in
[Trilium](https://triliumnotes.org) under `Workshop/Inventory`.

Send a photo and choose: store it as a new inventory item, or just get a
transparent PNG back. `/add` can ask an OpenAI-compatible AI (OpenAI, DeepSeek)
to suggest the item's details first, `/list` browses the inventory, `/details`
shows one item with its picture, and `/edit` changes its title, brand,
category, quantity, restock flag or notes.

## What it does

- **Background removal** with the `withoutbg` open-weights ONNX model, on the
  bot's own machine. No API key, no per-image cost, no upload to a third party.
- **Inventory in Trilium** through its ETAPI. Each item is a child note of the
  inventory note, so the existing table view keeps working: the note title is
  the `Title` column and a `brand` label is the `brand` column.
- **Transparent cutouts** stored as image attachments on the item note and
  embedded in its content.
- **Optional AI suggestions from the photo** via any OpenAI-compatible vision
  chat completions endpoint (`AI_BASE_URL`, `AI_API_KEY`, `AI_MODEL`). The
  background is removed first, then the cutout is sent to the model, which
  proposes title, brand, category, quantity, restock flag and notes for
  approval before anything is saved.
- **Commands** with inline keyboards, not a wall of text.

## Commands

| Command | What happens |
| --- | --- |
| *(send a photo)* | Asks whether to add it as a new item or just remove the background; the cutout comes back as a preview and a transparent PNG, nothing is stored unless you add it |
| `/add` | With AI configured, asks whether AI should suggest the details. On yes it asks for a photo, removes the background, sends the cutout to the AI and shows the suggested title to accept or change. Then asks for the name (if not accepted) and the brand (if AI did not supply one). The cutout is stored with the item |
| `/list` | Paged list of items; tap one for details and the photo |
| `/details [name]` | Details for one item, including category, quantity and restock flag; without a name it shows the picker |
| `/edit [name]` | Menu to change the title, brand, category, quantity, restock flag or notes; the current value is shown |
| `/delete [name]` | Picks an item, asks for confirmation, then moves it to Trilium's trash |
| `/skip` | In the add flow: skip the brand, or store the item without a photo |
| `/cancel` | Abandon whatever the bot is asking for |

Items are added with `inventoryItem`, `brand`, `category`, `quantity` and
`isRestockRequired` (`true`/`false`) labels, so a Trilium table collection on
the inventory note can render them as columns.

### AI suggestions

Set `AI_API_KEY` (and `AI_BASE_URL` / `AI_MODEL`) to enable the optional AI step
in `/add`. The endpoint must accept image input in OpenAI's vision format
(`image_url` with a base64 data URL); `gpt-4o-mini` and other vision models do.

The AI reads the **cutout**, not the raw photo: the bot removes the background
first (same model as everything else), flattens the transparent PNG onto white
as a JPEG of at most 1024 px, sends it with a request for a JSON object and
shows the suggestion with **Use "<title>"** and **Change title** buttons.
Accepting fills title, brand, category, quantity, restock flag and notes;
changing the title keeps the other suggested fields. The cutout already made is
kept as the item's photo either way.

If you skip the photo, or the AI request fails (wrong key, text-only model,
network), the bot says why and continues with the manual name prompt; the
incoming-photo "Add as new item" button reuses that photo, so accepting a
suggestion there creates the item straight away. With `AI_API_KEY` empty the AI
question is skipped entirely.

DeepSeek note: `deepseek-chat` is text-only; pointing `AI_BASE_URL` at DeepSeek
with that model returns an error and the bot falls back to the manual flow. Use
a vision-capable model (OpenAI or another compatible provider) for AI
suggestions from photos.

On startup the bot publishes its command list to Telegram, so typing `/` lists
them; `/help` adds buttons for Add, List, Details, Edit and Delete.

## Architecture

Three layers, each usable on its own:

```
dotinventory/            imaging core: model, encoding, previews. No Telegram.
dotinventory/ai.py       OpenAI-compatible client for item suggestions
dotinventory/inventory.py  item model + the InventoryService contract
dotinventory/trilium/    ETAPI client and the Trilium inventory
dotinventory/telegram/   commands, flows, keyboards. No Trilium.
run_bot.py               wiring: env -> model + inventory + AI + bot
```

The Telegram layer talks to two protocols (`dotinventory.ports.ImageProcessor`
and `dotinventory.inventory.InventoryService`), so either side can be swapped:
another storage backend, another background remover, or no model at all in
tests.

### Use the cutout in any Python project

```python
from dotinventory import BackgroundRemover

remover = BackgroundRemover()
remover.warmup()                       # downloads the weights once
result = remover.process(open("photo.jpg", "rb").read())
open("cutout.png", "wb").write(result.data)
print(result.width, result.height, result.subject_ratio)
```

### Mount the flows into an existing python-telegram-bot app

```python
from telegram.ext import ApplicationBuilder
from dotinventory import BackgroundRemover
from dotinventory.telegram import BotOptions, register_handlers
from dotinventory.trilium import build_inventory

inventory = build_inventory()          # None when Trilium is not configured
app = ApplicationBuilder().token("...").build()
register_handlers(
    app,
    BackgroundRemover(),
    inventory,
    BotOptions(group=-1, start_command=None, help_command=None),
)
```

`start_command=None` (and the other command names) avoids clashing with the
host bot; `group=-1` runs these handlers before the host's own ones.

## Setup

### 1. Trilium

1. In Trilium, open **Options → ETAPI → Create new token** and copy it.
2. Make sure the note tree has `Workshop` with an `Inventory` child. It is
   created automatically on first use, as a table collection, if missing.
   The table shows the **Title** and **brand** columns.
3. For a self-signed certificate set `TRILIUM_VERIFY_TLS=0`.

The bot talks to `{TRILIUM_URL}/etapi`; check it with:

```bash
curl -s "$TRILIUM_URL/etapi/app-info" -H "Authorization: $TRILIUM_TOKEN"
```

### 2. Telegram

Talk to [@BotFather](https://t.me/BotFather), create the bot named
`dotInventory` with username `dotinventory_bot`, and copy the token.

### 3. Run locally

```powershell
cd F:\Workspace\python\bg-remover-bot
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
notepad .env          # TELEGRAM_BOT_TOKEN and TRILIUM_TOKEN
.\.venv\Scripts\python.exe run_bot.py
```

The first start loads the ~430 MB model (cached in `HF_HOME`), then logs
`Bot @dotinventory_bot is up.` Send `/start`.

To check the imaging side without Telegram:

```powershell
.\.venv\Scripts\python.exe run_bot.py --selftest
.\.venv\Scripts\python.exe run_bot.py --selftest .\photo.jpg
```

## Docker

The published image is public: `ghcr.io/dotkext/dotinventory_bot`. The
default `docker-compose.yml` reads its settings from the **environment**, and
keeps the model in a named volume:

```powershell
$env:TELEGRAM_BOT_TOKEN = "..."
$env:TRILIUM_TOKEN = "..."
docker compose pull
docker compose up -d
docker compose logs -f
```

The bot joins an existing Docker network named `trilium`, where Trilium is
reachable as `http://trilium:8080` (change it with `TRILIUM_HOST` /
`TRILIUM_PORT`). The Trilium stack owns and creates that network:

```yaml
services:
  trilium:
    networks: [trilium]
networks:
  trilium:
    name: trilium
```

If the bot stack starts on a machine where the network does not exist yet:

```bash
docker network create trilium
```

A Trilium container that predates the network can be attached without a
restart: `docker network connect trilium <trilium-container>`.

A Trilium running on the host still works: set
`TRILIUM_HOST=host.docker.internal`.

`.env` is only a development shortcut; point Compose at it explicitly:

```bash
docker compose --env-file .env up -d --build
```

Build from this checkout instead:

```bash
docker compose up -d --build
```

To bake the model into the image (instant first start, +430 MB):

```bash
docker build --build-arg PREFETCH_MODEL=1 -t dotinventory-bot .
```

The container runs as an unprivileged user, and the cache lives on
`/data/huggingface`.

## Branches and deployment

- **`development`** — default branch, where work lands. Every push runs
  `.github/workflows/ci.yml`: install, compile, `ruff`, unit tests.
- **`production`** — deployment branch. Every push runs the tests, then builds
  the image and pushes `ghcr.io/dotkext/dotinventory_bot` with the tags
  `latest`, `production`, `sha-<short>` (and semver tags for `v*` tags).
- Manual runs: **Actions → Publish image → Run workflow**.

Promote a release:

```bash
git checkout production
git merge --ff-only development
git push origin production
```

The image is public, so servers and CI can pull it without logging in.

## Configuration

Local runs read `.env` (via python-dotenv) or the environment; the Docker
Compose file passes the environment through, so production never needs a file.

| Variable | Default | Meaning |
| --- | --- | --- |
| `TELEGRAM_BOT_TOKEN` | – | BotFather token (required) |
| `TRILIUM_URL` | `http://localhost:8080` | Trilium base URL for local runs |
| `TRILIUM_HOST` / `TRILIUM_PORT` | `trilium` / `8080` | Trilium address inside Docker |
| `TRILIUM_TOKEN` | – | ETAPI token from Options → ETAPI |
| `TRILIUM_INVENTORY_PATH` | `Workshop/Inventory` | Where items live; created if missing |
| `TRILIUM_INVENTORY_NOTE_ID` | – | Pin the inventory note and skip path lookup |
| `TRILIUM_PUBLIC_URL` | `TRILIUM_URL` | Browser-facing URL for the "Open in Trilium" button |
| `TRILIUM_VERIFY_TLS` | `1` | `0` for self-signed certificates |
| `TRILIUM_TIMEOUT_S` | `20` | ETAPI timeout |
| `AI_BASE_URL` | `https://api.openai.com/v1` | OpenAI-compatible endpoint; DeepSeek uses `https://api.deepseek.com` |
| `AI_API_KEY` | empty | Key for that endpoint; empty disables the AI step |
| `AI_MODEL` | `gpt-4o-mini` | Model name, e.g. `deepseek-chat` |
| `AI_TIMEOUT_S` | `30` | AI request timeout |
| `ALLOWED_USER_IDS` | empty | Comma-separated ids; empty means anyone |
| `MAX_CONCURRENT` | `2` | Images processed in parallel |
| `MAX_INPUT_MB` | `20` | Upload cap (Telegram bots cannot fetch more) |
| `MAX_SIDE` | `4096` | Longest side fed to the model |
| `MAX_OUTPUT_MB` | `49` | Cap for a returned file |
| `MODEL_IDLE_S` | `120` | Unload the model after this long without images; `0` keeps it |
| `MODEL_MIN_LIFETIME_S` | `30` | Never unload sooner than this after loading |
| `MODEL_EAGER` | `0` | Load at startup instead of with the first image |
| `MODEL_LOW_MEMORY` | `1` | Disable ONNX Runtime's CPU arena |
| `SEND_PREVIEW` | `1` | Also send a flattened preview |
| `INFER_TIMEOUT_S` | `180` | Give up on one image after this |
| `ASK_BRAND` | `1` | Ask for a brand during `/add` |
| `PAGE_SIZE` | `12` | Items per `/list` page |
| `REGISTER_COMMANDS` | `1` | Publish the command list to Telegram's slash menu |
| `LOG_LEVEL` | `INFO` | Logging level |
| `ONNX_PROVIDERS` | – | e.g. `CUDAExecutionProvider` |
| `WITHOUTBG_MODEL_PATH` | – | Use a local ONNX file |

## Tests

```bash
python -m unittest discover -s tests -t . -v   # everything except the model
RUN_MODEL_TESTS=1 python -m unittest tests.test_pipeline -v
ruff check .
```

The suite runs the Telegram flows against a fake Bot API, an in-memory
inventory and a stub processor, so it needs no token, no model and no network.
`tests/test_pipeline.py` is the only test that loads the real weights, and it is
skipped unless `RUN_MODEL_TESTS=1`.

## Troubleshooting

- **`/list` misses rows** — run `python scripts/check_inventory.py`. It prints the
  resolved `Workshop/Inventory` note, every child note and what `/list` would
  show. Rows in a saved-search note are not child notes and cannot be listed.
- **Is the container on the current build?** The startup log line ends with the
  version and short commit, for example
  `dotInventory 0.1.0 (595f883) starting: ...`. Update with
  `docker compose pull && docker compose up -d`.
- **`HTTP 401` from Trilium** — the ETAPI token is wrong or expired
  (`TRILIUM_TOKEN`).
- **`Could not reach Trilium`** — wrong URL or network; inside Docker the
  default is `http://trilium:8080`, from the host it is
  `http://localhost:5007`.

## Memory

The routed model is large: about 1.5 GB resident while loaded, on a bot that
idles at 60 MB. So the model is loaded with the first image and released after
`MODEL_IDLE_S` seconds without work (120 by default), keeping bursts warm but
giving the server its memory back. `MODEL_EAGER=1` loads at startup instead.

ONNX Runtime's CPU arena is disabled by default (`MODEL_LOW_MEMORY=1`). With it
on, the process kept 4–7 GB after a single photo; with it off the peak stays at
the model's own footprint, with no measurable slowdown. On Linux the unload also
calls `malloc_trim`, so the RSS really drops rather than just looking free.

## Notes and limits

- Telegram strips transparency from photos, so cutouts are sent as documents;
  the preview exists only so you can see the result inline.
- `/list` reads the inventory note's child notes, so rows added by hand in
  Trilium appear without any extra label. The bot still tags what it creates
  with `inventoryItem`, and `brand` fills the brand column.
- The model works at 448×448 internally; the mask is upscaled to the original
  size, so very large photos gain sharpness, not detail. Edges of hair and fur
  are the weak spot of the open model.
- One background-removal process handles `MAX_CONCURRENT` images; each one is
  CPU-bound for a few seconds.