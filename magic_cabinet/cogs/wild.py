
"""Claim Legendary collection rewards."""

import asyncio
import logging
from datetime import datetime, timezone
import json
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands

from magic_cabinet.database import (
    get_connection,
    initialize_database,
)

from magic_cabinet.data.normal import CARDS as NORMAL_CARDS
from magic_cabinet.data.rare import CARDS as RARE_CARDS
from magic_cabinet.data.epic import CARDS as EPIC_CARDS
from magic_cabinet.data.limited import CARDS as LIMITED_CARDS


EMBED_COLOR = discord.Color.from_str("#4E0017")
GLIMMER_EMOTE = "<:glimmer:1554842064464773172>"
GLIMMER_REWARD = 100_000

VALID_VAULTS = {"BB", "GG", "BG", "EVENT"}

COLLECTIONS_FILE = (
    Path(__file__).resolve().parents[1]
    / "data"
    / "collections.json"
)

BASE_CARDS = (
    NORMAL_CARDS
    + RARE_CARDS
    + EPIC_CARDS
    + LIMITED_CARDS
)

BASE_RARITIES = (
    "★",
    "★★",
    "★★★",
    "★★★★",
)

logger = logging.getLogger(__name__)


# --------------------------------------------------
# DATABASE INITIALIZATION
# --------------------------------------------------

def initialize_wild_database():
    initialize_database()

    # Legendary cards are managed by /legendary upload.
    # This table is retained as a safety check for installations
    # where the uploader has not initialized it yet.

    with get_connection() as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS legendary_cards (
                card_id TEXT PRIMARY KEY,
                collection_id TEXT NOT NULL UNIQUE,
                rarity TEXT NOT NULL
                    CHECK (rarity = '★★★★★'),
                vault TEXT NOT NULL
                    CHECK (
                        vault IN ('BB', 'GG', 'BG', 'EVENT')
                    ),
                image_url TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)


# --------------------------------------------------
# COLLECTION DATA
# --------------------------------------------------

def get_collection_id(collection):
    return str(
        collection.get(
            "id",
            collection.get("collection_id", "")
        )
    ).strip().upper()


def load_collections():
    if not COLLECTIONS_FILE.exists():
        return []

    try:
        with COLLECTIONS_FILE.open(
            "r",
            encoding="utf-8",
        ) as file:
            data = json.load(file)

        if isinstance(data, dict):
            data = data.get("collections", [])

        return data if isinstance(data, list) else []

    except (OSError, json.JSONDecodeError):
        logger.exception(
            "Could not load collections.json."
        )
        return []


def get_collection_record(collection_id: str):
    """
    Find collection metadata.

    First checks the existing collections.json file.
    Then checks the Turso collections table so newly uploaded
    collections can also be used.
    """

    collection_id = collection_id.strip().upper()

    collections = load_collections()

    collection = next(
        (
            item for item in collections
            if get_collection_id(item) == collection_id
        ),
        None,
    )

    if collection is not None:
        return collection

    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT
                collection_id,
                name,
                vault,
                series
            FROM collections
            WHERE UPPER(collection_id) = ?
            LIMIT 1
            """,
            (collection_id,),
        ).fetchone()

    if row is None:
        return None

    return {
        "id": str(row["collection_id"]),
        "collection_id": str(row["collection_id"]),
        "name": row["name"] or collection_id,
        "vault": row["vault"],
        "series": row["series"],
    }


# --------------------------------------------------
# BASE CARD LOADING
# --------------------------------------------------

def get_collection_base_card_ids(collection_id: str) -> set[str]:
    """
    Get all unique base-card IDs belonging to a collection.

    Newly uploaded cards are read from Turso's cards table.
    Legacy Python cards remain supported.
    """

    collection_id = collection_id.strip().upper()

    card_ids = set()

    # ----------------------------------------------
    # Newly uploaded Turso cards
    # ----------------------------------------------

    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT card_id
            FROM cards
            WHERE UPPER(collection_id) = ?
              AND rarity IN (?, ?, ?, ?)
            """,
            (
                collection_id,
                *BASE_RARITIES,
            ),
        ).fetchall()

    for row in rows:
        card_ids.add(
            str(row["card_id"])
        )

    # ----------------------------------------------
    # Legacy Python cards
    # ----------------------------------------------

    for card in BASE_CARDS:

        card_collection_id = str(
            card.get("collection_id", "")
        ).strip().upper()

        if card_collection_id != collection_id:
            continue

        card_id = card.get("id")

        if card_id is not None:
            card_ids.add(
                str(card_id)
            )

    return card_ids


# --------------------------------------------------
# WILD CLAIM PROCESSING
# --------------------------------------------------

def process_wild_claim(
    user_id: int,
    collection_id: str,
):
    """Perform all Wild command database work in a worker thread."""

    collection_id = collection_id.strip().upper()

    collection = get_collection_record(
        collection_id
    )

    if collection is None:
        return {
            "status": "collection_missing",
        }

    vault = str(
        collection.get("vault", "")
    ).upper()

    if vault not in VALID_VAULTS:
        return {
            "status": "collection_missing",
        }

    # ----------------------------------------------
    # Find newly uploaded Legendary
    # ----------------------------------------------

    with get_connection() as connection:

        legendary_row = connection.execute(
            """
            SELECT
                card_id,
                collection_id,
                rarity,
                vault,
                image_url
            FROM legendary_cards
            WHERE UPPER(collection_id) = ?
            LIMIT 1
            """,
            (collection_id,),
        ).fetchone()

        if legendary_row is None:
            return {
                "status": "legendary_missing",
            }

        # EVENT is not a player-selectable Vault.
        # BB, GG and BG retain the existing selection requirement.

        if vault in {"BB", "GG", "BG"}:

            selected = connection.execute(
                """
                SELECT vault
                FROM player_vaults
                WHERE user_id = ?
                  AND vault = ?
                """,
                (
                    user_id,
                    vault,
                ),
            ).fetchone()

            if selected is None:
                return {
                    "status": "vault_missing",
                }

        rows = connection.execute(
            """
            SELECT card_id
            FROM bag
            WHERE user_id = ?
              AND quantity > 0
            """,
            (user_id,),
        ).fetchall()

    # ----------------------------------------------
    # Check six unique base cards
    # ----------------------------------------------

    collection_card_ids = get_collection_base_card_ids(
        collection_id
    )

    owned_ids = {
        str(row["card_id"])
        for row in rows
    }

    completed_ids = (
        collection_card_ids & owned_ids
    )

    count = len(completed_ids)

    if count < 6:
        return {
            "status": "incomplete",
            "count": count,
            "collection": collection,
        }

    # ----------------------------------------------
    # Prepare Legendary information
    # ----------------------------------------------

    legendary = {
        "id": str(legendary_row["card_id"]),
        "collection_id": str(
            legendary_row["collection_id"]
        ),
        "rarity": legendary_row["rarity"],
        "vault": legendary_row["vault"],
        "image": legendary_row["image_url"],
    }

    now = datetime.now(
        timezone.utc
    ).isoformat()

    # ----------------------------------------------
    # Atomic reward claim
    # ----------------------------------------------

    with get_connection() as connection:

        connection.execute(
            "BEGIN IMMEDIATE"
        )

        previous_claim = connection.execute(
            """
            SELECT claimed
            FROM collection_rewards
            WHERE user_id = ?
              AND collection_id = ?
            """,
            (
                user_id,
                collection_id,
            ),
        ).fetchone()

        if (
            previous_claim
            and int(previous_claim["claimed"]) == 1
        ):
            connection.rollback()

            return {
                "status": "already_claimed",
            }

        # Recheck the six-card requirement before granting.
        # This protects the claim from changes between checks.

        current_rows = connection.execute(
            """
            SELECT card_id
            FROM bag
            WHERE user_id = ?
              AND quantity > 0
            """,
            (user_id,),
        ).fetchall()

        current_owned_ids = {
            str(row["card_id"])
            for row in current_rows
        }

        current_count = len(
            collection_card_ids & current_owned_ids
        )

        if current_count < 6:
            connection.rollback()

            return {
                "status": "incomplete",
                "count": current_count,
                "collection": collection,
            }

        # Ensure balance exists.

        connection.execute(
            """
            INSERT INTO balances (
                user_id,
                glimmers
            )
            VALUES (?, 0)
            ON CONFLICT(user_id)
            DO NOTHING
            """,
            (user_id,),
        )

        # Save Legendary ownership.
        # The collection is unique per player in this table.

        try:

            connection.execute(
                """
                INSERT INTO player_legendary (
                    user_id,
                    collection_id,
                    legendary_id,
                    claimed_at
                )
                VALUES (?, ?, ?, ?)
                """,
                (
                    user_id,
                    collection_id,
                    legendary["id"],
                    now,
                ),
            )

        except Exception:
            connection.rollback()

            logger.exception(
                "Could not save Legendary ownership for user %s.",
                user_id,
            )

            raise

        # Mark the collection reward as claimed.

        connection.execute(
            """
            INSERT INTO collection_rewards (
                user_id,
                collection_id,
                claimed,
                claimed_at
            )
            VALUES (?, ?, 1, ?)
            ON CONFLICT(user_id, collection_id)
            DO UPDATE SET
                claimed = 1,
                claimed_at = excluded.claimed_at
            """,
            (
                user_id,
                collection_id,
                now,
            ),
        )

        # Award Glimmers.

        connection.execute(
            """
            UPDATE balances
            SET glimmers = glimmers + ?
            WHERE user_id = ?
            """,
            (
                GLIMMER_REWARD,
                user_id,
            ),
        )

        balance_row = connection.execute(
            """
            SELECT glimmers
            FROM balances
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()

        balance = int(
            balance_row["glimmers"]
        )

        connection.commit()

    return {
        "status": "success",
        "collection": collection,
        "legendary": legendary,
        "balance": balance,
    }


# --------------------------------------------------
# WILD COG
# --------------------------------------------------

class Wild(commands.Cog):

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(
        name="wild",
        description="Claim a completed collection's Legendary reward.",
    )
    @app_commands.describe(
        collection_id="The completed collection ID, such as BB_1."
    )
    async def wild(
        self,
        interaction: discord.Interaction,
        collection_id: str,
    ):

        user_id = interaction.user.id
        collection_id = collection_id.strip().upper()

        await interaction.response.defer(
            ephemeral=True,
            thinking=True,
        )

        try:

            result = await asyncio.to_thread(
                process_wild_claim,
                user_id,
                collection_id,
            )

            status = result["status"]

            # COLLECTION NOT FOUND

            if status == "collection_missing":

                await interaction.edit_original_response(
                    embed=discord.Embed(
                        description=(
                            f"Collection `{collection_id}` was not found."
                        ),
                        color=EMBED_COLOR,
                    )
                )
                return

            # LEGENDARY NOT UPLOADED

            if status == "legendary_missing":

                await interaction.edit_original_response(
                    embed=discord.Embed(
                        description=(
                            "The Legendary reward for this collection "
                            "has not been uploaded yet.\n\n"
                            "Please try again after its Legendary "
                            "card has been registered."
                        ),
                        color=EMBED_COLOR,
                    )
                )
                return

            # VAULT NOT SELECTED

            if status == "vault_missing":

                await interaction.edit_original_response(
                    embed=discord.Embed(
                        description=(
                            "You have not selected this collection's Vault."
                        ),
                        color=EMBED_COLOR,
                    )
                )
                return

            # COLLECTION INCOMPLETE

            if status == "incomplete":

                collection = result["collection"]

                await interaction.edit_original_response(
                    embed=discord.Embed(
                        description=(
                            f"**{collection.get('name', collection_id)}**\n"
                            f"Progress: **{result['count']}/6 Cards**\n\n"
                            "You need all six base cards before "
                            "claiming this reward."
                        ),
                        color=EMBED_COLOR,
                    )
                )
                return

            # ALREADY CLAIMED

            if status == "already_claimed":

                await interaction.edit_original_response(
                    embed=discord.Embed(
                        description=(
                            "You have already claimed this reward."
                        ),
                        color=EMBED_COLOR,
                    )
                )
                return

            # SUCCESS

            collection = result["collection"]
            legendary = result["legendary"]
            balance = result["balance"]

            embed = discord.Embed(
                description=(
                    "╭────────────── ✦ ──────────────╮\n"
                    "                 **THE REWARD IS YOURS**\n"
                    "╰────────────── ✦ ──────────────╯\n\n"
                    f"**{collection.get('name', collection_id)}** "
                    f"· `{collection_id}`\n\n"
                    f"✨ **Legendary:** `{legendary['id']}`\n"
                    f"◈ **Glimmers received:** "
                    f"{GLIMMER_EMOTE} **100,000**\n\n"
                    f"Your balance: {GLIMMER_EMOTE} **{balance:,}**\n\n"
                    "Your Legendary is saved to your profile.\n"
                    "This reward can only be claimed once."
                ),
                color=EMBED_COLOR,
            )

            if legendary.get("image"):
                embed.set_image(
                    url=legendary["image"]
                )

            await interaction.edit_original_response(
                embed=embed
            )

        except Exception:

            logger.exception(
                "[WILD ERROR] User %s, collection %s",
                user_id,
                collection_id,
            )

            await interaction.edit_original_response(
                content=(
                    "Something went wrong while claiming "
                    "your Legendary reward. Please try again."
                ),
                embed=None,
            )


# --------------------------------------------------
# SETUP
# --------------------------------------------------

async def setup(bot: commands.Bot):

    await asyncio.to_thread(
        initialize_wild_database
    )

    await bot.add_cog(
        Wild(bot)
    )
