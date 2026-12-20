
"""Magic Cabinet personal album."""

import asyncio
import json
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands

from magic_cabinet.database import get_connection

from magic_cabinet.data.normal import CARDS as NORMAL_CARDS
from magic_cabinet.data.rare import CARDS as RARE_CARDS
from magic_cabinet.data.epic import CARDS as EPIC_CARDS
from magic_cabinet.data.limited import CARDS as LIMITED_CARDS
from magic_cabinet.data.collections import COLLECTIONS as LEGACY_COLLECTIONS


# ── Album settings ─────────────────────────────────────

EMBED_COLOR = 0x4E0017
PAGE_SIZE = 8

ONGOING = "<:ongoing:1554879618199199804>"
UNCLAIMED = "<:rewardsu:1554880110811680798>"
CLAIMED = "<:cutepeach:1554880440534573108>"

HEADER_IMAGE = (
    "https://raw.githubusercontent.com/shibu246800/"
    "Yeosang-s-magic-cabinet-/refs/heads/main/"
    "magic_cabinet/cogs/profile/"
    "file_000000003db08211ad3ae967854e2c2a.png"
)

FOOTER_IMAGE = (
    "https://raw.githubusercontent.com/shibu246800/"
    "Yeosang-s-magic-cabinet-/refs/heads/main/"
    "magic_cabinet/cogs/profile/"
    "Untitled4_20261219174501.png"
)

VAULT_NAMES = {
    "BB": "VELVET MOON",
    "GG": "ROSEGLASS",
    "BG": "GOLDEN THREAD",
}

VALID_VAULTS = {"BB", "GG", "BG"}

# The six base-card slots. Legendary is not included.
BASE_RARITIES = {"★", "★★", "★★★", "★★★★"}

DATA_FILE = (
    Path(__file__).resolve().parents[1]
    / "data"
    / "collections.json"
)

ALL_CARDS = (
    NORMAL_CARDS
    + RARE_CARDS
    + EPIC_CARDS
    + LIMITED_CARDS
)


# ── Helpers ────────────────────────────────────────────

def _row_value(row, key, index):
    """Read a value from a DatabaseRow or tuple-like row."""
    try:
        return row[key]
    except (KeyError, IndexError, TypeError, ValueError):
        return row[index]


def _vault_from_collection_id(collection_id):
    return str(collection_id).split("_", 1)[0].upper()


def _legacy_card_map():
    """Build a lookup for cards stored in the original Python files."""

    result = {}

    for card in ALL_CARDS:
        try:
            card_id = str(card["id"])
            collection_id = str(card["collection_id"])
            rarity = card.get("stars", "")
        except (KeyError, TypeError, ValueError):
            continue

        if rarity not in BASE_RARITIES:
            continue

        legacy_collection = LEGACY_COLLECTIONS.get(
            collection_id,
            {},
        )

        vault = str(
            legacy_collection.get("vault")
            or _vault_from_collection_id(collection_id)
        ).upper()

        result[card_id] = {
            "collection_id": collection_id,
            "rarity": rarity,
            "vault": vault,
        }

    return result


LEGACY_CARD_MAP = _legacy_card_map()


# ── Collection data ────────────────────────────────────

def load_collections():
    """Load collection metadata from JSON and Turso."""

    collections_by_id = {}

    # Load existing legacy collection definitions.
    if DATA_FILE.exists():
        with DATA_FILE.open("r", encoding="utf-8") as file:
            data = json.load(file)

        if isinstance(data, dict):
            data = data.get("collections", [])

        if isinstance(data, list):
            for item in data:
                if not isinstance(item, dict):
                    continue

                collection_id = str(
                    item.get("id", item.get("collection_id", ""))
                ).strip()

                if not collection_id:
                    continue

                item = dict(item)
                item["id"] = collection_id

                item["vault"] = str(
                    item.get("vault")
                    or LEGACY_COLLECTIONS.get(
                        collection_id, {}
                    ).get("vault")
                    or _vault_from_collection_id(collection_id)
                ).upper()

                collections_by_id[collection_id] = item

    # Load database collections.
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT collection_id, name, vault, series
            FROM collections
            """
        ).fetchall()

    for row in rows:
        collection_id = str(
            _row_value(row, "collection_id", 0)
        )

        name = _row_value(row, "name", 1)
        vault = _row_value(row, "vault", 2)
        series = _row_value(row, "series", 3)

        if not collection_id:
            continue

        existing = collections_by_id.get(collection_id, {})

        collections_by_id[collection_id] = {
            **existing,
            "id": collection_id,
            "name": name or existing.get(
                "name", "Unnamed Collection"
            ),
            "series": series or existing.get("series", ""),
            "vault": str(
                vault
                or existing.get("vault")
                or _vault_from_collection_id(collection_id)
            ).upper(),
        }

    return sorted(
        collections_by_id.values(),
        key=lambda item: (
            {"BB": 0, "GG": 1, "BG": 2}.get(
                get_collection_vault(item), 3
            ),
            get_collection_id(item),
        ),
    )


def get_collection_id(collection):
    return str(
        collection.get(
            "id",
            collection.get("collection_id", "")
        )
    )


def get_collection_name(collection):
    return str(collection.get("name", "Unnamed Collection"))


def get_collection_vault(collection):
    collection_id = get_collection_id(collection)

    return str(
        collection.get("vault")
        or _vault_from_collection_id(collection_id)
    ).upper()


# ── Album database ─────────────────────────────────────

def get_player_progress(user_id):
    """
    Fetch owned cards, selected vaults and claimed rewards.

    Database card records take priority over legacy definitions.
    """

    with get_connection() as connection:

        # Owned card IDs.
        bag_rows = connection.execute(
            """
            SELECT card_id
            FROM bag
            WHERE user_id = ? AND quantity > 0
            """,
            (user_id,),
        ).fetchall()

        # Claimed collection rewards.
        claimed_rows = connection.execute(
            """
            SELECT collection_id
            FROM collection_rewards
            WHERE user_id = ? AND claimed = 1
            """,
            (user_id,),
        ).fetchall()

        # Player-selected vaults.
        vault_rows = connection.execute(
            """
            SELECT vault
            FROM player_vaults
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchall()

        owned_ids = {
            str(_row_value(row, "card_id", 0))
            for row in bag_rows
        }

        claimed_collections = {
            str(_row_value(row, "collection_id", 0))
            for row in claimed_rows
        }

        selected_vaults = {
            str(_row_value(row, "vault", 0)).upper()
            for row in vault_rows
        } & VALID_VAULTS

        database_card_map = {}
        database_card_ids = set()

        # Look up owned cards in Turso.
        if owned_ids:
            placeholders = ", ".join(
                "?" for _ in owned_ids
            )

            card_rows = connection.execute(
                f"""
                SELECT card_id, collection_id, rarity, vault
                FROM cards
                WHERE card_id IN ({placeholders})
                """,
                tuple(owned_ids),
            ).fetchall()

            for row in card_rows:
                card_id = str(
                    _row_value(row, "card_id", 0)
                )

                # Record every database card ID, including Legendary.
                # This prevents an ID collision from falling back to
                # an unrelated legacy base card.
                database_card_ids.add(card_id)

                rarity = _row_value(row, "rarity", 2)

                if rarity not in BASE_RARITIES:
                    continue

                collection_id = str(
                    _row_value(row, "collection_id", 1)
                )

                vault = str(
                    _row_value(row, "vault", 3)
                    or _vault_from_collection_id(collection_id)
                ).upper()

                database_card_map[card_id] = {
                    "collection_id": collection_id,
                    "rarity": rarity,
                    "vault": vault,
                }

    # Use legacy definitions only when the ID does not exist in Turso.
    card_map = {}

    for card_id in owned_ids:

        if card_id in database_card_ids:
            if card_id in database_card_map:
                card_map[card_id] = database_card_map[card_id]

        elif card_id in LEGACY_CARD_MAP:
            card_map[card_id] = LEGACY_CARD_MAP[card_id]

    return (
        owned_ids,
        claimed_collections,
        card_map,
        selected_vaults,
    )


# ── Player-specific collections ────────────────────────

def get_player_collections(collections, progress_data):
    """Show collections where the player owns at least one base card."""

    (
        owned_ids,
        claimed_collections,
        card_map,
        selected_vaults,
    ) = progress_data

    player_collection_ids = {
        card_map[card_id]["collection_id"]
        for card_id in owned_ids
        if (
            card_id in card_map
            and card_map[card_id]["vault"] in selected_vaults
        )
    }

    # Claimed collections remain visible.
    player_collection_ids.update(claimed_collections)

    return [
        collection
        for collection in collections
        if (
            get_collection_id(collection) in player_collection_ids
            and get_collection_vault(collection) in selected_vaults
        )
    ]


# ── Collection progress ─────────────────────────────────

def get_progress(collection_id, progress_data):
    """
    Calculate progress from unique owned base Card IDs.

    1–5 cards: Ongoing
    6 cards: Completed, reward unclaimed
    Reward claimed: 7/7
    """

    (
        owned_ids,
        claimed_collections,
        card_map,
        selected_vaults,
    ) = progress_data

    owned_count = len({
        card_id
        for card_id in owned_ids
        if (
            card_id in card_map
            and card_map[card_id]["collection_id"] == collection_id
            and card_map[card_id]["vault"] in selected_vaults
        )
    })

    owned_count = min(owned_count, 6)

    if collection_id in claimed_collections:
        return CLAIMED, 7, 7, "Completed · Reward Claimed"

    if owned_count >= 6:
        return UNCLAIMED, 6, 6, "Completed · Reward Unclaimed"

    return ONGOING, owned_count, 6, "Ongoing"


# ── Album embeds ───────────────────────────────────────

def build_album_embeds(page, collections, progress_data):
    """Build the three embeds: header, information and footer."""

    total_pages = max(
        1,
        (len(collections) + PAGE_SIZE - 1) // PAGE_SIZE,
    )

    page = max(0, min(page, total_pages - 1))

    start = page * PAGE_SIZE
    page_collections = collections[start:start + PAGE_SIZE]

    # 1. HEADER EMBED

    header_embed = discord.Embed(
        color=EMBED_COLOR,
    )

    header_embed.set_image(url=HEADER_IMAGE)

    # 2. COLLECTION INFORMATION EMBED

    info_embed = discord.Embed(
        description=(
            "*Your collections, gathered beneath the Cabinet's "
            "watchful pages, turn them to revive magic*˚⊹♡\n\n"
        ),
        color=EMBED_COLOR,
    )

    current_vault = None

    for collection in page_collections:

        collection_id = get_collection_id(collection)
        name = get_collection_name(collection)
        vault = get_collection_vault(collection)

        if vault != current_vault:
            current_vault = vault

            series_name = VAULT_NAMES.get(
                vault,
                vault or "OTHER COLLECTIONS",
            )

            info_embed.description += (
                f"__**{series_name}**__\n"
            )

        emoji, count, maximum, status = get_progress(
            collection_id,
            progress_data,
        )

        info_embed.description += (
            f"{emoji} **{name}** · "
            f"ID: `{collection_id}` · "
            f"{count}/{maximum} Cards\n"
        )

    # Status legend.

    info_embed.description += (
        "\n────────────────────────\n"
        f"{ONGOING} Ongoing\n"
        f"{UNCLAIMED} Completed · Reward Unclaimed\n"
        f"{CLAIMED} Completed · Reward Claimed\n"
        "\n╰─────── ⋆⋅☆⋅⋆ ───────╯"
    )

    info_embed.set_footer(
        text=f"Page {page + 1} / {total_pages}"
    )

    # 3. FOOTER EMBED

    footer_embed = discord.Embed(
        color=EMBED_COLOR,
    )

    footer_embed.set_image(url=FOOTER_IMAGE)

    return [
        header_embed,
        info_embed,
        footer_embed,
    ]


# ── Album refresh ──────────────────────────────────────

def load_player_album(user_id):
    """Reload collection metadata and player progress."""

    collections = load_collections()
    progress_data = get_player_progress(user_id)

    collections = get_player_collections(
        collections,
        progress_data,
    )

    return collections, progress_data


# ── Search modal ───────────────────────────────────────

class AlbumSearchModal(
    discord.ui.Modal,
    title="Search Your Album",
):

    collection_id = discord.ui.TextInput(
        label="Collection ID",
        placeholder="Example: BB_1",
        min_length=1,
        max_length=30,
        required=True,
    )

    def __init__(self, album_view):
        super().__init__()
        self.album_view = album_view

    async def on_submit(self, interaction: discord.Interaction):

        searched_id = self.collection_id.value.strip().upper()

        collections, progress_data = await asyncio.to_thread(
            load_player_album,
            interaction.user.id,
        )

        index = next(
            (
                i
                for i, collection in enumerate(collections)
                if get_collection_id(collection).upper()
                == searched_id
            ),
            None,
        )

        if index is None:
            await interaction.response.send_message(
                f"Collection `{searched_id}` was not found in your album.",
                ephemeral=True,
            )
            return

        self.album_view.collections = collections
        self.album_view.page = index // PAGE_SIZE
        self.album_view.update_buttons()

        embeds = build_album_embeds(
            self.album_view.page,
            self.album_view.collections,
            progress_data,
        )

        await interaction.response.edit_message(
            embeds=embeds,
            view=self.album_view,
        )


# ── Album buttons ──────────────────────────────────────

class AlbumView(discord.ui.View):

    def __init__(self, user_id, collections):
        super().__init__(timeout=180)

        self.user_id = user_id
        self.collections = collections
        self.page = 0

        self.update_buttons()

    def update_buttons(self):

        total_pages = max(
            1,
            (len(self.collections) + PAGE_SIZE - 1) // PAGE_SIZE,
        )

        self.page = max(
            0,
            min(self.page, total_pages - 1),
        )

        self.previous_button.disabled = self.page <= 0
        self.next_button.disabled = self.page >= total_pages - 1

    async def interaction_check(self, interaction: discord.Interaction):

        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "This album belongs to another player.",
                ephemeral=True,
            )
            return False

        return True

    async def refresh_album(self, interaction):

        collections, progress_data = await asyncio.to_thread(
            load_player_album,
            interaction.user.id,
        )

        self.collections = collections
        self.update_buttons()

        embeds = build_album_embeds(
            self.page,
            self.collections,
            progress_data,
        )

        await interaction.edit_original_response(
            embeds=embeds,
            view=self,
        )

    @discord.ui.button(
        label="‹ Previous",
        style=discord.ButtonStyle.secondary,
        row=0,
    )
    async def previous_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):

        await interaction.response.defer()

        self.page = max(0, self.page - 1)

        await self.refresh_album(interaction)

    @discord.ui.button(
        label="Next ›",
        style=discord.ButtonStyle.secondary,
        row=0,
    )
    async def next_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):

        await interaction.response.defer()

        self.page += 1

        await self.refresh_album(interaction)

    @discord.ui.button(
        label="Search",
        emoji="🔎",
        style=discord.ButtonStyle.primary,
        row=0,
    )
    async def search_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):

        await interaction.response.send_modal(
            AlbumSearchModal(self)
        )


# ── /album command ─────────────────────────────────────

class Album(commands.Cog):

    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(
        name="album",
        description="View your personal collection progress.",
    )
    async def album(self, interaction: discord.Interaction):

        await interaction.response.defer(thinking=True)

        try:
            collections, progress_data = await asyncio.to_thread(
                load_player_album,
                interaction.user.id,
            )

            view = AlbumView(
                interaction.user.id,
                collections,
            )

            embeds = build_album_embeds(
                view.page,
                collections,
                progress_data,
            )

            await interaction.followup.send(
                embeds=embeds,
                view=view,
            )

        except Exception:
            await interaction.followup.send(
                "The Cabinet could not load your album. Please try again.",
                ephemeral=True,
            )


async def setup(bot):
    await bot.add_cog(Album(bot))
