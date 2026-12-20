"""Yeosang's Magic Cabinet — Collection Management.

Revised collection browser:
- Six collections per page.
- Natural numeric collection ordering.
- EVENT collections are visible only in the Event category.
- Collection covers are automatically stored in the existing Supabase bucket.
- Existing Discord-hosted cover URLs remain readable when still valid.
- Image downloads and database reads run outside the event loop.
- Image and rendered-board caches reduce repeated work.
"""

import asyncio
import io
import json
import math
import os
import re
import threading
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlparse

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands
from PIL import Image, ImageDraw, ImageOps

from magic_cabinet.database import get_connection


# ============================================================
# CONFIGURATION
# ============================================================

EMBED_COLOR = 0x4E0017
OWNER_ID = 986907099617452032

PAGE_SIZE = 6
CARD_WIDTH = 832
CARD_HEIGHT = 1247
GALLERY_BG = "#FFFFFF"

VAULTS = ("BB", "GG", "BG", "EVENT")
VAULT_ORDER = {"BB": 0, "GG": 1, "BG": 2, "EVENT": 3}

BUCKET_NAME = "magic-cabinet-cards"
MAX_COVER_SIZE = 10 * 1024 * 1024
IMAGE_TIMEOUT = aiohttp.ClientTimeout(total=12, connect=5, sock_read=8)

HEADER_URL = (
    "https://raw.githubusercontent.com/shibu246800/"
    "Yeosang-s-magic-cabinet-/refs/heads/main/"
    "magic_cabinet/cogs/profile/"
    "file_000000006fac82118a28420896fd99f0.png"
)
FOOTER_URL = (
    "https://raw.githubusercontent.com/shibu246800/"
    "Yeosang-s-magic-cabinet-/refs/heads/main/"
    "magic_cabinet/cogs/profile/"
    "Untitled4_20261219174501.png"
)


def management_embeds(content_embed: discord.Embed) -> list[discord.Embed]:
    """Wrap a management embed with the Cabinet's standard header and footer."""
    header = discord.Embed(color=EMBED_COLOR).set_image(url=HEADER_URL)
    footer = discord.Embed(color=EMBED_COLOR).set_image(url=FOOTER_URL)
    return [header, content_embed, footer]

DATA_FILE = (
    Path(__file__).resolve().parent.parent
    / "data"
    / "collections.json"
)

# Bounded caches. The lock protects access from concurrent executor threads.
_IMAGE_CACHE = OrderedDict()
_COLLECTION_BOARD_CACHE = OrderedDict()
_CACHE_LOCK = threading.RLock()
_IMAGE_CACHE_LIMIT = 180
_BOARD_CACHE_LIMIT = 48


# ============================================================
# OWNER CHECK
# ============================================================

async def is_bot_owner(interaction: discord.Interaction) -> bool:
    if interaction.user.id != OWNER_ID:
        if not interaction.response.is_done():
            await interaction.response.send_message(
                "🔒 This command is restricted to the bot owner.",
            )
        return False
    return True


# ============================================================
# LEGACY CARD DATA
# ============================================================

from magic_cabinet.data.normal import CARDS as NORMAL_CARDS
from magic_cabinet.data.rare import CARDS as RARE_CARDS
from magic_cabinet.data.epic import CARDS as EPIC_CARDS
from magic_cabinet.data.limited import CARDS as LIMITED_CARDS

LEGACY_CARDS = NORMAL_CARDS + RARE_CARDS + EPIC_CARDS + LIMITED_CARDS


# ============================================================
# SUPABASE COVER STORAGE
# ============================================================

def get_supabase_config():
    supabase_url = os.getenv("SUPABASE_URL")
    service_key = os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    if not supabase_url or not service_key:
        raise RuntimeError("Supabase environment variables are missing.")
    return supabase_url.rstrip("/"), service_key


def make_cover_public_url(object_path: str) -> str:
    supabase_url, _ = get_supabase_config()
    return (
        f"{supabase_url}/storage/v1/object/public/"
        f"{BUCKET_NAME}/{quote(object_path, safe='/')}"
    )


def validate_cover_bytes(data: bytes) -> str:
    if not data or len(data) > MAX_COVER_SIZE:
        raise ValueError("Cover image must be non-empty and 10 MB or smaller.")
    try:
        image = Image.open(io.BytesIO(data))
        image.verify()
        image = Image.open(io.BytesIO(data))
        fmt = (image.format or "").upper()
    except Exception as error:
        raise ValueError("The uploaded cover is not a valid image.") from error

    extensions = {
        "JPEG": ("jpg", "image/jpeg"),
        "PNG": ("png", "image/png"),
        "WEBP": ("webp", "image/webp"),
        "GIF": ("gif", "image/gif"),
    }
    if fmt not in extensions:
        raise ValueError("Use a JPEG, PNG, WEBP or GIF cover image.")
    extension, mime = extensions[fmt]
    return extension, mime


async def upload_cover_to_supabase(
    attachment: discord.Attachment,
    collection_id: str,
    vault: str,
) -> str:
    """Upload a cover selected from Discord directly to the existing bucket."""
    if attachment.size > MAX_COVER_SIZE:
        raise ValueError("Cover image must be 10 MB or smaller.")

    data = await attachment.read()
    extension, content_type = validate_cover_bytes(data)
    supabase_url, service_key = get_supabase_config()

    # Stable path + upsert means editing a cover replaces the previous cover.
    object_path = f"COVERS/{vault}/{collection_id}/cover.{extension}"
    encoded_path = quote(object_path, safe="/")
    upload_url = (
        f"{supabase_url}/storage/v1/object/"
        f"{BUCKET_NAME}/{encoded_path}"
    )
    headers = {
        "Authorization": f"Bearer {service_key}",
        "apikey": service_key,
        "Content-Type": content_type,
        "x-upsert": "true",
        "Cache-Control": "3600",
    }

    async with aiohttp.ClientSession(timeout=IMAGE_TIMEOUT) as session:
        async with session.post(upload_url, data=data, headers=headers) as response:
            if response.status not in (200, 201):
                detail = (await response.text())[:500]
                raise RuntimeError(
                    f"Supabase cover upload failed ({response.status}): {detail}"
                )

    # A query version prevents a stale CDN/browser copy after a cover edit.
    clear_image_caches()
    return f"{make_cover_public_url(object_path)}?v={int(datetime.now(timezone.utc).timestamp())}"


# ============================================================
# DATABASE + COLLECTION DATA
# ============================================================

def get_database_collection(collection_id):
    collection_id = str(collection_id).strip().upper()
    with get_connection() as connection:
        return connection.execute(
            """
            SELECT collection_id, name, vault, series,
                   cover_url, event_details
            FROM collections
            WHERE UPPER(collection_id) = ?
            """,
            (collection_id,),
        ).fetchone()


def get_database_card_count(collection_id):
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT COUNT(*) AS total FROM cards
            WHERE UPPER(collection_id) = ?
            """,
            (str(collection_id).strip().upper(),),
        ).fetchone()
    return int(row["total"] or 0)


def get_legacy_card_count(collection_id):
    target = str(collection_id).strip().upper()
    return sum(
        1 for card in LEGACY_CARDS
        if str(card.get("collection_id", "")).upper() == target
    )


def collection_exists(collection_id):
    return (
        get_database_collection(collection_id) is not None
        or get_collection(collection_id) is not None
    )


def load_legacy_collections():
    if not DATA_FILE.exists():
        return []
    try:
        with DATA_FILE.open("r", encoding="utf-8") as file:
            data = json.load(file)
        if isinstance(data, dict):
            data = data.get("collections", [])
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError, TypeError):
        return []


def natural_id_key(value):
    """Split IDs into text and numeric parts: BB_2 sorts before BB_10."""
    parts = re.split(r"(\d+)", str(value or "").strip().casefold())
    return tuple((1, int(part)) if part.isdigit() else (0, part) for part in parts)


def collection_sort_key(item):
    vault = str(item.get("vault") or "BB").upper()
    return (
        VAULT_ORDER.get(vault, 99),
        natural_id_key(item.get("id", "")),
        str(item.get("name", "")).casefold(),
    )


def load_database_collections():
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT collection_id, name, vault, series,
                   cover_url, event_details
            FROM collections
            """
        ).fetchall()

    return [
        {
            "id": row["collection_id"],
            "name": row["name"],
            "vault": str(row["vault"] or "").upper(),
            "series": row["series"],
            "cover": row["cover_url"],
            "event_details": row["event_details"],
            "cards": [],
        }
        for row in rows
    ]


def load_collections():
    legacy = load_legacy_collections()
    try:
        database_collections = load_database_collections()
    except Exception as error:
        print(f"[COLLECTION] Database read error: {error!r}")
        database_collections = []

    combined = {}
    for item in legacy:
        if item.get("id"):
            normalized = dict(item)
            normalized["vault"] = str(normalized.get("vault") or "BB").upper()
            combined[str(item["id"]).strip().upper()] = normalized

    # Turso is authoritative for records that exist in the database.
    for item in database_collections:
        combined[str(item["id"]).strip().upper()] = item

    return sorted(combined.values(), key=collection_sort_key)


def get_collection(collection_id):
    target = str(collection_id).strip().upper()
    for collection in load_collections():
        if str(collection.get("id", "")).strip().upper() == target:
            return collection
    return None


def get_collection_cards(collection_id):
    target = str(collection_id).strip().upper()
    cards = [
        {
            **card,
            "image": card.get("image"),
            "stars": card.get("stars"),
        }
        for card in LEGACY_CARDS
        if str(card.get("collection_id", "")).upper() == target
    ]

    try:
        with get_connection() as connection:
            rows = connection.execute(
                """
                SELECT card_id, collection_id, rarity, vault, image_url
                FROM cards
                WHERE UPPER(collection_id) = ?
                ORDER BY card_id
                """,
                (target,),
            ).fetchall()

        existing_ids = {str(card.get("id")) for card in cards}
        for row in rows:
            card_id = str(row["card_id"])
            if card_id in existing_ids:
                continue
            cards.append({
                "id": int(row["card_id"]),
                "collection_id": row["collection_id"],
                "stars": row["rarity"],
                "image": row["image_url"],
                "vault": row["vault"],
            })
    except Exception as error:
        print(f"[COLLECTION] Card database error: {error!r}")

    return sorted(cards, key=lambda card: int(card.get("id", 0)))


def get_owned_card_ids(user_id):
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT card_id FROM bag
            WHERE user_id = ? AND quantity > 0
            """,
            (user_id,),
        ).fetchall()
    return {str(row["card_id"]) for row in rows}


def get_collection_status(collection_id, owned_ids):
    cards = get_collection_cards(collection_id)
    if not cards:
        return "Unattended", 0

    owned = {str(value) for value in owned_ids}
    count = sum(1 for card in cards if str(card.get("id")) in owned)
    if count == 0:
        return "Unattended", 0
    if count < 6:
        return "Ongoing", count
    return "Completed", count


def status_emoji(status):
    return {"Completed": "🟢", "Ongoing": "🟡"}.get(status, "⚪")


def filtered_collections(vault=None, status=None, owned_ids=None):
    result = load_collections()

    # The default page shows regular vault collections only.
    # EVENT entries are exclusively available from the Event button.
    if vault == "EVENT":
        result = [item for item in result if item.get("vault") == "EVENT"]
    elif vault in ("BB", "GG", "BG"):
        result = [item for item in result if item.get("vault") == vault]
    else:
        result = [item for item in result if item.get("vault") in ("BB", "GG", "BG")]

    if status:
        owned_ids = owned_ids or set()
        result = [
            item for item in result
            if get_collection_status(item.get("id"), owned_ids)[0] == status
        ]
    return result


def clear_image_caches():
    with _CACHE_LOCK:
        _IMAGE_CACHE.clear()
        _COLLECTION_BOARD_CACHE.clear()


# ============================================================
# IMAGE LOADING + CACHE
# ============================================================

def _download_image(url):
    if not url:
        return None

    with _CACHE_LOCK:
        cached = _IMAGE_CACHE.get(url)
        if cached is not None:
            _IMAGE_CACHE.move_to_end(url)
            return cached.copy()

    try:
        request = __import__("urllib.request", fromlist=["Request"]).Request(
            url,
            headers={"User-Agent": "Yeosang-Magic-Cabinet/1.0"},
        )
        with __import__("urllib.request", fromlist=["urlopen"]).urlopen(
            request, timeout=8
        ) as response:
            data = response.read(15 * 1024 * 1024 + 1)

        if len(data) > 15 * 1024 * 1024:
            raise ValueError("Image exceeds 15 MB download limit.")

        image = Image.open(io.BytesIO(data)).convert("RGB")
        with _CACHE_LOCK:
            _IMAGE_CACHE[url] = image.copy()
            _IMAGE_CACHE.move_to_end(url)
            while len(_IMAGE_CACHE) > _IMAGE_CACHE_LIMIT:
                _IMAGE_CACHE.popitem(last=False)
        return image
    except Exception as error:
        print(f"[COLLECTION IMAGE] Could not load image: {url} ({error!r})")
        return None


async def get_image(url):
    if not url:
        return None
    with _CACHE_LOCK:
        cached = _IMAGE_CACHE.get(url)
        if cached is not None:
            _IMAGE_CACHE.move_to_end(url)
            return cached.copy()
    return await asyncio.to_thread(_download_image, url)


# ============================================================
# GALLERY RENDERING
# ============================================================

def _placeholder_cover(collection, size):
    image = Image.new("RGB", size, "#F1E9EB")
    draw = ImageDraw.Draw(image)
    draw.rectangle((8, 8, size[0] - 8, size[1] - 8), outline="#4E0017", width=5)
    draw.text(
        (size[0] // 2, size[1] // 2),
        "COVER\nUNAVAILABLE",
        fill="#4E0017",
        anchor="mm",
        align="center",
    )
    return image


def _build_gallery_sync(collections):
    if not collections:
        canvas = Image.new("RGB", (1200, 500), GALLERY_BG)
        ImageDraw.Draw(canvas).text(
            (600, 250), "No collections found.", fill="#4E0017", anchor="mm"
        )
        output = io.BytesIO()
        canvas.save(output, format="PNG", compress_level=2)
        return output.getvalue()

    count = len(collections)
    columns = 2
    rows = math.ceil(count / columns)
    cell_width, cell_height = 850, 650
    padding, gap = 35, 24
    width = padding * 2 + columns * cell_width + gap
    height = padding * 2 + rows * cell_height + (rows - 1) * gap
    canvas = Image.new("RGB", (width, height), GALLERY_BG)
    draw = ImageDraw.Draw(canvas)

    for index, collection in enumerate(collections):
        x = padding + (index % columns) * (cell_width + gap)
        y = padding + (index // columns) * (cell_height + gap)
        target_size = (cell_width - 24, cell_height - 24)
        cover = _download_image(collection.get("cover"))
        if cover is None:
            cover = _placeholder_cover(collection, target_size)
        else:
            cover = ImageOps.contain(
                cover, target_size, method=Image.Resampling.LANCZOS
            )

        px = x + (cell_width - cover.width) // 2
        py = y + (cell_height - cover.height) // 2
        canvas.paste(cover, (px, py))

    output = io.BytesIO()
    canvas.save(output, format="PNG", compress_level=2)
    return output.getvalue()


async def build_gallery(collections):
    # Warm all covers concurrently before the CPU-only composition step.
    urls = list(dict.fromkeys(
        item.get("cover") for item in collections if item.get("cover")
    ))
    if urls:
        await asyncio.gather(*(get_image(url) for url in urls))
    return await asyncio.to_thread(_build_gallery_sync, collections)


# ============================================================
# COLLECTION BOARD
# ============================================================

def _build_collection_board_sync(collection, cards, owned_ids):
    collection_id = collection.get("id")
    owned = {str(value) for value in owned_ids}

    canvas_width = CARD_WIDTH * 3 + 80
    canvas_height = CARD_HEIGHT * 3 + 160
    canvas = Image.new("RGB", (canvas_width, canvas_height), "white")
    draw = ImageDraw.Draw(canvas)

    for index in range(6):
        x = 20 + (index % 3) * (CARD_WIDTH + 20)
        y = 20 + (index // 3) * (CARD_HEIGHT + 20)

        if index < len(cards):
            card = cards[index]
            card_id = str(card.get("id"))
            image = _download_image(card.get("image"))
            if image is None:
                image = Image.new("RGB", (CARD_WIDTH, CARD_HEIGHT), "#DDDDDD")
                ImageDraw.Draw(image).text(
                    (CARD_WIDTH // 2, CARD_HEIGHT // 2),
                    "ARTWORK\nUNAVAILABLE",
                    fill="#4E0017",
                    anchor="mm",
                    align="center",
                )
            image = ImageOps.fit(
                image,
                (CARD_WIDTH, CARD_HEIGHT),
                method=Image.Resampling.LANCZOS,
            )
            if card_id not in owned:
                image = ImageOps.grayscale(image).convert("RGB")
            canvas.paste(image, (x, y))
        else:
            draw.rectangle(
                (x, y, x + CARD_WIDTH, y + CARD_HEIGHT),
                fill="#EEEEEE",
                outline="#AAAAAA",
                width=4,
            )

    legendary_x = (canvas_width - CARD_WIDTH) // 2
    legendary_y = 20 + 2 * (CARD_HEIGHT + 20)
    draw.rectangle(
        (
            legendary_x, legendary_y,
            legendary_x + CARD_WIDTH, legendary_y + CARD_HEIGHT,
        ),
        fill="#111111",
        outline="#4E0017",
        width=8,
    )
    draw.text(
        (legendary_x + CARD_WIDTH // 2, legendary_y + CARD_HEIGHT // 2),
        "LEGENDARY",
        fill="#D4AF37",
        anchor="mm",
    )

    label = f"{collection.get('id')}  •  {collection.get('name', 'Unknown Collection')}"
    draw.rectangle((0, canvas_height - 80, canvas_width, canvas_height), fill="white")
    draw.text(
        (canvas_width // 2, canvas_height - 40),
        label,
        fill="#4E0017",
        anchor="mm",
    )

    output = io.BytesIO()
    canvas.save(output, format="PNG", compress_level=2)
    return output.getvalue()


async def build_collection_board(collection, owned_ids):
    collection_id = str(collection.get("id"))
    cards = await asyncio.to_thread(get_collection_cards, collection_id)
    owned = {str(value) for value in owned_ids}

    signature = tuple(
        (str(card.get("id")), str(card.get("image")), str(card.get("stars")))
        for card in cards
    )
    cache_key = (collection_id, tuple(sorted(owned)), signature)

    with _CACHE_LOCK:
        cached = _COLLECTION_BOARD_CACHE.get(cache_key)
        if cached is not None:
            _COLLECTION_BOARD_CACHE.move_to_end(cache_key)
            return cached

    urls = list(dict.fromkeys(
        card.get("image") for card in cards if card.get("image")
    ))
    if urls:
        await asyncio.gather(*(get_image(url) for url in urls))

    image_bytes = await asyncio.to_thread(
        _build_collection_board_sync, collection, cards, owned
    )

    with _CACHE_LOCK:
        _COLLECTION_BOARD_CACHE[cache_key] = image_bytes
        _COLLECTION_BOARD_CACHE.move_to_end(cache_key)
        while len(_COLLECTION_BOARD_CACHE) > _BOARD_CACHE_LIMIT:
            _COLLECTION_BOARD_CACHE.popitem(last=False)

    return image_bytes


# ============================================================
# DELETE CONFIRMATION
# ============================================================

class DeleteConfirmationView(discord.ui.View):
    def __init__(self, owner_id, collection_id):
        super().__init__(timeout=60)
        self.owner_id = owner_id
        self.collection_id = collection_id
        self.finished = False

    async def interaction_check(self, interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "This confirmation belongs to the bot owner."
            )
            return False
        return True

    @discord.ui.button(
        label="Confirm Delete", emoji="🗑️",
        style=discord.ButtonStyle.danger,
    )
    async def confirm(self, interaction, button):
        await interaction.response.defer()
        try:
            collection_id = str(self.collection_id).strip().upper()
            with get_connection() as connection:
                row = connection.execute(
                    "SELECT collection_id FROM collections WHERE UPPER(collection_id) = ?",
                    (collection_id,),
                ).fetchone()
                if not row:
                    result_embed = discord.Embed(
                        title="Collection Not Found",
                        description="Nothing was deleted.",
                        color=EMBED_COLOR,
                    )
                    await interaction.edit_original_response(
                        content=None, embed=result_embed, view=None
                    )
                    self.finished = True
                    self.stop()
                    return

                card_count = connection.execute(
                    "SELECT COUNT(*) AS total FROM cards WHERE UPPER(collection_id) = ?",
                    (collection_id,),
                ).fetchone()["total"]

                if card_count or get_legacy_card_count(collection_id):
                    result_embed = discord.Embed(
                        title="❌ Deletion Cancelled",
                        description=(
                            "This collection contains cards. Remove or safely migrate "
                            "them first. No collection data was deleted."
                        ),
                        color=EMBED_COLOR,
                    )
                    await interaction.edit_original_response(
                        content=None, embed=result_embed, view=None,
                    )
                    self.finished = True
                    self.stop()
                    return

                connection.execute(
                    "DELETE FROM collections WHERE UPPER(collection_id) = ?",
                    (collection_id,),
                )

            clear_image_caches()
            self.finished = True
            self.stop()
            result_embed = discord.Embed(
                title="🗑️ Collection Deleted",
                description=(
                    f"Collection `{collection_id}` has been deleted.\n\n"
                    "No Supabase images or player inventory were removed."
                ),
                color=EMBED_COLOR,
            )
            await interaction.edit_original_response(
                content=None, embed=result_embed, view=None,
            )
        except Exception as error:
            print(f"[COLLECTION DELETE ERROR] {error!r}")
            result_embed = discord.Embed(
                title="Delete Failed",
                description="The collection could not be deleted. Check the bot logs.",
                color=EMBED_COLOR,
            )
            await interaction.edit_original_response(
                content=None, embed=result_embed, view=None,
            )

    @discord.ui.button(
        label="Cancel", emoji="✖️",
        style=discord.ButtonStyle.secondary,
    )
    async def cancel(self, interaction, button):
        self.finished = True
        self.stop()
        result_embed = discord.Embed(
            title="Deletion Cancelled",
            description="Your collection is safe. Nothing was deleted.",
            color=EMBED_COLOR,
        )
        await interaction.response.edit_message(
            content=None, embed=result_embed, view=None
        )

    async def on_timeout(self):
        if not self.finished:
            self.stop()


# ============================================================
# COLLECTION COMMAND GROUP
# ============================================================

class Collection(commands.GroupCog, group_name="collection"):
    def __init__(self, bot):
        self.bot = bot

    # --------------------------------------------------------
    # CREATE
    # --------------------------------------------------------

    @app_commands.command(
        name="create",
        description="Create a new Magic Cabinet collection.",
    )
    @app_commands.describe(
        collection_id="Your manually assigned collection ID.",
        name="Collection name.",
        vault="Choose BB, GG, BG or EVENT.",
        series="Series name.",
        cover="Upload the collection cover image.",
        event_details="Optional event name or details.",
    )
    @app_commands.choices(vault=[
        app_commands.Choice(name="BB - Velvet Moon", value="BB"),
        app_commands.Choice(name="GG - Roseglass", value="GG"),
        app_commands.Choice(name="BG - Golden Thread", value="BG"),
        app_commands.Choice(name="EVENT - Special Events", value="EVENT"),
    ])
    @app_commands.check(is_bot_owner)
    async def create(
        self, interaction, collection_id: str, name: str,
        vault: app_commands.Choice[str], series: str,
        cover: discord.Attachment, event_details: str | None = None,
    ):
        collection_id = collection_id.strip().upper()
        name, series = name.strip(), series.strip()

        if not collection_id or not name or not series:
            await interaction.response.send_message(
                "Collection ID, name and series cannot be empty."
            )
            return
        if len(collection_id) > 30 or len(name) > 100 or len(series) > 100:
            await interaction.response.send_message(
                "Collection ID must be at most 30 characters; name and series at most 100.",
                            )
            return
        if event_details and len(event_details) > 100:
            await interaction.response.send_message(
                "Event details must be 100 characters or fewer."
            )
            return
        if cover.size > MAX_COVER_SIZE:
            await interaction.response.send_message(
                "Cover image must be 10 MB or smaller."
            )
            return

        await interaction.response.defer(thinking=True)
        try:
            existing = await asyncio.to_thread(get_database_collection, collection_id)
            if existing:
                await interaction.followup.send(
                    f"Collection `{collection_id}` already exists."
                )
                return

            cover_url = await upload_cover_to_supabase(
                cover, collection_id, vault.value
            )

            with get_connection() as connection:
                connection.execute(
                    """
                    INSERT INTO collections (
                        collection_id, name, vault, series,
                        cover_url, event_details, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        collection_id, name, vault.value, series, cover_url,
                        event_details.strip() if event_details else None,
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )

            clear_image_caches()
            embed = discord.Embed(
                title="✦ Collection Registered",
                description=(
                    f"**{name}**\n`{collection_id}`\n\n"
                    f"**Vault:** {vault.value}\n**Series:** {series}\n"
                    f"**Event:** {event_details or 'None'}\n\n"
                    "You can now upload its regular cards using `/upload`."
                ),
                color=EMBED_COLOR,
            )
            embed.set_thumbnail(url=cover_url)
            await interaction.followup.send(embed=embed)
        except Exception as error:
            print(f"[COLLECTION CREATE ERROR] {error!r}")
            await interaction.followup.send(
                f"The collection could not be saved: {error}"
            )

    # --------------------------------------------------------
    # EDIT
    # --------------------------------------------------------

    @app_commands.command(
        name="edit",
        description="Edit an existing collection.",
    )
    @app_commands.describe(
        collection_id="ID of the collection to edit.",
        name="New collection name. Leave blank to keep unchanged.",
        series="New series name. Leave blank to keep unchanged.",
        vault="New vault. Changing vault is blocked if cards exist.",
        cover="New collection cover image.",
        event_details="New event details.",
        clear_event_details="Choose True to clear existing event details.",
    )
    @app_commands.choices(vault=[
        app_commands.Choice(name="BB - Velvet Moon", value="BB"),
        app_commands.Choice(name="GG - Roseglass", value="GG"),
        app_commands.Choice(name="BG - Golden Thread", value="BG"),
        app_commands.Choice(name="EVENT - Special Events", value="EVENT"),
    ])
    @app_commands.check(is_bot_owner)
    async def edit(
        self, interaction, collection_id: str,
        name: str | None = None, series: str | None = None,
        vault: app_commands.Choice[str] | None = None,
        cover: discord.Attachment | None = None,
        event_details: str | None = None,
        clear_event_details: bool = False,
    ):
        collection_id = collection_id.strip().upper()
        if clear_event_details and event_details is not None:
            await interaction.response.send_message(
                "Choose either new event details or clear event details, not both.",
                            )
            return
        if name is not None and (not name.strip() or len(name.strip()) > 100):
            await interaction.response.send_message(
                "Collection name must contain 1–100 characters."
            )
            return
        if series is not None and (not series.strip() or len(series.strip()) > 100):
            await interaction.response.send_message(
                "Series name must contain 1–100 characters."
            )
            return
        if event_details is not None and len(event_details) > 100:
            await interaction.response.send_message(
                "Event details must be 100 characters or fewer."
            )
            return
        if cover is not None and cover.size > MAX_COVER_SIZE:
            await interaction.response.send_message(
                "Cover image must be 10 MB or smaller."
            )
            return
        if (
            all(value is None for value in (name, series, vault, cover, event_details))
            and not clear_event_details
        ):
            await interaction.response.send_message(
                "You haven't provided anything to change."
            )
            return

        await interaction.response.defer(thinking=True)
        try:
            current = await asyncio.to_thread(get_database_collection, collection_id)
            if not current:
                await interaction.followup.send(
                    "That collection isn't registered in the database."
                )
                return

            new_vault = vault.value if vault else current["vault"]
            if vault and new_vault != current["vault"]:
                card_count = await asyncio.to_thread(
                    get_database_card_count, collection_id
                )
                if card_count or get_legacy_card_count(collection_id):
                    await interaction.followup.send(
                        "❌ You cannot change this collection's vault because it already has cards.",
                                            )
                    return

            new_cover = current["cover_url"]
            if cover is not None:
                new_cover = await upload_cover_to_supabase(
                    cover, collection_id, new_vault
                )

            new_name = name.strip() if name is not None else current["name"]
            new_series = series.strip() if series is not None else current["series"]
            if clear_event_details:
                new_event_details = None
            elif event_details is not None:
                new_event_details = event_details.strip()
            else:
                new_event_details = current["event_details"]

            with get_connection() as connection:
                connection.execute(
                    """
                    UPDATE collections
                    SET name = ?, vault = ?, series = ?,
                        cover_url = ?, event_details = ?
                    WHERE UPPER(collection_id) = ?
                    """,
                    (
                        new_name, new_vault, new_series, new_cover,
                        new_event_details, collection_id,
                    ),
                )

            clear_image_caches()
            embed = discord.Embed(
                title="✏️ Collection Updated",
                description=(
                    f"**{new_name}**\n`{collection_id}`\n\n"
                    f"**Vault:** {new_vault}\n**Series:** {new_series}\n"
                    f"**Event:** {new_event_details or 'None'}\n\n"
                    "Your changes have been saved."
                ),
                color=EMBED_COLOR,
            )
            embed.set_thumbnail(url=new_cover)
            await interaction.followup.send(embed=embed)
        except Exception as error:
            print(f"[COLLECTION EDIT ERROR] {error!r}")
            await interaction.followup.send(
                f"The collection could not be updated: {error}"
            )

    # --------------------------------------------------------
    # DELETE
    # --------------------------------------------------------

    @app_commands.command(
        name="delete",
        description="Delete an empty collection.",
    )
    @app_commands.describe(collection_id="ID of the collection to delete.")
    @app_commands.check(is_bot_owner)
    async def delete(self, interaction, collection_id: str):
        collection_id = collection_id.strip().upper()
        await interaction.response.defer()
        try:
            current = await asyncio.to_thread(get_database_collection, collection_id)
            if not current:
                await interaction.followup.send(
                    "That collection isn't registered in the database. Legacy JSON collections cannot be deleted using this command.",
                                    )
                return
            card_count = await asyncio.to_thread(get_database_card_count, collection_id)
            legacy_count = get_legacy_card_count(collection_id)
            if card_count or legacy_count:
                await interaction.followup.send(
                    "❌ This collection contains cards and cannot be deleted.\n\n"
                    "Remove or safely migrate its cards first. No card artwork or player inventory has been touched.",
                                    )
                return

            embed = discord.Embed(
                title="⚠️ Confirm Collection Deletion",
                description=(
                    f"Are you sure you want to delete **{current['name']}** (`{collection_id}`)?\n\n"
                    "This action removes the collection record only. It does not delete Supabase images or player inventory.\n\n"
                    "**You cannot undo this action.**"
                ),
                color=EMBED_COLOR,
            )
            await interaction.followup.send(
                embed=embed,
                view=DeleteConfirmationView(interaction.user.id, collection_id),
            )
        except Exception as error:
            print(f"[COLLECTION DELETE CHECK ERROR] {error!r}")
            await interaction.followup.send(
                "The collection could not be checked. See the bot logs."
            )

    # --------------------------------------------------------
    # BROWSE — PUBLIC
    # --------------------------------------------------------

    @app_commands.command(
        name="browse",
        description="Browse all Magic Cabinet collections.",
    )
    async def browse(self, interaction):
        await interaction.response.defer()
        try:
            view = CollectionView(self.bot, interaction.user.id)
            page_collections = view.get_page_collections()
            image_bytes = await build_gallery(page_collections)
            file = discord.File(io.BytesIO(image_bytes), filename="collection_gallery.png")

            total = len(view.get_filtered())
            range_text = (
                f"Collections **1–{min(PAGE_SIZE, total)}**"
                if total else "No collections found."
            )
            embed = discord.Embed(
                title="The Collection",
                description=f"Page **1 / {view.page_count()}**\n{range_text}",
                color=EMBED_COLOR,
            )
            embed.set_image(url="attachment://collection_gallery.png")
            embed.set_footer(text="Select a collection to open it.")

            await interaction.followup.send(
                embeds=management_embeds(embed), file=file, view=view
            )
        except Exception as error:
            print(f"[COLLECTION BROWSE ERROR] {error!r}")
            await interaction.followup.send(
                "The collection gallery could not be loaded. Please check the bot logs.",
                ephemeral=True,
            )


# ============================================================
# COLLECTION BROWSER VIEW
# ============================================================

class CollectionView(discord.ui.View):
    def __init__(self, bot, user_id, page=0, vault=None, status=None):
        super().__init__(timeout=1800)
        self.bot = bot
        self.user_id = user_id
        self.page = page
        self.vault = vault
        self.status = status
        self.current_collections = []
        self.owned_ids = set()
        self.refresh_components()

    async def interaction_check(self, interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "Please use `/collection browse` to open your own collection menu.",
                ephemeral=True,
            )
            return False
        return True

    def get_filtered(self):
        return filtered_collections(
            vault=self.vault, status=self.status, owned_ids=self.owned_ids
        )

    def page_count(self):
        return max(1, math.ceil(len(self.get_filtered()) / PAGE_SIZE))

    def get_page_collections(self):
        collections = self.get_filtered()
        pages = max(1, math.ceil(len(collections) / PAGE_SIZE))
        self.page = max(0, min(self.page, pages - 1))
        start = self.page * PAGE_SIZE
        return collections[start:start + PAGE_SIZE]

    def refresh_components(self):
        self.clear_items()
        self.current_collections = self.get_page_collections()

        if self.current_collections:
            options = [
                discord.SelectOption(
                    label=f"{item.get('id')} • {item.get('name', 'Collection')}"[:100],
                    value=str(item.get("id")),
                    description=f"{item.get('series', '')} • {item.get('vault', '')}"[:100],
                )
                for item in self.current_collections
            ]
            self.add_item(CollectionSelect(self, options))

        for code, label in (
            ("BB", "🌙 BB"), ("GG", "🌹 GG"),
            ("BG", "🪡 BG"), ("EVENT", "🎉 Event"),
        ):
            button = VaultButton(self, code, label)
            if self.vault == code:
                button.style = discord.ButtonStyle.danger
            self.add_item(button)

        self.add_item(StatusSelect(self, self.status))
        previous = PreviousButton(self)
        previous.disabled = self.page <= 0
        self.add_item(previous)
        next_button = NextButton(self)
        next_button.disabled = self.page >= self.page_count() - 1
        self.add_item(next_button)
        self.add_item(SearchButton(self))

    async def refresh_message(self, interaction):
        # Acknowledge the click before database/image work; otherwise Discord can
        # expire the component interaction and make buttons appear unresponsive.
        await interaction.response.defer()
        if self.status:
            self.owned_ids = await asyncio.to_thread(
                get_owned_card_ids, self.user_id
            )
        self.refresh_components()
        image_bytes = await build_gallery(self.current_collections)
        file = discord.File(io.BytesIO(image_bytes), filename="collection_gallery.png")

        total = len(self.get_filtered())
        if total:
            start = self.page * PAGE_SIZE + 1
            end = min((self.page + 1) * PAGE_SIZE, total)
            range_text = f"Collections **{start}–{end}**"
        else:
            range_text = "No collections found."

        embed = discord.Embed(
            title="The Collection",
            description=f"Page **{self.page + 1} / {self.page_count()}**\n{range_text}",
            color=EMBED_COLOR,
        )
        embed.set_image(url="attachment://collection_gallery.png")
        embed.set_footer(text="Select a collection to open it.")
        # Edit the actual message carrying this view. This is reliable whether
        # the gallery was sent as the initial response or as a follow-up message.
        if interaction.message is None:
            raise RuntimeError("The collection browse message is unavailable.")
        await interaction.message.edit(
            embeds=management_embeds(embed), attachments=[file], view=self
        )


# ============================================================
# COLLECTION SELECT
# ============================================================

async def send_collection_board(interaction, collection_id):
    collection = await asyncio.to_thread(get_collection, collection_id)
    if collection is None:
        await interaction.followup.send("Collection not found.", ephemeral=True)
        return

    owned_ids = await asyncio.to_thread(get_owned_card_ids, interaction.user.id)
    image_bytes = await build_collection_board(collection, owned_ids)
    file = discord.File(io.BytesIO(image_bytes), filename="collection.png")

    status, count = await asyncio.to_thread(
        get_collection_status, collection_id, owned_ids
    )
    description = (
        f"**{collection.get('id')}**\n"
        f"{collection.get('series', '')}\n"
    )
    if collection.get("event_details"):
        description += f"🎉 **Event:** {collection['event_details']}\n"
    description += f"\n{status_emoji(status)} **{status}** • **{count}/6**"

    embed = discord.Embed(
        title=collection.get("name", "Collection"),
        description=description,
        color=EMBED_COLOR,
    )
    embed.set_image(url="attachment://collection.png")
    await interaction.followup.send(embed=embed, file=file, ephemeral=True)


class CollectionSelect(discord.ui.Select):
    def __init__(self, parent_view, options):
        self.parent_view = parent_view
        super().__init__(
            placeholder="Open Collection", min_values=1, max_values=1,
            options=options, row=0,
        )

    async def callback(self, interaction):
        await interaction.response.defer(ephemeral=True)
        await send_collection_board(interaction, self.values[0])


# ============================================================
# VAULT BUTTON
# ============================================================

class VaultButton(discord.ui.Button):
    def __init__(self, parent_view, vault_code, label):
        self.parent_view = parent_view
        self.vault_code = vault_code
        super().__init__(
            label=label, style=discord.ButtonStyle.secondary, row=1
        )

    async def callback(self, interaction):
        self.parent_view.vault = (
            None if self.parent_view.vault == self.vault_code
            else self.vault_code
        )
        self.parent_view.page = 0
        await self.parent_view.refresh_message(interaction)


# ============================================================
# STATUS SELECT
# ============================================================

class StatusSelect(discord.ui.Select):
    def __init__(self, parent_view, current_status):
        self.parent_view = parent_view
        options = [
            discord.SelectOption(
                label="All Collections", value="ALL",
                default=current_status is None,
            ),
            discord.SelectOption(
                label="Completed", value="Completed",
                default=current_status == "Completed",
            ),
            discord.SelectOption(
                label="Ongoing", value="Ongoing",
                default=current_status == "Ongoing",
            ),
            discord.SelectOption(
                label="Unattended", value="Unattended",
                default=current_status == "Unattended",
            ),
        ]
        super().__init__(placeholder="Filter by Status", options=options, row=2)

    async def callback(self, interaction):
        value = self.values[0]
        self.parent_view.status = None if value == "ALL" else value
        self.parent_view.page = 0
        await self.parent_view.refresh_message(interaction)


# ============================================================
# PAGINATION
# ============================================================

class PreviousButton(discord.ui.Button):
    def __init__(self, parent_view):
        self.parent_view = parent_view
        super().__init__(
            label="‹ Previous", style=discord.ButtonStyle.secondary, row=3
        )

    async def callback(self, interaction):
        self.parent_view.page = max(0, self.parent_view.page - 1)
        await self.parent_view.refresh_message(interaction)


class NextButton(discord.ui.Button):
    def __init__(self, parent_view):
        self.parent_view = parent_view
        super().__init__(
            label="Next ›", style=discord.ButtonStyle.secondary, row=3
        )

    async def callback(self, interaction):
        self.parent_view.page = min(
            self.parent_view.page + 1, self.parent_view.page_count() - 1
        )
        await self.parent_view.refresh_message(interaction)


# ============================================================
# SEARCH
# ============================================================

class CollectionSearchModal(discord.ui.Modal, title="Search Collection"):
    collection_id = discord.ui.TextInput(
        label="Collection ID", placeholder="Example: BB_1",
        required=True, max_length=30,
    )

    def __init__(self, parent_view):
        super().__init__()
        self.parent_view = parent_view

    async def on_submit(self, interaction):
        await interaction.response.defer(ephemeral=True)
        await send_collection_board(
            interaction, str(self.collection_id).strip().upper()
        )


class SearchButton(discord.ui.Button):
    def __init__(self, parent_view):
        self.parent_view = parent_view
        super().__init__(
            label="Search", emoji="🔎",
            style=discord.ButtonStyle.secondary, row=3,
        )

    async def callback(self, interaction):
        await interaction.response.send_modal(
            CollectionSearchModal(self.parent_view)
        )


# ============================================================
# COG SETUP
# ============================================================

async def setup(bot):
    await bot.add_cog(Collection(bot))
