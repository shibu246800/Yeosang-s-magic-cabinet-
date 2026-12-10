
import os
import io
from datetime import datetime, timezone
from urllib.parse import quote, urlparse, unquote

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

MAX_IMAGE_SIZE = 8 * 1024 * 1024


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


def get_supabase_config():
    supabase_url = os.getenv("SUPABASE_URL")
    service_key = os.getenv("SUPABASE_SERVICE_ROLE_KEY")

    if not supabase_url or not service_key:
        raise RuntimeError("Supabase environment variables are missing.")

    return supabase_url.rstrip("/"), service_key


def make_public_url(object_path):
    supabase_url, _ = get_supabase_config()
    encoded_path = quote(object_path, safe="/")

    return (
        f"{supabase_url}/storage/v1/object/public/"
        f"{BUCKET_NAME}/{encoded_path}"
    )


def get_object_path(image_url):
    parsed = urlparse(image_url)
    marker = f"/object/public/{BUCKET_NAME}/"

    if marker not in parsed.path:
        raise RuntimeError("Could not identify the Supabase image path.")

    return unquote(parsed.path.split(marker, 1)[1])


async def upload_to_supabase(data, object_path, content_type):
    supabase_url, service_key = get_supabase_config()
    encoded_path = quote(object_path, safe="/")

    upload_url = (
        f"{supabase_url}/storage/v1/object/"
        f"{BUCKET_NAME}/{encoded_path}"
    )

    headers = {
        "Authorization": f"Bearer {service_key}",
        "apikey": service_key,
        "Content-Type": content_type,
        "x-upsert": "false",
    }

    timeout = aiohttp.ClientTimeout(total=90)

    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(
            upload_url,
            data=data,
            headers=headers
        ) as response:
            if response.status not in (200, 201):
                error = await response.text()
                raise RuntimeError(
                    f"Supabase upload failed ({response.status}): {error}"
                )

        # Verify that the uploaded object can actually be retrieved.
        async with session.get(
            upload_url,
            headers={
                "Authorization": f"Bearer {service_key}",
                "apikey": service_key,
            }
        ) as response:
            if response.status != 200:
                error = await response.text()
                raise RuntimeError(
                    f"Upload verification failed ({response.status}): {error}"
                )

            saved_data = await response.read()

            if saved_data != data:
                raise RuntimeError(
                    "The uploaded image did not pass verification."
                )

    return make_public_url(object_path)


async def delete_from_supabase(object_path):
    supabase_url, service_key = get_supabase_config()

    # Supabase Storage deletes objects using bucket + prefixes.
    url = f"{supabase_url}/storage/v1/object/{BUCKET_NAME}"

    headers = {
        "Authorization": f"Bearer {service_key}",
        "apikey": service_key,
        "Content-Type": "application/json",
    }

    payload = {
        "prefixes": [object_path]
    }

    timeout = aiohttp.ClientTimeout(total=60)

    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.delete(
            url,
            json=payload,
            headers=headers
        ) as response:
            if response.status not in (200, 204):
                error = await response.text()
                raise RuntimeError(
                    f"Supabase deletion failed ({response.status}): {error}"
                )


def get_card(card_id, collection_id):
    with get_connection() as conn:
        return conn.execute(
            """
            SELECT card_id, collection_id, rarity, vault, image_url
            FROM cards
            WHERE card_id = ? AND collection_id = ?
            """,
            (card_id, collection_id)
        ).fetchone()


class Upload(commands.Cog):

    def __init__(self, bot):
        self.bot = bot

    def is_owner(self, interaction):
        return interaction.user.id == OWNER_ID

    async def check_image(self, interaction, attachment):
        if attachment.size > MAX_IMAGE_SIZE:
            await interaction.followup.send(
                "Image must be smaller than 8 MB.",
                ephemeral=True
            )
            return None

        try:
            data = await attachment.read()
        except Exception:
            await interaction.followup.send(
                "I couldn't read that attachment.",
                ephemeral=True
            )
            return None

        image_info = validate_image(data)

        if not image_info:
            await interaction.followup.send(
                "Unsupported image. Use JPEG, PNG, WEBP or GIF.",
                ephemeral=True
            )
            return None

        return data, image_info

    # --------------------------------------------------
    # UPLOAD
    # --------------------------------------------------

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

        if not self.is_owner(interaction):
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

        checked = await self.check_image(interaction, card_pic)
        if not checked:
            return

        data, image_info = checked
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
                    "SELECT card_id FROM cards WHERE card_id = ?",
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
            # Remove an incomplete upload if verification failed.
            try:
                await delete_from_supabase(object_path)
            except Exception:
                pass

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
                        card_id, collection_id, rarity,
                        vault, image_url, created_at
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
            try:
                await delete_from_supabase(object_path)
            except Exception:
                pass

            await interaction.followup.send(
                f"Card couldn't be saved to the database: {error}",
                ephemeral=True
            )
            return

        embed = discord.Embed(
            title="Card Uploaded Successfully!",
            description="Artwork was uploaded and verified in Supabase.",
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

    # --------------------------------------------------
    # EDIT CARD
    # --------------------------------------------------

    @app_commands.command(
        name="edit-card",
        description="Replace a card's artwork or change its rarity."
    )
    @app_commands.describe(
        card_id="The numeric card ID",
        collection_id="The collection ID",
        card_pic="Replacement artwork",
        rarity="New rarity (optional)"
    )
    @app_commands.choices(rarity=RARITY_CHOICES)
    async def edit_card(
        self,
        interaction: discord.Interaction,
        card_id: int,
        collection_id: str,
        card_pic: discord.Attachment,
        rarity: app_commands.Choice[str] = None,
    ):

        if not self.is_owner(interaction):
            await interaction.response.send_message(
                "Only the bot owner can edit cards.",
                ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)

        checked = await self.check_image(interaction, card_pic)
        if not checked:
            return

        data, image_info = checked
        extension, content_type = image_info

        try:
            card = get_card(card_id, collection_id)

            if not card:
                await interaction.followup.send(
                    "I couldn't find that card in this collection.",
                    ephemeral=True
                )
                return

            new_rarity = rarity.value if rarity else card["rarity"]

            if new_rarity != card["rarity"]:
                with get_connection() as conn:
                    rarity_count = conn.execute(
                        """
                        SELECT COUNT(*) AS total
                        FROM cards
                        WHERE collection_id = ?
                        AND rarity = ?
                        AND card_id != ?
                        """,
                        (collection_id, new_rarity, card_id)
                    ).fetchone()["total"]

                if rarity_count >= RARITY_LIMITS[new_rarity]:
                    await interaction.followup.send(
                        "That rarity has reached its collection limit.",
                        ephemeral=True
                    )
                    return

            timestamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")

            new_object_path = (
                f"{card['vault']}/{collection_id}/"
                f"{card_id}_edited_{timestamp}.{extension}"
            )

            new_image_url = await upload_to_supabase(
                data,
                new_object_path,
                content_type
            )

        except Exception as error:
            await interaction.followup.send(
                f"Card edit failed: {error}",
                ephemeral=True
            )
            return

        try:
            with get_connection() as conn:
                conn.execute(
                    """
                    UPDATE cards
                    SET rarity = ?, image_url = ?
                    WHERE card_id = ? AND collection_id = ?
                    """,
                    (
                        new_rarity,
                        new_image_url,
                        card_id,
                        collection_id
                    )
                )
                conn.commit()

        except Exception as error:
            try:
                await delete_from_supabase(new_object_path)
            except Exception:
                pass

            await interaction.followup.send(
                f"Database update failed: {error}",
                ephemeral=True
            )
            return

        # The database now points to the new image.
        # Remove the old image afterwards.
        try:
            old_object_path = get_object_path(card["image_url"])
            await delete_from_supabase(old_object_path)
            cleanup_message = "Old artwork removed."
        except Exception as error:
            cleanup_message = (
                f"New artwork saved, but old artwork cleanup failed: {error}"
            )

        embed = discord.Embed(
            title="Card Edited Successfully!",
            description=cleanup_message,
            color=discord.Color.from_str("#4E0017")
        )

        embed.add_field(name="Card ID", value=str(card_id))
        embed.add_field(name="Collection", value=collection_id)
        embed.add_field(name="Rarity", value=new_rarity)
        embed.set_thumbnail(url=new_image_url)

        await interaction.followup.send(
            embed=embed,
            ephemeral=True
        )

    # --------------------------------------------------
    # DELETE CARD
    # --------------------------------------------------

    @app_commands.command(
        name="delete-card",
        description="Permanently delete a regular card."
    )
    @app_commands.describe(
        card_id="The numeric card ID",
        collection_id="The collection ID"
    )
    async def delete_card(
        self,
        interaction: discord.Interaction,
        card_id: int,
        collection_id: str,
    ):

        if not self.is_owner(interaction):
            await interaction.response.send_message(
                "Only the bot owner can delete cards.",
                ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)

        try:
            card = get_card(card_id, collection_id)

            if not card:
                await interaction.followup.send(
                    "I couldn't find that card in this collection.",
                    ephemeral=True
                )
                return

            object_path = get_object_path(card["image_url"])

            # Remove the image first. If this fails, keep the database row.
            await delete_from_supabase(object_path)

            with get_connection() as conn:
                conn.execute(
                    """
                    DELETE FROM cards
                    WHERE card_id = ? AND collection_id = ?
                    """,
                    (card_id, collection_id)
                )
                conn.commit()

        except Exception as error:
            await interaction.followup.send(
                f"Card deletion failed: {error}",
                ephemeral=True
            )
            return

        embed = discord.Embed(
            title="Card Deleted Successfully!",
            description="The card record and its Supabase artwork were deleted.",
            color=discord.Color.from_str("#4E0017")
        )

        embed.add_field(name="Card ID", value=str(card_id))
        embed.add_field(name="Collection", value=collection_id)

        await interaction.followup.send(
            embed=embed,
            ephemeral=True
        )


async def setup(bot):
    await bot.add_cog(Upload(bot))
