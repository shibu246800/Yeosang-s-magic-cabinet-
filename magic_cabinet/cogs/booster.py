
"""Magic Cabinet booster system."""

import asyncio
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from discord.ext import commands

from magic_cabinet.database import get_connection


EMBED_COLOR = discord.Color.from_str("#4E0017")
GLIMMER_EMOTE = "<:glimmer:1554842064464773172>"

BOOSTER_DURATION = timedelta(hours=24)
DAILY_TICKET_LIFETIME = timedelta(hours=24)
MAX_DAILY_ACTIVATIONS = 2


# ============================================================
# SHOP ARTWORK
# ============================================================

SHOP_IMAGES = [
    "https://raw.githubusercontent.com/shibu246800/Yeosang-s-magic-cabinet-/refs/heads/main/magic_cabinet/cogs/profile/file_00000000c7ec8211aef4f0c7daeb5254.png",

    "https://raw.githubusercontent.com/shibu246800/Yeosang-s-magic-cabinet-/refs/heads/main/magic_cabinet/cogs/profile/file_0000000001a881fa832dc33aafd1b3d6.png",

    "https://raw.githubusercontent.com/shibu246800/Yeosang-s-magic-cabinet-/refs/heads/main/magic_cabinet/cogs/profile/file_000000002810821190c4a9b5d7dd0ccb.png",

    "https://raw.githubusercontent.com/shibu246800/Yeosang-s-magic-cabinet-/refs/heads/main/magic_cabinet/cogs/profile/file_000000008ea88211aed63fc75d5b57c6.png",

    "https://raw.githubusercontent.com/shibu246800/Yeosang-s-magic-cabinet-/refs/heads/main/magic_cabinet/cogs/profile/file_00000000b35481fa8d0efd9ade8b13ad.png",

    "https://raw.githubusercontent.com/shibu246800/Yeosang-s-magic-cabinet-/refs/heads/main/magic_cabinet/cogs/profile/file_000000008e6482119f218401a37ca694.png",
]

FOOTER_URL = (
    "https://raw.githubusercontent.com/"
    "shibu246800/Yeosang-s-magic-cabinet-/"
    "refs/heads/main/magic_cabinet/cogs/profile/"
    "Untitled4_20261219174501.png"
)


# ============================================================
# BOOSTER CONFIGURATION
# ============================================================

BOOSTERS = {
    "sunflare": {
        "name": "Sunflare",
        "emote": "<:sunflare:1556516883707068446>",
        "description": "Successful Gambling gives 2× Glimmers.",
        "price": 30000,
        "uses": None,
    },

    "moonveil": {
        "name": "Moonveil",
        "emote": "<:moonveil:1556516914539532288>",
        "description": "Next drops cannot give cards you already own.",
        "price": 40000,
        "uses": 10,
    },

    "starbox": {
        "name": "Starbox",
        "emote": "<:starbox:1556516943232499782>",
        "description": (
            "Choose a Card ID and receive 4 copies "
            "for 1,000 Glimmers."
        ),
        "price": 50000,
        "uses": 1,
    },

    "glimmerfall": {
        "name": "Glimmerfall",
        "emote": "<:glimmerfall:1556516968306053230>",
        "description": (
            "Successful card claims give 2× normal "
            "/drop Glimmer rewards."
        ),
        "price": 10000,
        "uses": None,
    },

    "dreamstep": {
        "name": "Dreamstep",
        "emote": "<:dreamstep:1556516993803354195>",
        "description": "Your next successful drop gives 1 extra card.",
        "price": 10000,
        "uses": 1,
    },
}


# ============================================================
# DATABASE INITIALIZATION
# ============================================================

def initialize_booster_database():
    """Create booster tables and safely migrate existing tables."""

    with get_connection() as connection:

        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS booster_tickets (
                ticket_id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                booster_id TEXT NOT NULL,
                received_at TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'daily',
                activated_at TEXT,
                expires_at TEXT,
                uses_remaining INTEGER
            )
            """
        )

        ticket_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(booster_tickets)"
            ).fetchall()
        }

        if "source" not in ticket_columns:
            connection.execute(
                """
                ALTER TABLE booster_tickets
                ADD COLUMN source TEXT NOT NULL DEFAULT 'daily'
                """
            )

        if "uses_remaining" not in ticket_columns:
            connection.execute(
                """
                ALTER TABLE booster_tickets
                ADD COLUMN uses_remaining INTEGER
                """
            )

        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS booster_activation_log (
                activation_id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                ticket_id INTEGER NOT NULL,
                booster_id TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'daily',
                activated_at TEXT NOT NULL
            )
            """
        )

        log_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(booster_activation_log)"
            ).fetchall()
        }

        if "source" not in log_columns:
            connection.execute(
                """
                ALTER TABLE booster_activation_log
                ADD COLUMN source TEXT NOT NULL DEFAULT 'daily'
                """
            )

        if "booster_id" not in log_columns:
            connection.execute(
                """
                ALTER TABLE booster_activation_log
                ADD COLUMN booster_id TEXT
                """
            )

            connection.execute(
                """
                UPDATE booster_activation_log
                SET booster_id = (
                    SELECT booster_tickets.booster_id
                    FROM booster_tickets
                    WHERE booster_tickets.ticket_id =
                          booster_activation_log.ticket_id
                )
                WHERE booster_id IS NULL
                """
            )

        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_booster_tickets_user
            ON booster_tickets (user_id, activated_at)
            """
        )

        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_booster_activation_user
            ON booster_activation_log (user_id, source, activated_at)
            """
        )


# ============================================================
# DATABASE FUNCTIONS
# ============================================================

def get_glimmers(user_id: int) -> int:

    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT glimmers
            FROM balances
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()

    return 0 if row is None else row["glimmers"]


def purchase_booster(
    user_id: int,
    booster_id: str,
    price: int,
) -> bool:

    now = datetime.now(timezone.utc)

    with get_connection() as connection:

        cursor = connection.execute(
            """
            UPDATE balances
            SET glimmers = glimmers - ?
            WHERE user_id = ?
              AND glimmers >= ?
            """,
            (price, user_id, price),
        )

        if cursor.rowcount != 1:
            return False

        connection.execute(
            """
            INSERT INTO booster_tickets (
                user_id,
                booster_id,
                received_at,
                source
            )
            VALUES (?, ?, ?, 'shop')
            """,
            (user_id, booster_id, now.isoformat()),
        )

    return True


def get_available_tickets(user_id: int):

    now = datetime.now(timezone.utc)
    daily_cutoff = (now - DAILY_TICKET_LIFETIME).isoformat()

    with get_connection() as connection:

        rows = connection.execute(
            """
            SELECT ticket_id, booster_id, source
            FROM booster_tickets
            WHERE user_id = ?
              AND activated_at IS NULL
              AND (
                    source != 'daily'
                    OR received_at > ?
              )
            ORDER BY ticket_id ASC
            """,
            (user_id, daily_cutoff),
        ).fetchall()

    return [
        (row["ticket_id"], row["booster_id"], row["source"])
        for row in rows
    ]


def get_active_boosters(user_id: int):

    now = datetime.now(timezone.utc).isoformat()

    with get_connection() as connection:

        rows = connection.execute(
            """
            SELECT
                ticket_id,
                booster_id,
                source,
                expires_at,
                uses_remaining
            FROM booster_tickets
            WHERE user_id = ?
              AND activated_at IS NOT NULL
              AND expires_at > ?
            ORDER BY activated_at ASC
            """,
            (user_id, now),
        ).fetchall()

    return [
        (
            row["ticket_id"],
            row["booster_id"],
            row["source"],
            row["expires_at"],
            row["uses_remaining"],
        )
        for row in rows
    ]


def get_daily_source_activation_counts(user_id: int) -> dict:

    today = datetime.now(timezone.utc).date().isoformat()

    with get_connection() as connection:

        rows = connection.execute(
            """
            SELECT source, COUNT(*) AS activation_count
            FROM booster_activation_log
            WHERE user_id = ?
              AND substr(activated_at, 1, 10) = ?
            GROUP BY source
            """,
            (user_id, today),
        ).fetchall()

    counts = {"daily": 0, "shop": 0}

    for row in rows:
        if row["source"] in counts:
            counts[row["source"]] = row["activation_count"]

    return counts


def get_activation_data(user_id: int):

    today = datetime.now(timezone.utc).date().isoformat()
    now = datetime.now(timezone.utc)

    daily_cutoff = (now - DAILY_TICKET_LIFETIME).isoformat()

    with get_connection() as connection:

        count_rows = connection.execute(
            """
            SELECT source, COUNT(*) AS activation_count
            FROM booster_activation_log
            WHERE user_id = ?
              AND substr(activated_at, 1, 10) = ?
            GROUP BY source
            """,
            (user_id, today),
        ).fetchall()

        ticket_rows = connection.execute(
            """
            SELECT ticket_id, booster_id, source
            FROM booster_tickets
            WHERE user_id = ?
              AND activated_at IS NULL
              AND (
                    source != 'daily'
                    OR received_at > ?
              )
            ORDER BY ticket_id ASC
            """,
            (user_id, daily_cutoff),
        ).fetchall()

    counts = {"daily": 0, "shop": 0}

    for row in count_rows:
        if row["source"] in counts:
            counts[row["source"]] = row["activation_count"]

    tickets = [
        (row["ticket_id"], row["booster_id"], row["source"])
        for row in ticket_rows
    ]

    return counts, tickets


def activate_ticket(
    ticket_id: int,
    user_id: int,
    booster_id: str,
    source: str,
):
    """Activate a ticket while enforcing daily limits."""

    if booster_id not in BOOSTERS:
        return None

    now = datetime.now(timezone.utc)
    expires_at = now + BOOSTER_DURATION

    today = now.date().isoformat()
    daily_cutoff = (now - DAILY_TICKET_LIFETIME).isoformat()

    uses = BOOSTERS[booster_id]["uses"]

    with get_connection() as connection:

        ticket = connection.execute(
            """
            SELECT received_at
            FROM booster_tickets
            WHERE ticket_id = ?
              AND user_id = ?
              AND booster_id = ?
              AND source = ?
              AND activated_at IS NULL
            """,
            (ticket_id, user_id, booster_id, source),
        ).fetchone()

        if ticket is None:
            return None

        if source == "daily" and ticket["received_at"] <= daily_cutoff:
            return None

        count_rows = connection.execute(
            """
            SELECT source, COUNT(*) AS activation_count
            FROM booster_activation_log
            WHERE user_id = ?
              AND substr(activated_at, 1, 10) = ?
            GROUP BY source
            """,
            (user_id, today),
        ).fetchall()

        counts = {"daily": 0, "shop": 0}

        for row in count_rows:
            if row["source"] in counts:
                counts[row["source"]] = row["activation_count"]

        total_count = counts["daily"] + counts["shop"]

        if total_count >= MAX_DAILY_ACTIVATIONS:
            return None

        if source == "daily" and counts["daily"] >= 1:
            return None

        if source == "shop" and counts["shop"] >= 2:
            return None

        cursor = connection.execute(
            """
            UPDATE booster_tickets
            SET activated_at = ?,
                expires_at = ?,
                uses_remaining = ?
            WHERE ticket_id = ?
              AND user_id = ?
              AND booster_id = ?
              AND source = ?
              AND activated_at IS NULL
            """,
            (
                now.isoformat(),
                expires_at.isoformat(),
                uses,
                ticket_id,
                user_id,
                booster_id,
                source,
            ),
        )

        if cursor.rowcount != 1:
            return None

        connection.execute(
            """
            INSERT INTO booster_activation_log (
                user_id,
                ticket_id,
                booster_id,
                source,
                activated_at
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                user_id,
                ticket_id,
                booster_id,
                source,
                now.isoformat(),
            ),
        )

    return expires_at


# ============================================================
# PURCHASE CONFIRMATION
# ============================================================

class ConfirmPurchaseView(discord.ui.View):

    def __init__(self, user_id: int, booster_id: str):

        super().__init__(timeout=60)

        self.user_id = user_id
        self.booster_id = booster_id

    @discord.ui.button(
        label="Confirm Purchase",
        style=discord.ButtonStyle.success,
        row=0,
    )
    async def confirm(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):

        if interaction.user.id != self.user_id:

            await interaction.response.send_message(
                "This purchase confirmation belongs to another player."
            )
            return

        await interaction.response.defer(thinking=True)

        booster = BOOSTERS[self.booster_id]

        try:

            success = await asyncio.to_thread(
                purchase_booster,
                self.user_id,
                self.booster_id,
                booster["price"],
            )

        except Exception as error:

            print(f"[BOOSTER PURCHASE] Turso error: {error}")

            await interaction.edit_original_response(
                embed=discord.Embed(
                    description=(
                        "✦ Your purchase could not be completed. "
                        "Please try again."
                    ),
                    color=EMBED_COLOR,
                ),
                view=None,
            )
            return

        if not success:

            await interaction.edit_original_response(
                embed=discord.Embed(
                    description=(
                        f"{booster['emote']} **Not enough Glimmers**\n\n"
                        f"You need **{booster['price']:,}** "
                        f"{GLIMMER_EMOTE}."
                    ),
                    color=EMBED_COLOR,
                ),
                view=None,
            )
            return

        await interaction.edit_original_response(
            embed=discord.Embed(
                description=(
                    f"{booster['emote']} **{booster['name']}**\n\n"
                    f"Your {booster['emote']} **{booster['name']}** "
                    "has been successfully bought.\n\n"
                    "✦ This booster is valid for **24 hours** "
                    "once activated.\n\n"
                    "✦ Bought tickets do not expire before activation.\n\n"
                    "To activate it, use `/activate boost`."
                ),
                color=EMBED_COLOR,
            ),
            view=None,
        )


# ============================================================
# INDIVIDUAL SHOP BUTTONS
# ============================================================

class ShopButton(discord.ui.Button):

    def __init__(
        self,
        user_id: int,
        booster_id: str,
        row: int,
    ):

        booster = BOOSTERS[booster_id]

        super().__init__(
            label=f"Buy {booster['name']}",
            style=discord.ButtonStyle.secondary,
            row=row,
        )

        self.user_id = user_id
        self.booster_id = booster_id

    async def callback(self, interaction: discord.Interaction):

        if interaction.user.id != self.user_id:

            await interaction.response.send_message(
                "This shop belongs to another player."
            )
            return

        booster = BOOSTERS[self.booster_id]

        embed = discord.Embed(
            description=(
                f"{booster['emote']} **{booster['name']}**\n\n"
                f"{booster['description']}\n\n"
                f"{GLIMMER_EMOTE} **Price:** "
                f"**{booster['price']:,}**\n\n"
                "✦ Valid for **24 hours** once activated.\n"
                "✦ Bought tickets do not expire before activation.\n\n"
                "Are you sure you want to purchase "
                "this Booster Ticket?"
            ),
            color=EMBED_COLOR,
        )

        await interaction.response.send_message(
            embed=embed,
            view=ConfirmPurchaseView(
                self.user_id,
                self.booster_id,
            ),
        )


# ============================================================
# SHOP VIEW
# ============================================================

class ShopView(discord.ui.View):

    def __init__(self, user_id: int):

        super().__init__(timeout=300)

        # Two buttons per row make each button wider.
        # Original secondary style and labels are preserved.

        button_layout = [
            ("sunflare", 0),
            ("moonveil", 0),
            ("starbox", 1),
            ("glimmerfall", 1),
            ("dreamstep", 2),
        ]

        for booster_id, row in button_layout:

            self.add_item(
                ShopButton(
                    user_id=user_id,
                    booster_id=booster_id,
                    row=row,
                )
            )


# ============================================================
# ACTIVATION VIEW
# ============================================================

class ActivateView(discord.ui.View):

    def __init__(self, user_id: int, tickets: list):

        super().__init__(timeout=60)

        for ticket_id, booster_id, source in tickets:

            booster = BOOSTERS.get(booster_id)

            if booster is None:
                continue

            button = discord.ui.Button(
                label=booster["name"],
                style=discord.ButtonStyle.secondary,
                emoji=booster["emote"],
            )

            async def callback(
                interaction: discord.Interaction,
                ticket_id=ticket_id,
                booster_id=booster_id,
                source=source,
            ):

                if interaction.user.id != user_id:

                    await interaction.response.send_message(
                        "These Booster Tickets belong to another player."
                    )
                    return

                await interaction.response.defer(thinking=True)

                try:

                    counts = await asyncio.to_thread(
                        get_daily_source_activation_counts,
                        user_id,
                    )

                    total_count = counts["daily"] + counts["shop"]

                    source_limit = (
                        1 if source == "daily" else 2
                    )

                    if total_count >= MAX_DAILY_ACTIVATIONS:

                        message = (
                            "✦ You have already activated "
                            "**2 boosters today**."
                        )

                    elif counts[source] >= source_limit:

                        if source == "daily":

                            message = (
                                "✦ You have already activated "
                                "your daily Booster today."
                            )

                        else:

                            message = (
                                "✦ You have already activated "
                                "2 bought Boosters today."
                            )

                    else:

                        message = None

                    if message:

                        await interaction.edit_original_response(
                            embed=discord.Embed(
                                description=message,
                                color=EMBED_COLOR,
                            ),
                            view=None,
                        )
                        return

                    expires_at = await asyncio.to_thread(
                        activate_ticket,
                        ticket_id,
                        user_id,
                        booster_id,
                        source,
                    )

                    if expires_at is None:

                        await interaction.edit_original_response(
                            embed=discord.Embed(
                                description=(
                                    "✦ This Booster Ticket has expired, "
                                    "or is no longer available for activation."
                                ),
                                color=EMBED_COLOR,
                            ),
                            view=None,
                        )
                        return

                    booster = BOOSTERS[booster_id]

                    await interaction.edit_original_response(
                        embed=discord.Embed(
                            description=(
                                f"{booster['emote']} "
                                f"**{booster['name']} ACTIVATED**\n\n"
                                f"{booster['description']}\n\n"
                                "✦ Active for **24 hours**.\n"
                                f"✦ Activations today: "
                                f"**{total_count + 1}/2**"
                            ),
                            color=EMBED_COLOR,
                        ),
                        view=None,
                    )

                except Exception as error:

                    print(
                        f"[BOOSTER ACTIVATION] Turso error: {error}"
                    )

                    await interaction.edit_original_response(
                        embed=discord.Embed(
                            description=(
                                "✦ The Cabinet couldn't activate "
                                "this Booster. Please try again."
                            ),
                            color=EMBED_COLOR,
                        ),
                        view=None,
                    )

            button.callback = callback
            self.add_item(button)


# ============================================================
# BOOSTER SHOP COMMAND
# ============================================================

class Booster(commands.GroupCog, name="booster"):

    def __init__(self, bot: commands.Bot):

        self.bot = bot

    @app_commands.command(
        name="shop",
        description="Browse and purchase Booster Tickets.",
    )
    async def shop(self, interaction: discord.Interaction):

        # Six artwork images in the exact requested sequence.
        # No descriptions or price text on the shop display.

        embeds = []

        for image_url in SHOP_IMAGES:

            embed = discord.Embed(
                color=EMBED_COLOR,
            )

            embed.set_image(url=image_url)

            embeds.append(embed)

        # Decorative footer artwork.

        footer_embed = discord.Embed(
            color=EMBED_COLOR,
        )

        footer_embed.set_image(url=FOOTER_URL)

        embeds.append(footer_embed)

        # Public shop with all five purchase buttons.

        await interaction.response.send_message(
            embeds=embeds,
            view=ShopView(interaction.user.id),
        )


# ============================================================
# BOOSTER ACTIVATION COMMAND
# ============================================================

class Activate(commands.GroupCog, name="activate"):

    def __init__(self, bot: commands.Bot):

        self.bot = bot

    @app_commands.command(
        name="boost",
        description="Activate one of your Booster Tickets.",
    )
    async def boost(self, interaction: discord.Interaction):

        user_id = interaction.user.id

        await interaction.response.defer(thinking=True)

        try:

            counts, tickets = await asyncio.to_thread(
                get_activation_data,
                user_id,
            )

        except Exception as error:

            print(f"[ACTIVATE BOOST] Turso error: {error}")

            await interaction.followup.send(
                "The Cabinet is temporarily unable to access "
                "your Booster records. Please try again."
            )
            return

        total_count = counts["daily"] + counts["shop"]

        if total_count >= MAX_DAILY_ACTIVATIONS:

            await interaction.followup.send(
                embed=discord.Embed(
                    description=(
                        "✦ ───── ⋆⋅☆⋅⋆ ───── ✦\n\n"
                        "**Daily Booster Limit Reached**\n\n"
                        "You have already activated "
                        "**2 boosters today**.\n\n"
                        "✦ Maximum 1 daily Booster\n"
                        "✦ Maximum 2 shop Boosters\n\n"
                        "✦ ───── ⋆⋅☆⋅⋆ ───── ✦"
                    ),
                    color=EMBED_COLOR,
                ),
            )
            return

        if not tickets:

            await interaction.followup.send(
                embed=discord.Embed(
                    description=(
                        "✦ ───── ⋆⋅☆⋅⋆ ───── ✦\n\n"
                        f"{GLIMMER_EMOTE} **No Booster Tickets**\n\n"
                        "You don't have a valid Booster Ticket waiting.\n\n"
                        "✧ Use `/daily` to receive one.\n"
                        "✧ Or visit `/booster shop` to buy one.\n\n"
                        "✦ ───── ⋆⋅☆⋅⋆ ───── ✦"
                    ),
                    color=EMBED_COLOR,
                ),
            )
            return

        available_buttons = []

        for ticket_id, booster_id, source in tickets:

            source_limit = (
                1 if source == "daily" else 2
            )

            if counts.get(source, 0) >= source_limit:
                continue

            if booster_id not in BOOSTERS:
                continue

            available_buttons.append(
                (ticket_id, booster_id, source)
            )

        if not available_buttons:

            await interaction.followup.send(
                embed=discord.Embed(
                    description=(
                        "✦ ───── ⋆⋅☆⋅⋆ ───── ✦\n\n"
                        "**No Booster Available**\n\n"
                        "You have reached the activation limit "
                        "for the Booster Tickets available today.\n\n"
                        "✦ ───── ⋆⋅☆⋅⋆ ───── ✦"
                    ),
                    color=EMBED_COLOR,
                ),
            )
            return

        await interaction.followup.send(
            embed=discord.Embed(
                description=(
                    "✦ ───── ⋆⋅☆⋅⋆ ───── ✦\n\n"
                    "**Choose a Booster**\n\n"
                    "Select the Booster Ticket you want to activate.\n\n"
                    "✦ Active for **24 hours**.\n"
                    "✦ Maximum 2 activations per UTC day.\n\n"
                    f"✦ Activations today: **{total_count}/2**\n\n"
                    "✦ ───── ⋆⋅☆⋅⋆ ───── ✦"
                ),
                color=EMBED_COLOR,
            ),
            view=ActivateView(
                user_id,
                available_buttons,
            ),
        )


# ============================================================
# SETUP
# ============================================================

async def setup(bot: commands.Bot):

    await asyncio.to_thread(
        initialize_booster_database
    )

    await bot.add_cog(Booster(bot))
    await bot.add_cog(Activate(bot))
