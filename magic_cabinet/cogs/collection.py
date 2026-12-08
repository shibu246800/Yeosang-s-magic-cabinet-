
"""Magic Cabinet collection commands."""

import asyncio
import io
import json
import math
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands
from PIL import Image, ImageDraw, ImageOps

from magic_cabinet.database import get_connection


# ============================================================
# CONFIG
# ============================================================

EMBED_COLOR = 0x4E0017

# Only this Discord account can manage collections.
OWNER_ID = 986907099617452032


async def is_bot_owner(interaction: discord.Interaction) -> bool:
    """Allow only the configured bot owner."""

    if interaction.user.id != OWNER_ID:
        if not interaction.response.is_done():
            await interaction.response.send_message(
                "🔒 This command is restricted to the bot owner.",
                ephemeral=True,
            )
        return False

    return True


HEADER_URL = (
    "https://raw.githubusercontent.com/shibu246800/"
    "Yeosang-s-magic-cabinet-/refs/heads/main/"
    "magic_cabinet/cogs/profile/"
    "Untitled13_20261005205021.jpg"
)

DIVIDER_URL = (
    "https://raw.githubusercontent.com/shibu246800/"
    "Yeosang-s-magic-cabinet-/refs/heads/main/"
    "magic_cabinet/cogs/profile/"
    "Untitled14_20261003173415.jpg"
)

DATA_FILE = (
    Path(__file__).resolve().parent.parent
    / "data"
    / "collections.json"
)

PAGE_SIZE = 9
CARD_WIDTH = 832
CARD_HEIGHT = 1247
GALLERY_BG = "white"

VAULTS = ("BB", "GG", "BG", "EVENT")


# ============================================================
# IMAGE CACHE
# ============================================================

_IMAGE_CACHE = {}
_COLLECTION_BOARD_CACHE = {}

_IMAGE_EXECUTOR = ThreadPoolExecutor(
    max_workers=8,
    thread_name_prefix="cabinet-image",
)


# ============================================================
# LEGACY CARD DATA
# ============================================================

from magic_cabinet.data.normal import CARDS as NORMAL_CARDS
from magic_cabinet.data.rare import CARDS as RARE_CARDS
from magic_cabinet.data.epic import CARDS as EPIC_CARDS
from magic_cabinet.data.limited import CARDS as LIMITED_CARDS

LEGACY_CARDS = (
    NORMAL_CARDS
    + RARE_CARDS
    + EPIC_CARDS
    + LIMITED_CARDS
)


# ============================================================
# COLLECTION DATA
# ============================================================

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


def load_database_collections():
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT
                collection_id,
                name,
                vault,
                series,
                cover_url,
                event_details
            FROM collections
            ORDER BY collection_id
            """
        ).fetchall()

    return [
        {
            "id": row["collection_id"],
            "name": row["name"],
            "vault": row["vault"],
            "series": row["series"],
            "cover": row["cover_url"],
            "event_details": row["event_details"],
            "cards": [],
        }
        for row in rows
    ]


def load_collections():
    """Combine manually registered and existing JSON collections."""

    legacy = load_legacy_collections()

    try:
        database_collections = load_database_collections()
    except Exception as error:
        print(f"[COLLECTION] Database read error: {error!r}")
        database_collections = []

    combined = {
        str(item.get("id", "")).upper(): item
        for item in legacy
        if item.get("id")
    }

    # Database records take priority over legacy JSON.
    for item in database_collections:
        combined[str(item["id"]).upper()] = item

    return sorted(
        combined.values(),
        key=lambda item: (
            VAULTS.index(item.get("vault", "BB"))
            if item.get("vault") in VAULTS else 99,
            str(item.get("id", "")),
        ),
    )


def get_collection(collection_id):
    collection_id = str(collection_id).strip().upper()

    for collection in load_collections():
        if str(collection.get("id", "")).upper() == collection_id:
            return collection

    return None


# ============================================================
# CARD DATA
# ============================================================

def get_collection_cards(collection_id):
    collection_id = str(collection_id)

    cards = [
        {
            **card,
            "image": card.get("image"),
            "stars": card.get("stars"),
        }
        for card in LEGACY_CARDS
        if str(card.get("collection_id")) == collection_id
    ]

    # Cards registered through the new upload system.
    try:
        with get_connection() as connection:
            rows = connection.execute(
                """
                SELECT card_id, collection_id, rarity,
                       vault, image_url
                FROM cards
                WHERE collection_id = ?
                ORDER BY card_id
                """,
                (collection_id,),
            ).fetchall()

        existing_ids = {str(card["id"]) for card in cards}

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

    return sorted(
        cards,
        key=lambda card: int(card.get("id", 0)),
    )


def get_owned_card_ids(user_id):
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT card_id
            FROM bag
            WHERE user_id = ?
              AND quantity > 0
            """,
            (user_id,),
        ).fetchall()

    return {str(row["card_id"]) for row in rows}


def get_collection_status(collection_id, owned_ids):
    cards = get_collection_cards(collection_id)

    if not cards:
        return "Unattended", 0

    owned_ids = {str(card_id) for card_id in owned_ids}

    owned_count = sum(
        1 for card in cards
        if str(card.get("id")) in owned_ids
    )

    if owned_count == 0:
        return "Unattended", 0

    if owned_count < 6:
        return "Ongoing", owned_count

    return "Completed", owned_count


def status_emoji(status):
    if status == "Completed":
        return "🟢"
    if status == "Ongoing":
        return "🟡"
    return "⚪"


def filtered_collections(vault=None, status=None, owned_ids=None):
    result = load_collections()

    if vault:
        result = [
            item for item in result
            if item.get("vault") == vault
        ]

    if status:
        owned_ids = owned_ids or set()

        result = [
            item for item in result
            if get_collection_status(
                item.get("id"),
                owned_ids,
            )[0] == status
        ]

    return result


# ============================================================
# IMAGE LOADING
# ============================================================

def _download_image(url):
    if not url:
        return None

    if url in _IMAGE_CACHE:
        return _IMAGE_CACHE[url].copy()

    try:
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Yeosang-Magic-Cabinet/1.0",
            },
        )

        with urllib.request.urlopen(request, timeout=8) as response:
            data = response.read()

        image = Image.open(
            io.BytesIO(data)
        ).convert("RGB")

        _IMAGE_CACHE[url] = image.copy()
        return image

    except Exception:
        return None


async def get_image(url):
    loop = asyncio.get_running_loop()

    return await loop.run_in_executor(
        _IMAGE_EXECUTOR,
        _download_image,
        url,
    )


# ============================================================
# GALLERY
# ============================================================

def _build_gallery_sync(collections):
    if not collections:
        image = Image.new("RGB", (1200, 600), GALLERY_BG)
        draw = ImageDraw.Draw(image)

        draw.text(
            (600, 300),
            "No collections found.",
            fill="#4E0017",
            anchor="mm",
        )

        output = io.BytesIO()
        image.save(output, format="PNG")
        output.seek(0)
        return output.getvalue()

    count = len(collections)

    columns = 1 if count == 1 else 2 if count <= 4 else 3
    rows = math.ceil(count / columns)

    cell_width = 850
    cell_height = 650
    padding = 45
    gap = 30

    width = (
        padding * 2
        + columns * cell_width
        + (columns - 1) * gap
    )

    height = (
        padding * 2
        + rows * cell_height
        + (rows - 1) * gap
    )

    canvas = Image.new("RGB", (width, height), GALLERY_BG)

    for index, collection in enumerate(collections):
        cover = _download_image(collection.get("cover"))

        if cover is None:
            continue

        cover.thumbnail(
            (cell_width - 20, cell_height - 20),
            Image.Resampling.LANCZOS,
        )

        x = padding + (index % columns) * (cell_width + gap)
        y = padding + (index // columns) * (cell_height + gap)

        paste_x = x + (cell_width - cover.width) // 2
        paste_y = y + (cell_height - cover.height) // 2

        canvas.paste(cover, (paste_x, paste_y))

    output = io.BytesIO()
    canvas.save(output, format="PNG", optimize=True)
    output.seek(0)

    return output.getvalue()


async def build_gallery(collections):
    loop = asyncio.get_running_loop()

    urls = [
        item.get("cover")
        for item in collections
        if item.get("cover")
    ]

    await asyncio.gather(
        *(get_image(url) for url in urls)
    )

    return await loop.run_in_executor(
        _IMAGE_EXECUTOR,
        _build_gallery_sync,
        collections,
    )


# ============================================================
# COLLECTION BOARD
# ============================================================

def _build_collection_board_sync(collection, owned_ids):
    collection_id = collection.get("id")
    cards = get_collection_cards(collection_id)
    owned_ids = {str(card_id) for card_id in owned_ids}

    canvas_width = CARD_WIDTH * 3 + 80
    canvas_height = CARD_HEIGHT * 3 + 160

    canvas = Image.new(
        "RGB",
        (canvas_width, canvas_height),
        "white",
    )

    draw = ImageDraw.Draw(canvas)

    for index in range(6):
        x = 20 + (index % 3) * (CARD_WIDTH + 20)
        y = 20 + (index // 3) * (CARD_HEIGHT + 20)

        if index < len(cards):
            card = cards[index]
            card_id = str(card.get("id"))

            image = _download_image(card.get("image"))

            if image is None:
                image = Image.new(
                    "RGB",
                    (CARD_WIDTH, CARD_HEIGHT),
                    "#DDDDDD",
                )

            image = ImageOps.fit(
                image,
                (CARD_WIDTH, CARD_HEIGHT),
                method=Image.Resampling.LANCZOS,
            )

            if card_id not in owned_ids:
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
            legendary_x,
            legendary_y,
            legendary_x + CARD_WIDTH,
            legendary_y + CARD_HEIGHT,
        ),
        fill="#111111",
        outline="#4E0017",
        width=8,
    )

    draw.text(
        (
            legendary_x + CARD_WIDTH // 2,
            legendary_y + CARD_HEIGHT // 2,
        ),
        "LEGENDARY",
        fill="#D4AF37",
        anchor="mm",
    )

    label = (
        f"{collection.get('id')}  •  "
        f"{collection.get('name', 'Unknown Collection')}"
    )

    draw.rectangle(
        (0, canvas_height - 80, canvas_width, canvas_height),
        fill="white",
    )

    draw.text(
        (canvas_width // 2, canvas_height - 40),
        label,
        fill="#4E0017",
        anchor="mm",
    )

    output = io.BytesIO()
    canvas.save(output, format="PNG", optimize=True)
    output.seek(0)

    return output.getvalue()


async def build_collection_board(collection, owned_ids):
    collection_id = str(collection.get("id"))
    owned_ids = {str(card_id) for card_id in owned_ids}

    cache_key = (
        collection_id,
        tuple(sorted(owned_ids)),
    )

    cached = _COLLECTION_BOARD_CACHE.get(cache_key)

    if cached is not None:
        return cached

    loop = asyncio.get_running_loop()

    urls = [
        card.get("image")
        for card in get_collection_cards(collection_id)
        if card.get("image")
    ]

    await asyncio.gather(
        *(get_image(url) for url in urls)
    )

    image_bytes = await loop.run_in_executor(
        _IMAGE_EXECUTOR,
        _build_collection_board_sync,
        collection,
        owned_ids,
    )

    _COLLECTION_BOARD_CACHE[cache_key] = image_bytes

    return image_bytes


# ============================================================
# CREATE COLLECTION
# ============================================================

class Collection(commands.GroupCog, group_name="collection"):

    def __init__(self, bot):
        self.bot = bot
        self.active_views = []

    @app_commands.command(
        name="create",
        description="Register a new Magic Cabinet collection.",
    )
    @app_commands.describe(
        collection_id="Your manually assigned collection ID.",
        name="Collection name.",
        vault="Choose BB, GG, BG or EVENT.",
        series="Series name.",
        cover="Upload the collection cover image.",
        event_details="Optional event name, e.g. Christmas or Halloween.",
    )
    @app_commands.choices(
        vault=[
            app_commands.Choice(name="BB - Velvet Moon", value="BB"),
            app_commands.Choice(name="GG - Roseglass", value="GG"),
            app_commands.Choice(name="BG - Golden Thread", value="BG"),
            app_commands.Choice(name="EVENT - Special Events", value="EVENT"),
        ]
    )
    @app_commands.check(is_bot_owner)
    async def create(
        self,
        interaction: discord.Interaction,
        collection_id: str,
        name: str,
        vault: app_commands.Choice[str],
        series: str,
        cover: discord.Attachment,
        event_details: str | None = None,
    ):
        collection_id = collection_id.strip().upper()
        name = name.strip()
        series = series.strip()

        if not collection_id or not name or not series:
            await interaction.response.send_message(
                "Collection ID, name and series cannot be empty.",
                ephemeral=True,
            )
            return

        if len(collection_id) > 30:
            await interaction.response.send_message(
                "Collection ID cannot exceed 30 characters.",
                ephemeral=True,
            )
            return

        if len(name) > 100 or len(series) > 100:
            await interaction.response.send_message(
                "Collection name and series must be 100 characters or fewer.",
                ephemeral=True,
            )
            return

        if event_details and len(event_details) > 100:
            await interaction.response.send_message(
                "Event details must be 100 characters or fewer.",
                ephemeral=True,
            )
            return

        if not cover.content_type or not cover.content_type.startswith("image/"):
            await interaction.response.send_message(
                "Please upload a valid image for the cover.",
                ephemeral=True,
            )
            return

        if cover.size > 10 * 1024 * 1024:
            await interaction.response.send_message(
                "The cover image must be smaller than 10 MB.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)

        try:
            with get_connection() as connection:
                existing = connection.execute(
                    """
                    SELECT collection_id
                    FROM collections
                    WHERE collection_id = ?
                    """,
                    (collection_id,),
                ).fetchone()

                if existing:
                    await interaction.followup.send(
                        f"Collection `{collection_id}` already exists.",
                        ephemeral=True,
                    )
                    return

                connection.execute(
                    """
                    INSERT INTO collections (
                        collection_id,
                        name,
                        vault,
                        series,
                        cover_url,
                        event_details,
                        created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        collection_id,
                        name,
                        vault.value,
                        series,
                        cover.url,
                        event_details.strip() if event_details else None,
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )

            _COLLECTION_BOARD_CACHE.clear()

            embed = discord.Embed(
                title="✦ Collection Registered",
                description=(
                    f"**{name}**\n"
                    f"`{collection_id}`\n\n"
                    f"**Vault:** {vault.value}\n"
                    f"**Series:** {series}\n"
                    f"**Cover:** Saved\n"
                    f"**Event:** {event_details or 'None'}\n\n"
                    "You can now upload its regular cards using `/upload`."
                ),
                color=EMBED_COLOR,
            )

            embed.set_thumbnail(url=cover.url)

            await interaction.followup.send(
                embed=embed,
                ephemeral=True,
            )

        except Exception as error:
            print(f"[COLLECTION CREATE ERROR] {error!r}")

            await interaction.followup.send(
                "The collection could not be saved. Please check the bot logs.",
                ephemeral=True,
            )

    # ========================================================
    # BROWSE COLLECTIONS — PUBLIC
    # ========================================================

    @app_commands.command(
        name="browse",
        description="Browse the Magic Cabinet collections.",
    )
    async def browse(self, interaction: discord.Interaction):
        # PUBLIC COMMAND: no owner or administrator restriction.
        await interaction.response.defer()

        try:
            view = CollectionView(self.bot, interaction.user.id)
            self.active_views.append(view)

            page_collections = view.get_page_collections()
            image_bytes = await build_gallery(page_collections)

            file = discord.File(
                io.BytesIO(image_bytes),
                filename="collection_gallery.png",
            )

            total = len(view.get_filtered())

            if total:
                start = view.page * PAGE_SIZE + 1
                end = min((view.page + 1) * PAGE_SIZE, total)
                range_text = f"Collections **{start}–{end}**"
            else:
                range_text = "No collections found."

            embed = discord.Embed(
                title="The Collection",
                description=(
                    f"Page **1 / {view.page_count()}**\n"
                    f"{range_text}"
                ),
                color=EMBED_COLOR,
            )

            embed.set_image(url="attachment://collection_gallery.png")
            embed.set_footer(text="Select a collection to open it.")

            await interaction.followup.send(
                embeds=[
                    discord.Embed(
                        color=EMBED_COLOR,
                    ).set_image(url=HEADER_URL),
                    embed,
                    discord.Embed(
                        color=EMBED_COLOR,
                    ).set_image(url=DIVIDER_URL),
                ],
                file=file,
                view=view,
            )

        except Exception as error:
            print(f"[COLLECTION BROWSE ERROR] {error!r}")

            await interaction.followup.send(
                "The collection gallery could not be loaded.",
                ephemeral=True,
            )


# ============================================================
# MAIN VIEW
# ============================================================

class CollectionView(discord.ui.View):

    def __init__(self, bot, user_id, page=0, vault=None, status=None):
        super().__init__(timeout=None)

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
                "This collection menu belongs to another player.",
                ephemeral=True,
            )
            return False
        return True

    def get_filtered(self):
        return filtered_collections(
            vault=self.vault,
            status=self.status,
            owned_ids=self.owned_ids,
        )

    def page_count(self):
        return max(
            1,
            math.ceil(len(self.get_filtered()) / PAGE_SIZE),
        )

    def get_page_collections(self):
        collections = self.get_filtered()
        total_pages = max(1, math.ceil(len(collections) / PAGE_SIZE))

        self.page = max(0, min(self.page, total_pages - 1))

        start = self.page * PAGE_SIZE
        return collections[start:start + PAGE_SIZE]

    def refresh_components(self):
        self.clear_items()

        page_collections = self.get_page_collections()
        self.current_collections = page_collections

        if page_collections:
            options = [
                discord.SelectOption(
                    label=(
                        f"{item.get('id')} • "
                        f"{item.get('name', 'Collection')}"
                    )[:100],
                    value=str(item.get("id")),
                    description=(
                        f"{item.get('series', '')} • "
                        f"{item.get('vault', '')}"
                    )[:100],
                )
                for item in page_collections
            ]

            self.add_item(CollectionSelect(self, options))

        for vault_code, label in (
            ("BB", "🌙 BB"),
            ("GG", "🌹 GG"),
            ("BG", "🪡 BG"),
            ("EVENT", "🎉 Event"),
        ):
            button = VaultButton(self, vault_code, label)

            if self.vault == vault_code:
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
        if self.status:
            self.owned_ids = await asyncio.to_thread(
                get_owned_card_ids,
                self.user_id,
            )

        self.refresh_components()

        image_bytes = await build_gallery(self.current_collections)

        file = discord.File(
            io.BytesIO(image_bytes),
            filename="collection_gallery.png",
        )

        total = len(self.get_filtered())

        if total:
            start = self.page * PAGE_SIZE + 1
            end = min((self.page + 1) * PAGE_SIZE, total)
            range_text = f"Collections **{start}–{end}**"
        else:
            range_text = "No collections found."

        embed = discord.Embed(
            title="The Collection",
            description=(
                f"Page **{self.page + 1} / {self.page_count()}**\n"
                f"{range_text}"
            ),
            color=EMBED_COLOR,
        )

        embed.set_image(url="attachment://collection_gallery.png")
        embed.set_footer(text="Select a collection to open it.")

        await interaction.edit_original_response(
            embeds=[embed],
            attachments=[file],
            view=self,
        )


# ============================================================
# COLLECTION SELECT
# ============================================================

class CollectionSelect(discord.ui.Select):

    def __init__(self, parent_view, options):
        self.parent_view = parent_view

        super().__init__(
            placeholder="Open Collection",
            min_values=1,
            max_values=1,
            options=options,
            row=0,
        )

    async def callback(self, interaction):
        await interaction.response.defer(ephemeral=True)

        collection_id = self.values[0]
        collection = get_collection(collection_id)

        if collection is None:
            await interaction.followup.send(
                "Collection not found.",
                ephemeral=True,
            )
            return

        owned_ids = await asyncio.to_thread(
            get_owned_card_ids,
            interaction.user.id,
        )

        image_bytes = await build_collection_board(
            collection,
            owned_ids,
        )

        file = discord.File(
            io.BytesIO(image_bytes),
            filename="collection.png",
        )

        status, count = get_collection_status(
            collection_id,
            owned_ids,
        )

        description = (
            f"**{collection.get('id')}**\n"
            f"{collection.get('series', '')}\n"
        )

        if collection.get("event_details"):
            description += (
                f"🎉 **Event:** {collection['event_details']}\n"
            )

        description += (
            f"\n{status_emoji(status)} **{status}** • **{count}/6**"
        )

        embed = discord.Embed(
            title=collection.get("name", "Collection"),
            description=description,
            color=EMBED_COLOR,
        )

        embed.set_image(url="attachment://collection.png")

        await interaction.followup.send(
            embeds=[embed],
            files=[file],
            ephemeral=True,
        )


# ============================================================
# VAULT BUTTON
# ============================================================

class VaultButton(discord.ui.Button):

    def __init__(self, parent_view, vault_code, label):
        self.parent_view = parent_view
        self.vault_code = vault_code

        super().__init__(
            label=label,
            style=discord.ButtonStyle.secondary,
            row=1,
        )

    async def callback(self, interaction):
        await interaction.response.defer()

        if self.parent_view.vault == self.vault_code:
            self.parent_view.vault = None
        else:
            self.parent_view.vault = self.vault_code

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
                label="All Collections",
                value="ALL",
                default=current_status is None,
            ),
            discord.SelectOption(
                label="Completed",
                value="Completed",
                default=current_status == "Completed",
            ),
            discord.SelectOption(
                label="Ongoing",
                value="Ongoing",
                default=current_status == "Ongoing",
            ),
            discord.SelectOption(
                label="Unattended",
                value="Unattended",
                default=current_status == "Unattended",
            ),
        ]

        super().__init__(
            placeholder="Filter by Status",
            options=options,
            row=2,
        )

    async def callback(self, interaction):
        await interaction.response.defer()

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
            label="‹ Previous",
            style=discord.ButtonStyle.secondary,
            row=3,
        )

    async def callback(self, interaction):
        await interaction.response.defer()

        if self.parent_view.page > 0:
            self.parent_view.page -= 1

        await self.parent_view.refresh_message(interaction)


class NextButton(discord.ui.Button):

    def __init__(self, parent_view):
        self.parent_view = parent_view

        super().__init__(
            label="Next ›",
            style=discord.ButtonStyle.secondary,
            row=3,
        )

    async def callback(self, interaction):
        await interaction.response.defer()

        if self.parent_view.page < self.parent_view.page_count() - 1:
            self.parent_view.page += 1

        await self.parent_view.refresh_message(interaction)


# ============================================================
# SEARCH
# ============================================================

class CollectionSearchModal(discord.ui.Modal, title="Search Collection"):

    collection_id = discord.ui.TextInput(
        label="Collection ID",
        placeholder="Example: BB_1",
        required=True,
        max_length=30,
    )

    def __init__(self, parent_view):
        super().__init__()
        self.parent_view = parent_view

    async def on_submit(self, interaction):
        await interaction.response.defer(ephemeral=True)

        collection_id = str(self.collection_id).strip().upper()
        collection = get_collection(collection_id)

        if collection is None:
            await interaction.followup.send(
                f"Collection **{collection_id}** was not found.",
                ephemeral=True,
            )
            return

        owned_ids = await asyncio.to_thread(
            get_owned_card_ids,
            interaction.user.id,
        )

        image_bytes = await build_collection_board(
            collection,
            owned_ids,
        )

        file = discord.File(
            io.BytesIO(image_bytes),
            filename="collection.png",
        )

        status, count = get_collection_status(
            collection_id,
            owned_ids,
        )

        description = (
            f"**{collection.get('id')}**\n"
            f"{collection.get('series', '')}\n"
        )

        if collection.get("event_details"):
            description += (
                f"🎉 **Event:** {collection['event_details']}\n"
            )

        description += (
            f"\n{status_emoji(status)} **{status}** • **{count}/6**"
        )

        embed = discord.Embed(
            title=collection.get("name", "Collection"),
            description=description,
            color=EMBED_COLOR,
        )

        embed.set_image(url="attachment://collection.png")

        await interaction.followup.send(
            embeds=[embed],
            files=[file],
            ephemeral=True,
        )


class SearchButton(discord.ui.Button):

    def __init__(self, parent_view):
        self.parent_view = parent_view

        super().__init__(
            label="Search",
            emoji="🔎",
            style=discord.ButtonStyle.secondary,
            row=3,
        )

    async def callback(self, interaction):
        await interaction.response.send_modal(
            CollectionSearchModal(self.parent_view)
        )


# ============================================================
# ERROR HANDLING
# ============================================================

async def setup(bot):
    await bot.add_cog(Collection(bot))
