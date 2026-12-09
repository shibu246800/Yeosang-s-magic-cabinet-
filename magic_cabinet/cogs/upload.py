
import os
import io
from datetime import datetime, timezone
from urllib.parse import quote

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands
from PIL import Image

from magic_cabinet.database import get_connection


OWNER_ID = 986907099617452032
BUCKET_NAME = "magic-cabinet-cards"

RARITY_CHOICES = [
    app_commands.Choice(name="Normal ★", value="★"),
    app_commands.Choice(name="Rare ★★", value="★★"),
    app_commands.Choice(name="Epic ★★★", value="★★★"),
    app_commands.Choice(name="Limited ★★★★", value="★★★★"),
]

VAULT_CHOICES = [
    app_commands.Choice(name="BB", value="BB"),
    app_commands.Choice(name="GG", value="GG"),
    app_commands.Choice(name="BG", value="BG"),
    app_commands.Choice(name="EVENT", value="EVENT"),
]

RARITY_LIMITS = {
    "★": 2,
    "★★": 1,
    "★★★": 1,
    "★★★★": 2,
}

MIME_TYPES = {
    "JPEG": ("jpg", "image/jpeg"),
    "PNG": ("png", "image/png"),
    "WEBP": ("webp", "image/webp"),
    "GIF": ("gif", "image/gif"),
}


def validate_image(data):
    try:
        image = Image.open(io.BytesIO(data))
        image.verify()

        image = Image.open(io.BytesIO(data))
        image_format = image.format

        if image_format not in MIME_TYPES:
            return None

        return MIME_TYPES[image_format]

    except Exception:
        return None


async def upload_to_supabase(data, object_path, content_type):
    supabase_url = os.getenv("SUPABASE_URL")
    service_key = os.getenv("SUPABASE_SERVICE_ROLE_KEY")

    if not supabase_url or not service_key:
        raise RuntimeError("Supabase environment variables are missing.")

    encoded_path = quote(object_path, safe="/")

    url = (
        f"{supabase_url.rstrip('/')}/storage/v1/object/"
        f"{BUCKET_NAME}/{encoded_path}"
    )

    headers = {
        "Authorization": f"Bearer {service_key}",
        "apikey": service_key,
        "Content-Type": content_type,
        "x-upsert": "false",
    }

    timeout = aiohttp.ClientTimeout(total=60)

    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(
            url,
            data=data,
            headers=headers
        ) as response:

            if response.status not in (200, 201):
                error = await response.text()
                raise RuntimeError(
                    f"Supabase upload failed: {error}"
                )

    return (
        f"{supabase_url.rstrip('/')}/storage/v1/object/public/"
        f"{BUCKET_NAME}/{encoded_path}"
    )


async def delete_from_supabase(object_path):
    supabase_url = os.getenv("SUPABASE_URL")
    service_key = os.getenv("SUPABASE_SERVICE_ROLE_KEY")

    if not supabase_url or not service_key:
        return

    encoded_path = quote(object_path, safe="/")

    url = (
        f"{supabase_url.rstrip('/')}/storage/v1/object/"
        f"{BUCKET_NAME}/{encoded_path}"
    )

    headers = {
        "Authorization": f"Bearer {service_key}",
        "apikey": service_key,
    }

    try:
        async with aiohttp.ClientSession() as session:
            async with session.delete(url, headers=headers):
                pass
    except Exception:
        pass


class Upload(commands.Cog):

    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(
        name="upload",
        description="Upload a regular Magic Cabinet card."
    )
    @app_commands.describe(
        card_pic="The card artwork",
        card_id="Your manually assigned numeric card ID",
        collection_id="The collection ID",
        rarity="Card rarity",
        vault="Card vault"
    )
    @app_commands.choices(
        rarity=RARITY_CHOICES,
        vault=VAULT_CHOICES
    )
    async def upload(
        self,
        interaction: discord.Interaction,
        card_pic: discord.Attachment,
        card_id: int,
        collection_id: str,
        rarity: app_commands.Choice[str],
        vault: app_commands.Choice[str],
    ):

        if interaction.user.id != OWNER_ID:
            await interaction.response.send_message(
                "Only the bot owner can upload cards.",
                ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)

        if card_id <= 0:
            await interaction.followup.send(
                "Card ID must be a positive number.",
                ephemeral=True
            )
            return

        if card_pic.size > 8 * 1024 * 1024:
            await interaction.followup.send(
                "Image must be smaller than 8 MB.",
                ephemeral=True
            )
            return

        try:
            data = await card_pic.read()
        except Exception:
            await interaction.followup.send(
                "I couldn't read that attachment.",
                ephemeral=True
            )
            return

        image_info = validate_image(data)

        if not image_info:
            await interaction.followup.send(
                "Unsupported image. Use JPEG, PNG, WEBP or GIF.",
                ephemeral=True
            )
            return

        extension, content_type = image_info

        selected_rarity = rarity.value
        selected_vault = vault.value

        try:
            with get_connection() as conn:

                collection = conn.execute(
                    """
                    SELECT collection_id, vault
                    FROM collections
                    WHERE collection_id = ?
                    """,
                    (collection_id,)
                ).fetchone()

                if not collection:
                    await interaction.followup.send(
                        "That collection isn't registered in the database.",
                        ephemeral=True
                    )
                    return

                if collection["vault"] != selected_vault:
                    await interaction.followup.send(
                        "The selected vault doesn't match this collection.",
                        ephemeral=True
                    )
                    return

                existing_card = conn.execute(
                    """
                    SELECT card_id
                    FROM cards
                    WHERE card_id = ?
                    """,
                    (card_id,)
                ).fetchone()

                if existing_card:
                    await interaction.followup.send(
                        "That card ID is already being used.",
                        ephemeral=True
                    )
                    return

                total_cards = conn.execute(
                    """
                    SELECT COUNT(*) AS total
                    FROM cards
                    WHERE collection_id = ?
                    """,
                    (collection_id,)
                ).fetchone()["total"]

                if total_cards >= 6:
                    await interaction.followup.send(
                        "This collection already has all six regular cards.",
                        ephemeral=True
                    )
                    return

                rarity_count = conn.execute(
                    """
                    SELECT COUNT(*) AS total
                    FROM cards
                    WHERE collection_id = ? AND rarity = ?
                    """,
                    (collection_id, selected_rarity)
                ).fetchone()["total"]

                if rarity_count >= RARITY_LIMITS[selected_rarity]:
                    await interaction.followup.send(
                        "This collection has reached its limit for that rarity.",
                        ephemeral=True
                    )
                    return

        except Exception as error:
            await interaction.followup.send(
                f"Database error: {error}",
                ephemeral=True
            )
            return

        object_path = (
            f"{selected_vault}/{collection_id}/"
            f"{card_id}.{extension}"
        )

        try:
            image_url = await upload_to_supabase(
                data,
                object_path,
                content_type
            )
        except Exception as error:
            await interaction.followup.send(
                f"Artwork upload failed: {error}",
                ephemeral=True
            )
            return

        try:
            with get_connection() as conn:
                conn.execute(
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
                        selected_rarity,
                        selected_vault,
                        image_url,
                        datetime.now(timezone.utc).isoformat()
                    )
                )
                conn.commit()

        except Exception as error:
            await delete_from_supabase(object_path)

            await interaction.followup.send(
                f"Card couldn't be saved to the database: {error}",
                ephemeral=True
            )
            return

        embed = discord.Embed(
            title="Card Uploaded Successfully!",
            color=discord.Color.from_str("#4E0017")
        )

        embed.add_field(name="Card ID", value=str(card_id))
        embed.add_field(name="Collection", value=collection_id)
        embed.add_field(name="Vault", value=selected_vault)
        embed.add_field(name="Rarity", value=selected_rarity)

        embed.set_thumbnail(url=image_url)

        await interaction.followup.send(
            embed=embed,
            ephemeral=True
        )


async def setup(bot):
    await bot.add_cog(Upload(bot))
