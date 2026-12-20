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
PAGE_SIZE = 10

ONGOING = "<:ongoing:1554879618199199804>"
UNCLAIMED = "<:rewardsu:1554880110811680798>"
CLAIMED = "<:cutepeach:1554880440534573108>"

# Updated Album header supplied by Agnes.
HEADER_IMAGE = (
    "https://raw.githubusercontent.com/shibu246800/"
    "Yeosang-s-magic-cabinet-/refs/heads/main/"
    "magic_cabinet/cogs/profile/"
    "file_0000000048e08211b16b6f022c6ff6f9.png"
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
    "EVENT": "EVENT COLLECTIONS",
}

VAULT_ORDER = {"BB": 0, "GG": 1, "BG": 2, "EVENT": 3}
VALID_VAULTS = {"BB", "GG", "BG"}
EVENT_VAULT = "EVENT"

BASE_RARITIES = {"★", "★★", "★★★", "★★★★"}
RARITY_ORDER = {"★": 0, "★★": 1, "★★★": 2, "★★★★": 3, "★★★★★": 4}
RARITY_NAMES = {
    "★": "Normal",
    "★★": "Rare",
    "★★★": "Epic",
    "★★★★": "Limited",
    "★★★★★": "Legendary",
}
RARITY_EMOTES = {
    "★": "<:silver_normal:1552761791606689933>",
    "★★": "<:sapphire_rare:1552761835587899513>",
    "★★★": "<:eclipse_epic:1552761873076850758>",
    "★★★★": "<:bloodrose_limited:1552761891472810144>",
    "★★★★★": "<:golden_legendary:1552761908652671056>",
}

DATA_FILE = (
    Path(__file__).resolve().parents[1]
    / "data"
    / "collections.json"
)

ALL_LEGACY_CARDS = (
    NORMAL_CARDS
    + RARE_CARDS
    + EPIC_CARDS
    + LIMITED_CARDS
)


# ── General helpers ────────────────────────────────────

def _row_value(row, key, index):
    """Read a value from a DatabaseRow or tuple-like row."""
    try:
        return row[key]
    except (KeyError, IndexError, TypeError, ValueError):
        return row[index]


def _vault_from_collection_id(collection_id):
    return str(collection_id).split("_", 1)[0].upper()


def get_collection_id(collection):
    return str(
        collection.get("id", collection.get("collection_id", ""))
    )


def get_collection_name(collection):
    return str(collection.get("name", "Unnamed Collection"))


def get_collection_vault(collection):
    collection_id = get_collection_id(collection)
    return str(
        collection.get("vault")
        or _vault_from_collection_id(collection_id)
    ).upper()


def _legacy_card_map():
    """Build metadata for cards retained in the original Python files."""
    result = {}

    for card in ALL_LEGACY_CARDS:
        try:
            card_id = str(card["id"])
            collection_id = str(card["collection_id"])
            rarity = card.get("stars", "")
        except (KeyError, TypeError, ValueError):
            continue

        if rarity not in BASE_RARITIES:
            continue

        legacy_collection = LEGACY_COLLECTIONS.get(collection_id, {})
        vault = str(
            legacy_collection.get("vault")
            or _vault_from_collection_id(collection_id)
        ).upper()

        result[card_id] = {
            "card_id": card_id,
            "collection_id": collection_id,
            "rarity": rarity,
            "vault": vault,
            "image_url": card.get("image", ""),
        }

    return result


LEGACY_CARD_MAP = _legacy_card_map()


def _legacy_cards_for_collection(collection_id):
    cards = []
    for card in ALL_LEGACY_CARDS:
        try:
            if str(card["collection_id"]) != str(collection_id):
                continue
            cards.append({
                "card_id": str(card["id"]),
                "rarity": card.get("stars", ""),
                "image_url": card.get("image", ""),
            })
        except (KeyError, TypeError, ValueError):
            continue
    return cards


def _collection_is_available(collection_vault, selected_vaults):
    """Event collections are independent of the player's normal vault picks."""
    vault = str(collection_vault).upper()
    return vault == EVENT_VAULT or vault in selected_vaults


# ── Collection data ────────────────────────────────────

def load_collections():
    """Load collection metadata from JSON and Turso."""
    collections_by_id = {}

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
                    or LEGACY_COLLECTIONS.get(collection_id, {}).get("vault")
                    or _vault_from_collection_id(collection_id)
                ).upper()
                collections_by_id[collection_id] = item

    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT collection_id, name, vault, series
            FROM collections
            """
        ).fetchall()

    for row in rows:
        collection_id = str(_row_value(row, "collection_id", 0))
        if not collection_id:
            continue

        name = _row_value(row, "name", 1)
        vault = _row_value(row, "vault", 2)
        series = _row_value(row, "series", 3)
        existing = collections_by_id.get(collection_id, {})

        collections_by_id[collection_id] = {
            **existing,
            "id": collection_id,
            "name": name or existing.get("name", "Unnamed Collection"),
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
            VAULT_ORDER.get(get_collection_vault(item), 9),
            get_collection_id(item),
        ),
    )


# ── Album database ─────────────────────────────────────

def get_player_progress(user_id):
    """
    Fetch owned card IDs, claimed rewards and selected normal vaults.

    Cards whose collection vault is EVENT are handled independently from
    BB/GG/BG selection. Database card definitions take priority over legacy
    Python definitions.
    """
    with get_connection() as connection:
        bag_rows = connection.execute(
            """
            SELECT card_id
            FROM bag
            WHERE user_id = ? AND quantity > 0
            """,
            (user_id,),
        ).fetchall()

        claimed_rows = connection.execute(
            """
            SELECT collection_id
            FROM collection_rewards
            WHERE user_id = ? AND claimed = 1
            """,
            (user_id,),
        ).fetchall()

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

        if owned_ids:
            placeholders = ", ".join("?" for _ in owned_ids)
            card_rows = connection.execute(
                f"""
                SELECT card_id, collection_id, rarity, vault
                FROM cards
                WHERE card_id IN ({placeholders})
                """,
                tuple(owned_ids),
            ).fetchall()

            for row in card_rows:
                card_id = str(_row_value(row, "card_id", 0))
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
                    "card_id": card_id,
                    "collection_id": collection_id,
                    "rarity": rarity,
                    "vault": vault,
                }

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


def get_player_collections(collections, progress_data, vault_filter="ALL"):
    """Show collections in which the player owns a base card or claimed reward."""
    owned_ids, claimed_collections, card_map, selected_vaults = progress_data

    player_collection_ids = {
        card_map[card_id]["collection_id"]
        for card_id in owned_ids
        if card_id in card_map
    }
    player_collection_ids.update(claimed_collections)

    available = []
    for collection in collections:
        collection_id = get_collection_id(collection)
        vault = get_collection_vault(collection)

        if collection_id not in player_collection_ids:
            continue

        if not _collection_is_available(vault, selected_vaults):
            continue

        if vault_filter == "ALL":
            pass
        elif vault != vault_filter:
            continue

        available.append(collection)

    return available


# ── Collection progress ─────────────────────────────────

def get_progress(collection_id, progress_data):
    """Calculate progress using unique owned base-card IDs."""
    owned_ids, claimed_collections, card_map, _selected_vaults = progress_data

    owned_count = len({
        card_id
        for card_id in owned_ids
        if (
            card_id in card_map
            and card_map[card_id]["collection_id"] == collection_id
        )
    })
    owned_count = min(owned_count, 6)

    if collection_id in claimed_collections:
        return CLAIMED, 7, 7, "Completed · Reward Claimed"

    if owned_count >= 6:
        return UNCLAIMED, 6, 6, "Completed · Reward Unclaimed"

    return ONGOING, owned_count, 6, "Ongoing"


# ── Card detail data ───────────────────────────────────

def get_collection_card_details(collection_id, user_id):
    """Return every database/legacy card in a collection and ownership state."""
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT card_id, rarity, image_url, vault
            FROM cards
            WHERE collection_id = ?
            """,
            (collection_id,),
        ).fetchall()

        bag_rows = connection.execute(
            """
            SELECT card_id, quantity
            FROM bag
            WHERE user_id = ? AND quantity > 0
            """,
            (user_id,),
        ).fetchall()

    owned_quantities = {
        str(_row_value(row, "card_id", 0)): int(
            _row_value(row, "quantity", 1) or 0
        )
        for row in bag_rows
    }

    cards_by_id = {}
    for row in rows:
        card_id = str(_row_value(row, "card_id", 0))
        cards_by_id[card_id] = {
            "card_id": card_id,
            "rarity": _row_value(row, "rarity", 1) or "",
            "image_url": _row_value(row, "image_url", 2) or "",
            "vault": str(_row_value(row, "vault", 3) or "").upper(),
        }

    for card in _legacy_cards_for_collection(collection_id):
        cards_by_id.setdefault(card["card_id"], card)

    cards = list(cards_by_id.values())
    cards.sort(
        key=lambda card: (
            RARITY_ORDER.get(card.get("rarity", ""), 99),
            int(card["card_id"]) if str(card["card_id"]).isdigit() else 0,
        )
    )

    for card in cards:
        card["quantity"] = owned_quantities.get(str(card["card_id"]), 0)

    # The collection format has seven slots. If an older collection has no
    # Legendary record in the database yet, show an explicit empty slot.
    if not any(card.get("rarity") == "★★★★★" for card in cards):
        cards.append({
            "card_id": "LEGENDARY",
            "rarity": "★★★★★",
            "image_url": "",
            "quantity": 0,
            "placeholder": True,
        })

    return cards[:7]


def build_collection_detail_embeds(collection, cards, progress_data):
    """Build a private detail page containing all seven card slots."""
    collection_id = get_collection_id(collection)
    name = get_collection_name(collection)
    vault = get_collection_vault(collection)
    emoji, count, maximum, status = get_progress(
        collection_id,
        progress_data,
    )

    intro = discord.Embed(
        title=name,
        description=(
            f"**{VAULT_NAMES.get(vault, vault)}**\n"
            f"Collection ID: `{collection_id}`\n\n"
            f"{emoji} **{status}** · **{count}/{maximum}** "
            f"{'Cards' if maximum == 6 else 'with reward'}\n\n"
            "Your collection's seven cards are recorded below."
        ),
        color=EMBED_COLOR,
    )
    intro.set_image(url=HEADER_IMAGE)
    embeds = [intro]

    for index, card in enumerate(cards, start=1):
        rarity = card.get("rarity", "")
        rarity_name = RARITY_NAMES.get(rarity, "Card")
        rarity_emoji = RARITY_EMOTES.get(rarity, "✦")
        is_legendary = rarity == "★★★★★"
        quantity = int(card.get("quantity", 0) or 0)
        is_placeholder = card.get("placeholder", False)

        if is_placeholder:
            ownership = "Not uploaded yet"
            card_title = "Legendary reward slot"
        elif quantity > 0:
            ownership = f"Owned · ×{quantity}"
            card_title = f"Card ID: {card['card_id']}"
        else:
            ownership = "Not Owned"
            card_title = f"Card ID: {card['card_id']}"

        embed = discord.Embed(
            title=f"{index}. {rarity_name}",
            description=(
                f"{rarity_emoji} **{rarity_name}**\n"
                f"{card_title}\n"
                f"**Status:** {ownership}"
            ),
            color=EMBED_COLOR,
        )

        image_url = card.get("image_url")
        if image_url:
            embed.set_thumbnail(url=image_url)

        if is_legendary:
            embed.set_footer(text="Legendary · Collection completion reward")
        else:
            embed.set_footer(text="Base collection card")

        embeds.append(embed)

    return embeds


# ── Album embeds ───────────────────────────────────────

def build_album_embeds(page, collections, progress_data, vault_filter="ALL"):
    """Build the Album header, collection list and footer embeds."""
    total_pages = max(
        1,
        (len(collections) + PAGE_SIZE - 1) // PAGE_SIZE,
    )
    page = max(0, min(page, total_pages - 1))

    start = page * PAGE_SIZE
    page_collections = collections[start:start + PAGE_SIZE]

    header_embed = discord.Embed(color=EMBED_COLOR)
    header_embed.set_image(url=HEADER_IMAGE)

    filter_label = (
        "All selected vaults + Events"
        if vault_filter == "ALL"
        else VAULT_NAMES.get(vault_filter, vault_filter)
    )

    info_embed = discord.Embed(
        description=(
            "*Your collections, gathered beneath the Cabinet's "
            "watchful pages, turn them to revive magic*˚⊹♡\n\n"
            f"**Viewing:** {filter_label}\n\n"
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
            series_name = VAULT_NAMES.get(vault, vault or "OTHER COLLECTIONS")
            info_embed.description += f"\n__**{series_name}**__\n"

        emoji, count, maximum, _status = get_progress(
            collection_id,
            progress_data,
        )
        info_embed.description += (
            f"{emoji} **{name}** · "
            f"ID: `{collection_id}` · "
            f"{count}/{maximum} Cards\n"
        )

    if not page_collections:
        info_embed.description += (
            "*No started collections are available in this selection yet.*"
        )

    info_embed.set_footer(text=f"Page {page + 1} / {total_pages}")

    footer_embed = discord.Embed(color=EMBED_COLOR)
    footer_embed.set_image(url=FOOTER_IMAGE)

    return [header_embed, info_embed, footer_embed]


# ── Refresh helpers ────────────────────────────────────

def load_player_album(user_id, vault_filter="ALL"):
    """Reload metadata and live player progress."""
    collections = load_collections()
    progress_data = get_player_progress(user_id)
    collections = get_player_collections(
        collections,
        progress_data,
        vault_filter=vault_filter,
    )
    return collections, progress_data


# ── Collection picker (ephemeral) ──────────────────────

class CollectionPickerSelect(discord.ui.Select):
    def __init__(self, album_view):
        self.album_view = album_view
        start = album_view.page * PAGE_SIZE
        page_collections = album_view.collections[start:start + PAGE_SIZE]

        options = []
        for collection in page_collections:
            collection_id = get_collection_id(collection)
            name = get_collection_name(collection)
            emoji, count, maximum, _status = get_progress(
                collection_id,
                album_view.progress_data,
            )
            options.append(
                discord.SelectOption(
                    label=name[:100],
                    value=collection_id[:100],
                    description=f"{count}/{maximum} cards · {collection_id}"[:100],
                    emoji="📖",
                )
            )

        if not options:
            options = [
                discord.SelectOption(
                    label="No collections on this page",
                    value="__none__",
                    description="Start collecting cards to unlock entries.",
                )
            ]

        super().__init__(
            placeholder="Choose a collection from this page...",
            min_values=1,
            max_values=1,
            options=options,
            disabled=not page_collections,
        )

    async def callback(self, interaction: discord.Interaction):
        collection_id = self.values[0]
        if collection_id == "__none__":
            await interaction.response.send_message(
                "There are no collections to view on this page.",
                ephemeral=True,
            )
            return

        await interaction.response.defer()
        collections, progress_data = await asyncio.to_thread(
            load_player_album,
            interaction.user.id,
            self.album_view.vault_filter,
        )
        collection = next(
            (
                item for item in collections
                if get_collection_id(item) == collection_id
            ),
            None,
        )

        if collection is None:
            await interaction.edit_original_response(
                content="That collection is no longer available in your album.",
                embeds=[],
                view=None,
            )
            return

        cards = await asyncio.to_thread(
            get_collection_card_details,
            collection_id,
            interaction.user.id,
        )
        embeds = build_collection_detail_embeds(
            collection,
            cards,
            progress_data,
        )
        await interaction.edit_original_response(
            content=None,
            embeds=embeds,
            view=CollectionDetailView(self.album_view),
        )


class CollectionPickerView(discord.ui.View):
    def __init__(self, album_view):
        super().__init__(timeout=180)
        self.album_view = album_view
        self.add_item(CollectionPickerSelect(album_view))

    async def interaction_check(self, interaction: discord.Interaction):
        if interaction.user.id != self.album_view.user_id:
            await interaction.response.send_message(
                "This album belongs to another player.",
                ephemeral=True,
            )
            return False
        return True


class CollectionDetailView(discord.ui.View):
    def __init__(self, album_view):
        super().__init__(timeout=180)
        self.album_view = album_view

    @discord.ui.button(
        label="‹ Back to Collections",
        style=discord.ButtonStyle.secondary,
    )
    async def back_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        await interaction.response.defer()
        collections, progress_data = await asyncio.to_thread(
            load_player_album,
            interaction.user.id,
            self.album_view.vault_filter,
        )
        self.album_view.collections = collections
        self.album_view.progress_data = progress_data
        self.album_view.update_buttons()

        await interaction.edit_original_response(
            content="Choose a collection from your current Album page.",
            embeds=[],
            view=CollectionPickerView(self.album_view),
        )

    async def interaction_check(self, interaction: discord.Interaction):
        if interaction.user.id != self.album_view.user_id:
            await interaction.response.send_message(
                "This private collection view belongs to another player.",
                ephemeral=True,
            )
            return False
        return True


# ── Vault filter picker (ephemeral) ─────────────────────

class VaultFilterSelect(discord.ui.Select):
    def __init__(self, album_view):
        self.album_view = album_view
        options = [
            discord.SelectOption(
                label="All selected vaults + Events",
                value="ALL",
                description="Show all collections available to you.",
            ),
            discord.SelectOption(
                label="BB · Velvet Moon",
                value="BB",
                description="Show your started BB collections.",
            ),
            discord.SelectOption(
                label="GG · Roseglass",
                value="GG",
                description="Show your started GG collections.",
            ),
            discord.SelectOption(
                label="BG · Golden Thread",
                value="BG",
                description="Show your started BG collections.",
            ),
            discord.SelectOption(
                label="EVENT",
                value="EVENT",
                description="Show your started Event collections.",
            ),
        ]
        super().__init__(
            placeholder="Choose a vault to display...",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer()
        self.album_view.vault_filter = self.values[0]
        collections, progress_data = await asyncio.to_thread(
            load_player_album,
            interaction.user.id,
            self.album_view.vault_filter,
        )
        self.album_view.collections = collections
        self.album_view.progress_data = progress_data
        self.album_view.page = 0
        self.album_view.update_buttons()

        if self.album_view.message:
            embeds = build_album_embeds(
                self.album_view.page,
                self.album_view.collections,
                self.album_view.progress_data,
                self.album_view.vault_filter,
            )
            await self.album_view.message.edit(
                embeds=embeds,
                view=self.album_view,
            )

        await interaction.edit_original_response(
            content="Your Album filter has been updated.",
            embeds=[],
            view=None,
        )


class VaultFilterView(discord.ui.View):
    def __init__(self, album_view):
        super().__init__(timeout=120)
        self.album_view = album_view
        self.add_item(VaultFilterSelect(album_view))

    async def interaction_check(self, interaction: discord.Interaction):
        if interaction.user.id != self.album_view.user_id:
            await interaction.response.send_message(
                "This album belongs to another player.",
                ephemeral=True,
            )
            return False
        return True


# ── Search modal ───────────────────────────────────────

class AlbumSearchModal(discord.ui.Modal, title="Search Your Album"):
    collection_id = discord.ui.TextInput(
        label="Collection ID",
        placeholder="Example: BB_1 or EVENT_1",
        min_length=1,
        max_length=30,
        required=True,
    )

    def __init__(self, album_view):
        super().__init__()
        self.album_view = album_view

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer()
        searched_id = self.collection_id.value.strip().upper()

        all_collections, progress_data = await asyncio.to_thread(
            load_player_album,
            interaction.user.id,
            "ALL",
        )
        found = next(
            (
                item for item in all_collections
                if get_collection_id(item).upper() == searched_id
            ),
            None,
        )

        if found is None:
            await interaction.followup.send(
                f"Collection `{searched_id}` was not found in your album.",
                ephemeral=True,
            )
            return

        self.album_view.vault_filter = get_collection_vault(found)
        self.album_view.collections, self.album_view.progress_data = (
            await asyncio.to_thread(
                load_player_album,
                interaction.user.id,
                self.album_view.vault_filter,
            )
        )
        index = next(
            i for i, item in enumerate(self.album_view.collections)
            if get_collection_id(item).upper() == searched_id
        )
        self.album_view.page = index // PAGE_SIZE
        self.album_view.update_buttons()

        embeds = build_album_embeds(
            self.album_view.page,
            self.album_view.collections,
            self.album_view.progress_data,
            self.album_view.vault_filter,
        )
        if self.album_view.message:
            await self.album_view.message.edit(
                embeds=embeds,
                view=self.album_view,
            )


# ── Main Album view ────────────────────────────────────

class AlbumView(discord.ui.View):
    def __init__(self, user_id, collections, progress_data, vault_filter="ALL"):
        super().__init__(timeout=180)
        self.user_id = user_id
        self.collections = collections
        self.progress_data = progress_data
        self.vault_filter = vault_filter
        self.page = 0
        self.message = None
        self.update_buttons()

    def update_buttons(self):
        total_pages = max(
            1,
            (len(self.collections) + PAGE_SIZE - 1) // PAGE_SIZE,
        )
        self.page = max(0, min(self.page, total_pages - 1))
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
        self.collections, self.progress_data = await asyncio.to_thread(
            load_player_album,
            self.user_id,
            self.vault_filter,
        )
        self.update_buttons()

        embeds = build_album_embeds(
            self.page,
            self.collections,
            self.progress_data,
            self.vault_filter,
        )
        if self.message:
            await self.message.edit(embeds=embeds, view=self)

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
        await interaction.response.send_modal(AlbumSearchModal(self))

    @discord.ui.button(
        label="View Collection",
        emoji="📖",
        style=discord.ButtonStyle.success,
        row=1,
    )
    async def view_collection_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        await interaction.response.send_message(
            "Choose a collection from this page.",
            view=CollectionPickerView(self),
            ephemeral=True,
        )

    @discord.ui.button(
        label="Sort",
        emoji="🗂️",
        style=discord.ButtonStyle.secondary,
        row=1,
    )
    async def sort_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        await interaction.response.send_message(
            "Choose which vault to display.",
            view=VaultFilterView(self),
            ephemeral=True,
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
                "ALL",
            )

            view = AlbumView(
                interaction.user.id,
                collections,
                progress_data,
            )
            embeds = build_album_embeds(
                view.page,
                collections,
                progress_data,
                view.vault_filter,
            )

            message = await interaction.followup.send(
                embeds=embeds,
                view=view,
                wait=True,
            )
            view.message = message

        except Exception:
            await interaction.followup.send(
                "The Cabinet could not load your album. Please try again.",
                ephemeral=True,
            )


async def setup(bot):
    await bot.add_cog(Album(bot))
