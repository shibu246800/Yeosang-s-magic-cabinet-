
"""Magic Cabinet card upload, bulk upload, edit, delete and Legendary management."""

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
EMBED_COLOR = discord.Color.from_str("#4E0017")

MAX_IMAGE_SIZE = 8 * 1024 * 1024
LEGENDARY_PAGE_SIZE = 6

RARITY_CHOICES = [
    app_commands.Choice(name="Normal ★", value="★"),
    app_commands.Choice(name="Rare ★★", value="★★"),
    app_commands.Choice(name="Epic ★★★", value="★★★"),
    app_commands.Choice(name="Limited ★★★★", value="★★★★"),
]

LEGENDARY_RARITY_CHOICES = [
    app_commands.Choice(
        name="Legendary ★★★★★",
        value="★★★★★"
    )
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


# --------------------------------------------------
# IMAGE VALIDATION
# --------------------------------------------------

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


# --------------------------------------------------
# SUPABASE
# --------------------------------------------------

def get_supabase_config():
    supabase_url = os.getenv("SUPABASE_URL")
    service_key = os.getenv("SUPABASE_SERVICE_ROLE_KEY")

    if not supabase_url or not service_key:
        raise RuntimeError(
            "Supabase environment variables are missing."
        )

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
        raise RuntimeError(
            "Could not identify the Supabase image path."
        )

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
                    f"Supabase upload failed "
                    f"({response.status}): {error}"
                )

        # Verify uploaded artwork.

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
                    f"Upload verification failed "
                    f"({response.status}): {error}"
                )

            saved_data = await response.read()

            if saved_data != data:
                raise RuntimeError(
                    "The uploaded image did not pass verification."
                )

    return make_public_url(object_path)


async def delete_from_supabase(object_path):
    supabase_url, service_key = get_supabase_config()

    url = (
        f"{supabase_url}/storage/v1/object/"
        f"{BUCKET_NAME}"
    )

    headers = {
        "Authorization": f"Bearer {service_key}",
        "apikey": service_key,
        "Content-Type": "application/json",
    }

    payload = {"prefixes": [object_path]}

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
                    f"Supabase deletion failed "
                    f"({response.status}): {error}"
                )


# --------------------------------------------------
# DATABASE HELPERS
# --------------------------------------------------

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


def ensure_legendary_table():
    """Create separate storage for Legendary cards."""

    with get_connection() as conn:
        conn.execute("""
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


def get_legendary_archive():
    """
    Get every registered collection and its Legendary status.

    Collections without a Legendary are included.
    """

    ensure_legendary_table()

    with get_connection() as conn:

        rows = conn.execute(
            """
            SELECT
                c.collection_id,
                c.vault,
                lc.card_id,
                lc.image_url,
                lc.rarity,
                lc.created_at
            FROM collections c
            LEFT JOIN legendary_cards lc
                ON UPPER(lc.collection_id)
                = UPPER(c.collection_id)
            ORDER BY
                CASE UPPER(c.vault)
                    WHEN 'BB' THEN 1
                    WHEN 'GG' THEN 2
                    WHEN 'BG' THEN 3
                    WHEN 'EVENT' THEN 4
                    ELSE 5
                END,
                c.collection_id COLLATE NOCASE
            """
        ).fetchall()

    return rows


# --------------------------------------------------
# LEGENDARY ARCHIVE VIEW
# --------------------------------------------------

class LegendaryArchiveView(discord.ui.View):

    def __init__(self, rows):
        super().__init__(timeout=300)

        self.rows = rows
        self.page = 0
        self.pages = []
        self.total_uploaded = 0
        self.total_missing = 0
        self.total_collections = len(rows)

        self.build_pages()

    def build_pages(self):

        vaults = ["BB", "GG", "BG", "EVENT"]

        uploaded = {vault: [] for vault in vaults}
        missing = {vault: [] for vault in vaults}

        for row in self.rows:

            vault = row["vault"]

            if vault not in vaults:
                continue

            if row["card_id"]:
                uploaded[vault].append(row)
            else:
                missing[vault].append(row)

        self.total_uploaded = sum(
            len(uploaded[vault]) for vault in vaults
        )

        self.total_missing = sum(
            len(missing[vault]) for vault in vaults
        )

        # Build entries with vault headings.

        entries = []

        for vault in vaults:

            if uploaded[vault]:

                entries.append({
                    "type": "heading",
                    "text": f"✦ {vault} — UPLOADED"
                })

                for row in uploaded[vault]:

                    entries.append({
                        "type": "uploaded",
                        "collection": row["collection_id"],
                        "card_id": row["card_id"],
                        "image_url": row["image_url"],
                        "vault": vault,
                    })

            if missing[vault]:

                entries.append({
                    "type": "heading",
                    "text": f"✦ {vault} — MISSING"
                })

                for row in missing[vault]:

                    entries.append({
                        "type": "missing",
                        "collection": row["collection_id"],
                        "vault": vault,
                    })

            if not uploaded[vault] and not missing[vault]:

                entries.append({
                    "type": "empty",
                    "text": f"✦ {vault} — No registered collections."
                })

        if not entries:
            entries = [{
                "type": "empty",
                "text": "No registered collections found."
            }]

        # Paginate entries.

        self.pages = [
            entries[index:index + LEGENDARY_PAGE_SIZE]
            for index in range(
                0,
                len(entries),
                LEGENDARY_PAGE_SIZE
            )
        ]

        if self.page >= len(self.pages):
            self.page = max(0, len(self.pages) - 1)

        self.update_buttons()

    def update_buttons(self):

        self.previous_button.disabled = self.page <= 0

        self.next_button.disabled = (
            self.page >= len(self.pages) - 1
        )

    def create_embed(self):

        embed = discord.Embed(
            title="✦ LEGENDARY ARCHIVE",
            description=(
                "Your Legendary collection registry.\n"
                "A complete overview of uploaded and missing cards.\n\n"
                f"**Uploaded:** `{self.total_uploaded}`\n"
                f"**Missing:** `{self.total_missing}`\n"
                f"**Registered Collections:** "
                f"`{self.total_collections}`"
            ),
            color=EMBED_COLOR
        )

        current_entries = self.pages[self.page]

        for entry in current_entries:

            if entry["type"] == "heading":

                embed.add_field(
                    name=entry["text"],
                    value="\u200b",
                    inline=False
                )

            elif entry["type"] == "uploaded":

                value = (
                    f"**Collection:** `{entry['collection']}`\n"
                    f"**Card ID:** `{entry['card_id']}`\n"
                    f"**Status:** ✅ Uploaded"
                )

                if entry["image_url"]:
                    value += (
                        f"\n[View Artwork]({entry['image_url']})"
                    )

                embed.add_field(
                    name="✦ Legendary Card",
                    value=value,
                    inline=False
                )

            elif entry["type"] == "missing":

                embed.add_field(
                    name="❌ Missing Legendary",
                    value=(
                        f"**Collection:** `{entry['collection']}`\n"
                        f"**Vault:** `{entry['vault']}`\n"
                        "**Status:** Not uploaded"
                    ),
                    inline=False
                )

            elif entry["type"] == "empty":

                embed.add_field(
                    name="",
                    value=entry["text"],
                    inline=False
                )

        embed.set_footer(
            text=(
                f"Page {self.page + 1}/{len(self.pages)} "
                "• Yeosang's Magic Cabinet"
            )
        )

        return embed

    async def interaction_check(self, interaction):

        if interaction.user.id != OWNER_ID:

            await interaction.response.send_message(
                "Only the bot owner can use the Legendary archive.",
                ephemeral=True
            )

            return False

        return True

    @discord.ui.button(
        label="Previous",
        emoji="◀️",
        style=discord.ButtonStyle.secondary
    )
    async def previous_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button
    ):

        if self.page > 0:
            self.page -= 1

        self.update_buttons()

        await interaction.response.edit_message(
            embed=self.create_embed(),
            view=self
        )

    @discord.ui.button(
        label="Next",
        emoji="▶️",
        style=discord.ButtonStyle.secondary
    )
    async def next_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button
    ):

        if self.page < len(self.pages) - 1:
            self.page += 1

        self.update_buttons()

        await interaction.response.edit_message(
            embed=self.create_embed(),
            view=self
        )

    @discord.ui.button(
        label="Refresh",
        emoji="🔄",
        style=discord.ButtonStyle.success
    )
    async def refresh_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button
    ):

        try:
            # Fetch fresh database records.

            self.rows = get_legendary_archive()

            self.page = 0
            self.build_pages()

            await interaction.response.edit_message(
                embed=self.create_embed(),
                view=self
            )

        except Exception as error:

            await interaction.response.send_message(
                f"Archive refresh failed: {error}",
                ephemeral=True
            )


# --------------------------------------------------
# UPLOAD COG
# --------------------------------------------------

class Upload(commands.Cog):

    legendary = app_commands.Group(
        name="legendary",
        description="Manage Legendary collection cards."
    )

    def __init__(self, bot):
        self.bot = bot

    def is_owner(self, interaction):
        return interaction.user.id == OWNER_ID

    async def check_image(self, interaction, attachment):

        if attachment.size > MAX_IMAGE_SIZE:
            await interaction.followup.send(
                f"{attachment.filename} is larger than 8 MB."
            )
            return None

        try:
            data = await attachment.read()

        except Exception:
            await interaction.followup.send(
                f"I couldn't read {attachment.filename}."
            )
            return None

        image_info = validate_image(data)

        if not image_info:
            await interaction.followup.send(
                f"Unsupported image: {attachment.filename}. "
                "Use JPEG, PNG, WEBP or GIF."
            )
            return None

        return data, image_info

    # --------------------------------------------------
    # BULK UPLOAD — SIX REGULAR CARDS
    # --------------------------------------------------

    @app_commands.command(
        name="upload",
        description="Upload six regular Magic Cabinet cards together."
    )
    @app_commands.describe(
        collection_id="The collection ID shared by all six cards",
        vault="The vault containing this collection",
        card_pic_1="Card 1 artwork",
        card_id_1="Card 1 numeric ID",
        rarity_1="Card 1 rarity",
        card_pic_2="Card 2 artwork",
        card_id_2="Card 2 numeric ID",
        rarity_2="Card 2 rarity",
        card_pic_3="Card 3 artwork",
        card_id_3="Card 3 numeric ID",
        rarity_3="Card 3 rarity",
        card_pic_4="Card 4 artwork",
        card_id_4="Card 4 numeric ID",
        rarity_4="Card 4 rarity",
        card_pic_5="Card 5 artwork",
        card_id_5="Card 5 numeric ID",
        rarity_5="Card 5 rarity",
        card_pic_6="Card 6 artwork",
        card_id_6="Card 6 numeric ID",
        rarity_6="Card 6 rarity",
    )
    @app_commands.choices(
        vault=VAULT_CHOICES,
        rarity_1=RARITY_CHOICES,
        rarity_2=RARITY_CHOICES,
        rarity_3=RARITY_CHOICES,
        rarity_4=RARITY_CHOICES,
        rarity_5=RARITY_CHOICES,
        rarity_6=RARITY_CHOICES,
    )
    async def upload(
        self,
        interaction: discord.Interaction,
        collection_id: str,
        vault: app_commands.Choice[str],
        card_pic_1: discord.Attachment,
        card_id_1: int,
        rarity_1: app_commands.Choice[str],
        card_pic_2: discord.Attachment,
        card_id_2: int,
        rarity_2: app_commands.Choice[str],
        card_pic_3: discord.Attachment,
        card_id_3: int,
        rarity_3: app_commands.Choice[str],
        card_pic_4: discord.Attachment,
        card_id_4: int,
        rarity_4: app_commands.Choice[str],
        card_pic_5: discord.Attachment,
        card_id_5: int,
        rarity_5: app_commands.Choice[str],
        card_pic_6: discord.Attachment,
        card_id_6: int,
        rarity_6: app_commands.Choice[str],
    ):

        if not self.is_owner(interaction):
            await interaction.response.send_message(
                "Only the bot owner can upload cards.",
                ephemeral=True
            )
            return

        await interaction.response.defer()

        selected_vault = vault.value

        cards = [
            (card_pic_1, card_id_1, rarity_1.value),
            (card_pic_2, card_id_2, rarity_2.value),
            (card_pic_3, card_id_3, rarity_3.value),
            (card_pic_4, card_id_4, rarity_4.value),
            (card_pic_5, card_id_5, rarity_5.value),
            (card_pic_6, card_id_6, rarity_6.value),
        ]

        card_ids = [card[1] for card in cards]

        if any(card_id <= 0 for card_id in card_ids):
            await interaction.followup.send(
                "Every Card ID must be a positive number."
            )
            return

        if len(set(card_ids)) != 6:
            await interaction.followup.send(
                "Each card must have a different Card ID."
            )
            return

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
                        "That collection isn't registered "
                        "in the database."
                    )
                    return

                if collection["vault"] != selected_vault:
                    await interaction.followup.send(
                        "The selected vault doesn't match "
                        "this collection."
                    )
                    return

                placeholders = ", ".join("?" for _ in card_ids)

                existing_ids = conn.execute(
                    f"""
                    SELECT card_id
                    FROM cards
                    WHERE card_id IN ({placeholders})
                    """,
                    tuple(card_ids)
                ).fetchall()

                if existing_ids:
                    used_ids = ", ".join(
                        str(row["card_id"])
                        for row in existing_ids
                    )

                    await interaction.followup.send(
                        f"These Card IDs are already being used: "
                        f"{used_ids}"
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

                if total_cards + 6 > 6:
                    await interaction.followup.send(
                        "This collection cannot accommodate "
                        "six more regular cards. "
                        "It already contains regular cards."
                    )
                    return

                for rarity_value, limit in RARITY_LIMITS.items():

                    incoming = sum(
                        1 for card in cards
                        if card[2] == rarity_value
                    )

                    existing = conn.execute(
                        """
                        SELECT COUNT(*) AS total
                        FROM cards
                        WHERE collection_id = ?
                        AND rarity = ?
                        """,
                        (collection_id, rarity_value)
                    ).fetchone()["total"]

                    if existing + incoming > limit:
                        await interaction.followup.send(
                            f"The six selected rarities exceed "
                            f"the collection limit for {rarity_value}."
                        )
                        return

        except Exception as error:
            await interaction.followup.send(
                f"Database validation error: {error}"
            )
            return

        prepared_cards = []

        for index, (attachment, card_id, rarity_value) in enumerate(
            cards, start=1
        ):

            checked = await self.check_image(
                interaction,
                attachment
            )

            if not checked:
                return

            data, image_info = checked
            extension, content_type = image_info

            prepared_cards.append({
                "number": index,
                "card_id": card_id,
                "rarity": rarity_value,
                "data": data,
                "extension": extension,
                "content_type": content_type,
                "object_path": (
                    f"{selected_vault}/{collection_id}/"
                    f"{card_id}.{extension}"
                ),
            })

        uploaded_cards = []

        try:
            for card in prepared_cards:

                image_url = await upload_to_supabase(
                    card["data"],
                    card["object_path"],
                    card["content_type"]
                )

                card["image_url"] = image_url
                uploaded_cards.append(card)

        except Exception as error:

            for card in uploaded_cards:
                try:
                    await delete_from_supabase(
                        card["object_path"]
                    )
                except Exception as cleanup_error:
                    print(
                        "[BULK UPLOAD CLEANUP ERROR]",
                        repr(cleanup_error)
                    )

            await interaction.followup.send(
                f"Bulk upload failed: {error}\n"
                "No card records were registered."
            )
            return

        try:
            with get_connection() as conn:

                conn.executemany(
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
                    [
                        (
                            card["card_id"],
                            collection_id,
                            card["rarity"],
                            selected_vault,
                            card["image_url"],
                            datetime.now(timezone.utc).isoformat()
                        )
                        for card in uploaded_cards
                    ]
                )

        except Exception as error:

            for card in uploaded_cards:
                try:
                    await delete_from_supabase(
                        card["object_path"]
                    )
                except Exception as cleanup_error:
                    print(
                        "[BULK DATABASE CLEANUP ERROR]",
                        repr(cleanup_error)
                    )

            await interaction.followup.send(
                f"Database registration failed: {error}"
            )
            return

        embed = discord.Embed(
            title="Six Cards Uploaded Successfully!",
            description=(
                "All six artworks were uploaded and verified "
                "in Supabase, and their database records "
                "were registered."
            ),
            color=EMBED_COLOR
        )

        embed.add_field(
            name="Collection",
            value=collection_id,
            inline=True
        )

        embed.add_field(
            name="Vault",
            value=selected_vault,
            inline=True
        )

        for card in uploaded_cards:
            embed.add_field(
                name=f"Card {card['number']}",
                value=(
                    f"**ID:** {card['card_id']}\n"
                    f"**Rarity:** {card['rarity']}"
                ),
                inline=True
            )

        embed.set_thumbnail(
            url=uploaded_cards[0]["image_url"]
        )

        embed.set_footer(
            text="Yeosang's Magic Cabinet"
        )

        await interaction.followup.send(embed=embed)

    # --------------------------------------------------
    # /LEGENDARY UPLOAD
    # --------------------------------------------------

    @legendary.command(
        name="upload",
        description="Upload a Legendary card to a collection."
    )
    @app_commands.describe(
        collection_id="The registered collection ID.",
        card_id="Manually assigned ID, e.g. LD_1.",
        card_png="Upload the Legendary card artwork.",
        rarity="Legendary rarity."
    )
    @app_commands.choices(
        rarity=LEGENDARY_RARITY_CHOICES
    )
    async def upload_legendary(
        self,
        interaction: discord.Interaction,
        collection_id: str,
        card_id: str,
        card_png: discord.Attachment,
        rarity: app_commands.Choice[str],
    ):

        if not self.is_owner(interaction):
            await interaction.response.send_message(
                "Only the bot owner can upload Legendary cards.",
                ephemeral=True
            )
            return

        await interaction.response.defer()

        collection_id = collection_id.strip().upper()
        card_id = card_id.strip().upper()

        if not collection_id:
            await interaction.followup.send(
                "Collection ID cannot be empty."
            )
            return

        if (
            not card_id.startswith("LD_")
            or not card_id[3:].isdigit()
            or int(card_id[3:]) <= 0
        ):
            await interaction.followup.send(
                "Invalid Card ID. Use a format like `LD_1`, `LD_2`."
            )
            return

        if rarity.value != "★★★★★":
            await interaction.followup.send(
                "Only Legendary rarity is accepted here."
            )
            return

        try:
            ensure_legendary_table()

            with get_connection() as conn:

                collection = conn.execute(
                    """
                    SELECT collection_id, vault
                    FROM collections
                    WHERE UPPER(collection_id) = ?
                    """,
                    (collection_id,)
                ).fetchone()

                if not collection:
                    await interaction.followup.send(
                        f"Collection `{collection_id}` is not registered."
                    )
                    return

                existing = conn.execute(
                    """
                    SELECT card_id, collection_id
                    FROM legendary_cards
                    WHERE card_id = ?
                    OR UPPER(collection_id) = ?
                    """,
                    (card_id, collection_id)
                ).fetchone()

                if existing:
                    await interaction.followup.send(
                        "A Legendary card already exists for this "
                        "collection, or this Card ID is already used."
                    )
                    return

                selected_vault = collection["vault"]

        except Exception as error:
            await interaction.followup.send(
                f"Legendary database validation failed: {error}"
            )
            return

        checked = await self.check_image(
            interaction,
            card_png
        )

        if not checked:
            return

        data, image_info = checked
        extension, content_type = image_info

        object_path = (
            f"{selected_vault}/{collection_id}/legendary/"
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
                f"Legendary artwork upload failed: {error}"
            )
            return

        try:
            with get_connection() as conn:

                conn.execute(
                    """
                    INSERT INTO legendary_cards (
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
                        rarity.value,
                        selected_vault,
                        image_url,
                        datetime.now(timezone.utc).isoformat()
                    )
                )

        except Exception as error:

            try:
                await delete_from_supabase(object_path)
            except Exception as cleanup_error:
                print(
                    "[LEGENDARY UPLOAD CLEANUP ERROR]",
                    repr(cleanup_error)
                )

            await interaction.followup.send(
                f"Legendary registration failed: {error}"
            )
            return

        embed = discord.Embed(
            title="✦ Legendary Card Uploaded!",
            description=(
                "The Legendary artwork was uploaded and "
                "its database record was registered successfully."
            ),
            color=EMBED_COLOR
        )

        embed.add_field(
            name="Collection ID",
            value=collection_id,
            inline=True
        )

        embed.add_field(
            name="Card ID",
            value=card_id,
            inline=True
        )

        embed.add_field(
            name="Rarity",
            value="★★★★★ Legendary",
            inline=True
        )

        embed.add_field(
            name="Vault",
            value=selected_vault,
            inline=True
        )

        embed.set_thumbnail(url=image_url)
        embed.set_footer(text="Yeosang's Magic Cabinet")

        await interaction.followup.send(embed=embed)

    # --------------------------------------------------
    # /LEGENDARY EDIT
    # --------------------------------------------------

    @legendary.command(
        name="edit",
        description="Edit an existing Legendary card completely."
    )
    @app_commands.describe(
        current_card_id="The Legendary card's current ID.",
        current_collection_id="Its current collection ID.",
        new_card_id="The new Legendary card ID.",
        new_collection_id="The new collection ID.",
        card_png="The replacement Legendary artwork.",
        rarity="The new rarity."
    )
    @app_commands.choices(
        rarity=LEGENDARY_RARITY_CHOICES
    )
    async def edit_legendary(
        self,
        interaction: discord.Interaction,
        current_card_id: str,
        current_collection_id: str,
        new_card_id: str,
        new_collection_id: str,
        card_png: discord.Attachment,
        rarity: app_commands.Choice[str],
    ):

        if not self.is_owner(interaction):
            await interaction.response.send_message(
                "Only the bot owner can edit Legendary cards.",
                ephemeral=True
            )
            return

        await interaction.response.defer()

        current_card_id = current_card_id.strip().upper()
        current_collection_id = current_collection_id.strip().upper()
        new_card_id = new_card_id.strip().upper()
        new_collection_id = new_collection_id.strip().upper()

        if (
            not new_card_id.startswith("LD_")
            or not new_card_id[3:].isdigit()
            or int(new_card_id[3:]) <= 0
        ):
            await interaction.followup.send(
                "Invalid new Card ID. Use a format like `LD_1`."
            )
            return

        if rarity.value != "★★★★★":
            await interaction.followup.send(
                "Legendary cards must have Legendary rarity."
            )
            return

        checked = await self.check_image(
            interaction,
            card_png
        )

        if not checked:
            return

        data, image_info = checked
        extension, content_type = image_info

        try:
            ensure_legendary_table()

            with get_connection() as conn:

                current = conn.execute(
                    """
                    SELECT card_id, collection_id, vault, image_url
                    FROM legendary_cards
                    WHERE card_id = ?
                    AND UPPER(collection_id) = ?
                    """,
                    (
                        current_card_id,
                        current_collection_id
                    )
                ).fetchone()

                if not current:
                    await interaction.followup.send(
                        "The current Legendary card could not be found."
                    )
                    return

                target_collection = conn.execute(
                    """
                    SELECT collection_id, vault
                    FROM collections
                    WHERE UPPER(collection_id) = ?
                    """,
                    (new_collection_id,)
                ).fetchone()

                if not target_collection:
                    await interaction.followup.send(
                        f"New collection `{new_collection_id}` "
                        "is not registered."
                    )
                    return

                duplicate = conn.execute(
                    """
                    SELECT card_id, collection_id
                    FROM legendary_cards
                    WHERE (
                        card_id = ?
                        OR UPPER(collection_id) = ?
                    )
                    AND NOT (
                        card_id = ?
                        AND UPPER(collection_id) = ?
                    )
                    """,
                    (
                        new_card_id,
                        new_collection_id,
                        current_card_id,
                        current_collection_id
                    )
                ).fetchone()

                if duplicate:
                    await interaction.followup.send(
                        "The new Card ID is already used, or the "
                        "target collection already has a Legendary."
                    )
                    return

                selected_vault = target_collection["vault"]

        except Exception as error:
            await interaction.followup.send(
                f"Legendary validation failed: {error}"
            )
            return

        timestamp = datetime.now(
            timezone.utc
        ).strftime("%Y%m%d%H%M%S%f")

        new_object_path = (
            f"{selected_vault}/{new_collection_id}/legendary/"
            f"{new_card_id}_{timestamp}.{extension}"
        )

        try:
            new_image_url = await upload_to_supabase(
                data,
                new_object_path,
                content_type
            )

        except Exception as error:
            await interaction.followup.send(
                f"Replacement artwork upload failed: {error}"
            )
            return

        try:
            with get_connection() as conn:

                conn.execute("BEGIN IMMEDIATE")

                current_check = conn.execute(
                    """
                    SELECT card_id
                    FROM legendary_cards
                    WHERE card_id = ?
                    AND collection_id = ?
                    """,
                    (
                        current_card_id,
                        current_collection_id
                    )
                ).fetchone()

                if not current_check:
                    raise RuntimeError(
                        "The Legendary card changed or was deleted "
                        "during the edit."
                    )

                if current_collection_id != new_collection_id:

                    conn.execute(
                        """
                        UPDATE player_legendary
                        SET collection_id = ?,
                            legendary_id = ?
                        WHERE collection_id = ?
                        """,
                        (
                            new_collection_id,
                            new_card_id,
                            current_collection_id
                        )
                    )

                    conn.execute(
                        """
                        UPDATE collection_rewards
                        SET collection_id = ?
                        WHERE collection_id = ?
                        """,
                        (
                            new_collection_id,
                            current_collection_id
                        )
                    )

                else:

                    conn.execute(
                        """
                        UPDATE player_legendary
                        SET legendary_id = ?
                        WHERE collection_id = ?
                        """,
                        (
                            new_card_id,
                            current_collection_id
                        )
                    )

                conn.execute(
                    """
                    UPDATE legendary_cards
                    SET card_id = ?,
                        collection_id = ?,
                        rarity = ?,
                        vault = ?,
                        image_url = ?
                    WHERE card_id = ?
                    AND collection_id = ?
                    """,
                    (
                        new_card_id,
                        new_collection_id,
                        rarity.value,
                        selected_vault,
                        new_image_url,
                        current_card_id,
                        current_collection_id
                    )
                )

                conn.commit()

        except Exception as error:

            try:
                await delete_from_supabase(new_object_path)
            except Exception as cleanup_error:
                print(
                    "[LEGENDARY EDIT CLEANUP ERROR]",
                    repr(cleanup_error)
                )

            await interaction.followup.send(
                f"Legendary edit failed: {error}\n"
                "The original card was preserved."
            )
            return

        try:
            old_object_path = get_object_path(
                current["image_url"]
            )

            await delete_from_supabase(old_object_path)

            cleanup_message = "Previous artwork removed."

        except Exception as error:
            cleanup_message = (
                f"New artwork saved. Previous artwork cleanup "
                f"failed: {error}"
            )

        embed = discord.Embed(
            title="✦ Legendary Card Edited!",
            description=(
                "Your Legendary card has been updated successfully.\n\n"
                f"**Previous ID:** `{current_card_id}`\n"
                f"**New ID:** `{new_card_id}`\n"
                f"**Previous Collection:** `{current_collection_id}`\n"
                f"**New Collection:** `{new_collection_id}`\n"
                f"**Rarity:** {rarity.value}\n\n"
                f"✦ {cleanup_message}"
            ),
            color=EMBED_COLOR
        )

        embed.set_thumbnail(url=new_image_url)
        embed.set_footer(text="Yeosang's Magic Cabinet")

        await interaction.followup.send(embed=embed)

    # --------------------------------------------------
    # /LEGENDARY LIST
    # --------------------------------------------------

    @legendary.command(
        name="list",
        description="View uploaded and missing Legendary cards."
    )
    async def list_legendary(
        self,
        interaction: discord.Interaction
    ):

        if not self.is_owner(interaction):
            await interaction.response.send_message(
                "Only the bot owner can view the Legendary archive.",
                ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)

        try:
            rows = get_legendary_archive()

            view = LegendaryArchiveView(rows)

            await interaction.followup.send(
                embed=view.create_embed(),
                view=view,
                ephemeral=True
            )

        except Exception as error:

            await interaction.followup.send(
                f"Could not load Legendary archive: {error}",
                ephemeral=True
            )

    # --------------------------------------------------
    # EDIT REGULAR CARD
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

        await interaction.response.defer()

        checked = await self.check_image(
            interaction,
            card_pic
        )

        if not checked:
            return

        data, image_info = checked
        extension, content_type = image_info

        try:
            card = get_card(card_id, collection_id)

            if not card:
                await interaction.followup.send(
                    "I couldn't find that card in this collection."
                )
                return

            new_rarity = (
                rarity.value if rarity else card["rarity"]
            )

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
                        "That rarity has reached its collection limit."
                    )
                    return

            timestamp = datetime.now(
                timezone.utc
            ).strftime("%Y%m%d%H%M%S%f")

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
                f"Card edit failed: {error}"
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

        except Exception as error:

            try:
                await delete_from_supabase(new_object_path)
            except Exception as cleanup_error:
                print(
                    "[REGULAR EDIT CLEANUP ERROR]",
                    repr(cleanup_error)
                )

            await interaction.followup.send(
                f"Database update failed: {error}"
            )
            return

        try:
            old_object_path = get_object_path(
                card["image_url"]
            )

            await delete_from_supabase(old_object_path)

            cleanup_message = "Old artwork removed."

        except Exception as error:
            cleanup_message = (
                f"New artwork saved, but old artwork "
                f"cleanup failed: {error}"
            )

        embed = discord.Embed(
            title="Card Edited Successfully!",
            description=cleanup_message,
            color=EMBED_COLOR
        )

        embed.add_field(
            name="Card ID",
            value=str(card_id)
        )

        embed.add_field(
            name="Collection",
            value=collection_id
        )

        embed.add_field(
            name="Rarity",
            value=new_rarity
        )

        embed.set_thumbnail(url=new_image_url)

        await interaction.followup.send(embed=embed)

    # --------------------------------------------------
    # DELETE REGULAR CARD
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

        await interaction.response.defer()

        try:
            card = get_card(card_id, collection_id)

            if not card:
                await interaction.followup.send(
                    "I couldn't find that card in this collection."
                )
                return

            object_path = get_object_path(
                card["image_url"]
            )

            await delete_from_supabase(object_path)

            with get_connection() as conn:

                conn.execute(
                    """
                    DELETE FROM cards
                    WHERE card_id = ? AND collection_id = ?
                    """,
                    (card_id, collection_id)
                )

        except Exception as error:
            await interaction.followup.send(
                f"Card deletion failed: {error}"
            )
            return

        embed = discord.Embed(
            title="Card Deleted Successfully!",
            description=(
                "The card record and its Supabase artwork "
                "were deleted."
            ),
            color=EMBED_COLOR
        )

        embed.add_field(
            name="Card ID",
            value=str(card_id)
        )

        embed.add_field(
            name="Collection",
            value=collection_id
        )

        await interaction.followup.send(embed=embed)


async def setup(bot):
    await bot.add_cog(Upload(bot))
