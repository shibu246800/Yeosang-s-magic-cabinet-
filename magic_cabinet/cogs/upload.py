
import os
import mimetypes
import asyncio
from urllib.parse import quote

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

from magic_cabinet.database import get_connection


SUPABASE_URL = os.getenv("SUPABASE_URL", "").rstrip("/")
SUPABASE_SERVICE_ROLE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
SUPABASE_BUCKET = "magic-cabinet-cards"

VALID_VAULTS = ["BB", "GG", "BG", "EVENT"]

RARITY_CHOICES = [
    app_commands.Choice(name="★ Normal", value="★"),
    app_commands.Choice(name="★★ Rare", value="★★"),
    app_commands.Choice(name="★★★ Epic", value="★★★"),
    app_commands.Choice(name="★★★★ Limited", value="★★★★"),
]

VAULT_CHOICES = [
    app_commands.Choice(name="BB", value="BB"),
    app_commands.Choice(name="GG", value="GG"),
    app_commands.Choice(name="BG", value="BG"),
    app_commands.Choice(name="EVENT", value="EVENT"),
]


def check_card_and_collection(card_id, collection_id, vault):
    """Check the collection and card ID before uploading."""

    with get_connection() as connection:
        collection = connection.execute(
            """
            SELECT collection_id, name, vault
            FROM collections
            WHERE collection_id = ?
            """,
            (collection_id,)
        ).fetchone()

        if not collection:
            return False, "That collection ID does not exist."

        if collection["vault"] != vault:
            return False, (
                f"This collection belongs to the {collection['vault']} vault, "
                f"not {vault}."
            )

        existing_card = connection.execute(
            "SELECT card_id FROM cards WHERE card_id = ?",
            (card_id,)
        ).fetchone()

        if existing_card:
            return False, f"Card ID `{card_id}` is already in use."

    return True, collection["name"]


def save_card(card_id, collection_id, rarity, vault, image_url):
    """Save the uploaded card metadata to Turso."""

    with get_connection() as connection:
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
            VALUES (?, ?, ?, ?, ?, datetime('now'))
            """,
            (
                card_id,
                collection_id,
                rarity,
                vault,
                image_url
            )
        )


async def upload_to_supabase(file_bytes, storage_path, content_type):
    """Upload an image to the Supabase Storage bucket."""

    if not SUPABASE_URL or not SUPABASE_SERVICE_ROLE_KEY:
        raise RuntimeError("Supabase environment variables are missing.")

    encoded_path = quote(storage_path, safe="/")

    upload_url = (
        f"{SUPABASE_URL}/storage/v1/object/"
        f"{SUPABASE_BUCKET}/{encoded_path}"
    )

    headers = {
        "Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}",
        "apikey": SUPABASE_SERVICE_ROLE_KEY,
        "Content-Type": content_type,
        "x-upsert": "false",
    }

    timeout = aiohttp.ClientTimeout(total=120)

    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.put(
            upload_url,
            data=file_bytes,
            headers=headers
        ) as response:

            if response.status not in (200, 201):
                error_text = await response.text()
                raise RuntimeError(
                    f"Supabase upload failed ({response.status}): "
                    f"{error_text[:500]}"
                )

    return (
        f"{SUPABASE_URL}/storage/v1/object/public/"
        f"{SUPABASE_BUCKET}/{encoded_path}"
    )


async def delete_from_supabase(storage_path):
    """Clean up an uploaded image if saving its metadata fails."""

    encoded_path = quote(storage_path, safe="/")

    delete_url = (
        f"{SUPABASE_URL}/storage/v1/object/"
        f"{SUPABASE_BUCKET}/{encoded_path}"
    )

    headers = {
        "Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}",
        "apikey": SUPABASE_SERVICE_ROLE_KEY,
    }

    try:
        async with aiohttp.ClientSession() as session:
            async with session.delete(
                delete_url,
                headers=headers
            ) as response:
                return response.status in (200, 204)
    except Exception:
        return False


class Upload(commands.Cog):

    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(
        name="upload",
        description="Upload a regular card to Yeosang's Magic Cabinet."
    )
    @app_commands.describe(
        card_pic="The card artwork image",
        card_id="Your manually assigned numeric card ID",
        collection_id="The collection this card belongs to",
        rarity="Select the card rarity",
        vault="Select the card vault"
    )
    @app_commands.choices(
        rarity=RARITY_CHOICES,
        vault=VAULT_CHOICES
    )
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(administrator=True)
    async def upload(
        self,
        interaction: discord.Interaction,
        card_pic: discord.Attachment,
        card_id: int,
        collection_id: str,
        rarity: app_commands.Choice[str],
        vault: app_commands.Choice[str]
    ):

        await interaction.response.defer(ephemeral=True)

        # Validate the attachment.
        content_type = card_pic.content_type or ""

        if not content_type.startswith("image/"):
            await interaction.followup.send(
                "Please attach an image file.",
                ephemeral=True
            )
            return

        if card_pic.size > 10 * 1024 * 1024:
            await interaction.followup.send(
                "The image must be 10 MB or smaller.",
                ephemeral=True
            )
            return

        # Validate the manually assigned ID.
        if card_id <= 0:
            await interaction.followup.send(
                "Card ID must be a positive number.",
                ephemeral=True
            )
            return

        collection_id = collection_id.strip()
        selected_vault = vault.value
        selected_rarity = rarity.value

        # Check collection and duplicate ID.
        try:
            valid, result = await asyncio.to_thread(
                check_card_and_collection,
                card_id,
                collection_id,
                selected_vault
            )

        except Exception as error:
            print(f"[UPLOAD] Database validation error: {error}")

            await interaction.followup.send(
                "I couldn't check the database. Please try again.",
                ephemeral=True
            )
            return

        if not valid:
            await interaction.followup.send(
                f"❌ {result}",
                ephemeral=True
            )
            return

        collection_name = result

        # Read image.
        try:
            file_bytes = await card_pic.read()
        except Exception as error:
            print(f"[UPLOAD] Attachment read error: {error}")

            await interaction.followup.send(
                "I couldn't read the attached image.",
                ephemeral=True
            )
            return

        # Determine image extension.
        extension = mimetypes.guess_extension(content_type)

        if not extension:
            extension = os.path.splitext(card_pic.filename)[1].lower()

        if extension not in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
            await interaction.followup.send(
                "Supported formats: JPG, PNG, WEBP and GIF.",
                ephemeral=True
            )
            return

        # Store image inside its vault and collection folder.
        storage_path = (
            f"{selected_vault}/{collection_id}/"
            f"{card_id}{extension}"
        )

        # Upload image to Supabase.
        try:
            image_url = await upload_to_supabase(
                file_bytes,
                storage_path,
                content_type
            )

        except Exception as error:
            print(f"[UPLOAD] Supabase error: {error}")

            await interaction.followup.send(
                "❌ Image upload failed. Check the Render logs.",
                ephemeral=True
            )
            return

        # Save metadata in Turso.
        try:
            await asyncio.to_thread(
                save_card,
                card_id,
                collection_id,
                selected_rarity,
                selected_vault,
                image_url
            )

        except Exception as error:
            print(f"[UPLOAD] Card database insert error: {error}")

            cleaned = await delete_from_supabase(storage_path)

            message = (
                "❌ The image uploaded, but the card could not be "
                "saved in the database."
            )

            if cleaned:
                message += "\nThe uploaded image was cleaned up."
            else:
                message += "\nPlease check Supabase for an unused image."

            await interaction.followup.send(
                message,
                ephemeral=True
            )
            return

        # Success message.
        embed = discord.Embed(
            title="Card Uploaded Successfully!",
            description=(
                f"**{collection_name}**\n\n"
                f"**Card ID:** `{card_id}`\n"
                f"**Collection:** `{collection_id}`\n"
                f"**Vault:** `{selected_vault}`\n"
                f"**Rarity:** {selected_rarity}\n\n"
                "The artwork is stored in Supabase and its "
                "metadata is saved in Turso."
            ),
            color=0x4E0017
        )

        embed.set_image(url=image_url)
        embed.set_footer(
            text="Yeosang's Magic Cabinet"
        )

        await interaction.followup.send(
            embed=embed,
            ephemeral=False
        )


async def setup(bot):
    await bot.add_cog(Upload(bot))
