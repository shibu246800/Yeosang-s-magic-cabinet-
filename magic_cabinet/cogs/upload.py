
"""Yeosang's Magic Cabinet — Regular Card Upload."""

import io
import os
from datetime import datetime, timezone
from urllib.parse import quote

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands
from PIL import Image

from magic_cabinet.database import get_connection


# ============================================================
# CONFIGURATION
# ============================================================

OWNER_ID = 986907099617452032

BUCKET = "magic-cabinet-cards"
MAX_FILE_SIZE = 10 * 1024 * 1024

VAULTS = ("BB", "GG", "BG")

RARITY_LIMITS = {
    "★": 2,
    "★★": 1,
    "★★★": 1,
    "★★★★": 2,
}

IMAGE_FORMATS = {
    "JPEG": (".jpg", "image/jpeg"),
    "PNG": (".png", "image/png"),
    "WEBP": (".webp", "image/webp"),
    "GIF": (".gif", "image/gif"),
}


# ============================================================
# SUPABASE HELPERS
# ============================================================

def get_supabase_config():
    url = os.getenv("SUPABASE_URL", "").rstrip("/")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")

    if not url or not key:
        raise RuntimeError(
            "SUPABASE_URL or SUPABASE_SERVICE_ROLE_KEY is missing."
        )

    return url, key


def storage_headers(key, content_type=None):
    headers = {
        "apikey": key,
        "Authorization": f"Bearer {key}",
    }

    if content_type:
        headers["Content-Type"] = content_type

    return headers


async def upload_to_supabase(vault, collection_id, card_id, image_bytes):
    url, key = get_supabase_config()

    # The filename extension is determined from the verified image format.
    with Image.open(io.BytesIO(image_bytes)) as image:
        image_format = image.format

    if image_format not in IMAGE_FORMATS:
        raise ValueError("Unsupported image format.")

    extension, content_type = IMAGE_FORMATS[image_format]

    object_path = (
        f"{vault}/{collection_id}/{card_id}{extension}"
    )

    encoded_path = quote(object_path, safe="/")

    upload_url = (
        f"{url}/storage/v1/object/"
        f"{BUCKET}/{encoded_path}"
    )

    headers = storage_headers(key, content_type)

    timeout = aiohttp.ClientTimeout(total=60)

    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(
            upload_url,
            data=image_bytes,
            headers=headers,
        ) as response:

            response_text = await response.text()

            if response.status not in (200, 201):
                raise RuntimeError(
                    f"Supabase upload failed "
                    f"({response.status}): {response_text[:500]}"
                )

    public_url = (
        f"{url}/storage/v1/object/public/"
        f"{BUCKET}/{encoded_path}"
    )

    return object_path, public_url, content_type


async def delete_supabase_object(object_path):
    """Best-effort cleanup if the database insert fails."""

    url, key = get_supabase_config()

    delete_url = (
        f"{url}/storage/v1/object/{BUCKET}"
    )

    headers = storage_headers(key)
    timeout = aiohttp.ClientTimeout(total=30)

    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.delete(
            delete_url,
            json={"prefixes": [object_path]},
            headers=headers,
        ) as response:

            if response.status not in (200, 204):
                details = await response.text()
                raise RuntimeError(
                    f"Storage cleanup failed "
                    f"({response.status}): {details[:300]}"
                )


# ============================================================
# IMAGE VALIDATION
# ============================================================

def validate_image(image_bytes):
    if not image_bytes:
        raise ValueError("The uploaded file is empty.")

    if len(image_bytes) > MAX_FILE_SIZE:
        raise ValueError("The image must be 10 MB or smaller.")

    try:
        with Image.open(io.BytesIO(image_bytes)) as image:
            image_format = image.format
            image.verify()

        if image_format not in IMAGE_FORMATS:
            raise ValueError(
                "Only JPG, PNG, WEBP and GIF images are supported."
            )

    except ValueError:
        raise

    except Exception as error:
        raise ValueError(
            "The attachment is not a valid image."
        ) from error

    return image_format


# ============================================================
# DATABASE VALIDATION
# ============================================================

def check_card_registration(card_id, collection_id, vault, rarity):
    """Validate the collection, card ID and remaining rarity slots."""

    with get_connection() as connection:

        collection = connection.execute(
            """
            SELECT collection_id, name, vault
            FROM collections
            WHERE UPPER(collection_id) = ?
            """,
            (collection_id,),
        ).fetchone()

        if not collection:
            raise ValueError(
                f"Collection `{collection_id}` is not registered "
                "in the database."
            )

        if str(collection["vault"]).upper() != vault:
            raise ValueError(
                f"This collection belongs to the "
                f"{collection['vault']} vault, not {vault}."
            )

        existing = connection.execute(
            """
            SELECT card_id
            FROM cards
            WHERE card_id = ?
            """,
            (card_id,),
        ).fetchone()

        if existing:
            raise ValueError(
                f"Card ID `{card_id}` is already registered."
            )

        total = connection.execute(
            """
            SELECT COUNT(*) AS total
            FROM cards
            WHERE UPPER(collection_id) = ?
            """,
            (collection_id,),
        ).fetchone()["total"]

        if total >= 6:
            raise ValueError(
                "This collection already has all six regular cards."
            )

        rarity_count = connection.execute(
            """
            SELECT COUNT(*) AS total
            FROM cards
            WHERE UPPER(collection_id) = ?
              AND rarity = ?
            """,
            (collection_id, rarity),
        ).fetchone()["total"]

        if rarity_count >= RARITY_LIMITS[rarity]:
            raise ValueError(
                f"This collection already has its maximum "
                f"number of {rarity} cards."
            )

        return {
            "name": collection["name"],
            "vault": collection["vault"],
        }


def save_card_metadata(
    card_id,
    collection_id,
    rarity,
    vault,
    image_url,
):
    """Recheck uniqueness and save the card metadata."""

    with get_connection() as connection:

        collection = connection.execute(
            """
            SELECT collection_id, vault
            FROM collections
            WHERE UPPER(collection_id) = ?
            """,
            (collection_id,),
        ).fetchone()

        if not collection:
            raise ValueError(
                "The collection no longer exists."
            )

        if str(collection["vault"]).upper() != vault:
            raise ValueError(
                "The collection vault changed during upload."
            )

        existing = connection.execute(
            """
            SELECT card_id
            FROM cards
            WHERE card_id = ?
            """,
            (card_id,),
        ).fetchone()

        if existing:
            raise ValueError(
                f"Card ID `{card_id}` was registered during upload."
            )

        total = connection.execute(
            """
            SELECT COUNT(*) AS total
            FROM cards
            WHERE UPPER(collection_id) = ?
            """,
            (collection_id,),
        ).fetchone()["total"]

        if total >= 6:
            raise ValueError(
                "This collection already has six regular cards."
            )

        rarity_count = connection.execute(
            """
            SELECT COUNT(*) AS total
            FROM cards
            WHERE UPPER(collection_id) = ?
              AND rarity = ?
            """,
            (collection_id, rarity),
        ).fetchone()["total"]

        if rarity_count >= RARITY_LIMITS[rarity]:
            raise ValueError(
                f"The maximum number of {rarity} cards has been reached."
            )

        connection.execute(
            """
            INSERT INTO cards (
                card_id,
                collection_id,
                rarity,
                vault,
                image_url,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                card_id,
                collection_id,
                rarity,
                vault,
                image_url,
                datetime.now(timezone.utc).isoformat(),
            ),
        )


# ============================================================
# OWNER CHECK
# ============================================================

async def is_bot_owner(interaction: discord.Interaction) -> bool:
    if interaction.user.id != OWNER_ID:
        if not interaction.response.is_done():
            await interaction.response.send_message(
                "🔒 Only the bot owner can upload cards.",
                ephemeral=True,
            )

        return False

    return True


# ============================================================
# UPLOAD COG
# ============================================================

class Upload(commands.Cog):

    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(
        name="upload",
        description="Upload a regular Magic Cabinet card.",
    )
    @app_commands.describe(
        card_pic="The card artwork.",
        card_id="Your manually assigned numeric card ID.",
        collection_id="The collection this card belongs to.",
        rarity="Choose the card rarity.",
        vault="Choose the collection vault.",
    )
    @app_commands.choices(
        rarity=[
            app_commands.Choice(name="Normal ★", value="★"),
            app_commands.Choice(name="Rare ★★", value="★★"),
            app_commands.Choice(name="Epic ★★★", value="★★★"),
            app_commands.Choice(name="Limited ★★★★", value="★★★★"),
        ],
        vault=[
            app_commands.Choice(name="BB - Velvet Moon", value="BB"),
            app_commands.Choice(name="GG - Roseglass", value="GG"),
            app_commands.Choice(name="BG - Golden Thread", value="BG"),
        ],
    )
    @app_commands.check(is_bot_owner)
    async def upload(
        self,
        interaction: discord.Interaction,
        card_pic: discord.Attachment,
        card_id: int,
        collection_id: str,
        rarity: app_commands.Choice[str],
        vault: app_commands.Choice[str],
    ):

        collection_id = collection_id.strip().upper()
        vault_code = vault.value
        rarity_value = rarity.value

        if card_id <= 0:
            await interaction.response.send_message(
                "Card ID must be a positive number.",
                ephemeral=True,
            )
            return

        if not collection_id or len(collection_id) > 30:
            await interaction.response.send_message(
                "Please enter a valid collection ID.",
                ephemeral=True,
            )
            return

        if card_pic.size > MAX_FILE_SIZE:
            await interaction.response.send_message(
                "The image must be 10 MB or smaller.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(
            ephemeral=True,
            thinking=True,
        )

        object_path = None

        try:
            # Check collection and card registration before uploading.
            collection = await asyncio.to_thread(
                check_card_registration,
                card_id,
                collection_id,
                vault_code,
                rarity_value,
            )

            image_bytes = await card_pic.read()

            validate_image(image_bytes)

            object_path, public_url, content_type = (
                await upload_to_supabase(
                    vault_code,
                    collection_id,
                    card_id,
                    image_bytes,
                )
            )

            try:
                await asyncio.to_thread(
                    save_card_metadata,
                    card_id,
                    collection_id,
                    rarity_value,
                    vault_code,
                    public_url,
                )

            except Exception:
                try:
                    await delete_supabase_object(object_path)
                except Exception as cleanup_error:
                    print(
                        "[UPLOAD CLEANUP ERROR] "
                        f"{cleanup_error!r}"
                    )

                raise

            embed = discord.Embed(
                title="✦ Card Uploaded Successfully",
                description=(
                    f"**Collection:** {collection['name']}\n"
                    f"**Collection ID:** `{collection_id}`\n"
                    f"**Card ID:** `{card_id}`\n"
                    f"**Vault:** {vault_code}\n"
                    f"**Rarity:** {rarity_value}\n\n"
                    "Artwork uploaded to Supabase and "
                    "card metadata saved to Turso."
                ),
                color=0x4E0017,
            )

            embed.set_image(url=public_url)

            await interaction.followup.send(
                embed=embed,
                ephemeral=True,
            )

            print(
                "[CARD UPLOAD] "
                f"Card {card_id} | {collection_id} | "
                f"{vault_code} | {rarity_value} | {content_type}"
            )

        except ValueError as error:
            await interaction.followup.send(
                f"❌ {error}",
                ephemeral=True,
            )

        except Exception as error:
            print(f"[CARD UPLOAD ERROR] {error!r}")

            await interaction.followup.send(
                "❌ The card could not be uploaded. "
                "Please check the Render logs.",
                ephemeral=True,
            )


# ============================================================
# COG SETUP
# ============================================================

async def setup(bot):
    await bot.add_cog(Upload(bot))
