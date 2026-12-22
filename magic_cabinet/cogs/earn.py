
"""Magic Cabinet earn command."""

import asyncio
import traceback
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands

from magic_cabinet.database import (
    get_connection,
    initialize_database,
)
from magic_cabinet.weekly_tracker import record_weekly_progress


EMBED_COLOR = discord.Color.from_str("#4E0017")
GLIMMER_EMOTE = "<:glimmer:1554842064464773172>"

COOLDOWN_SECONDS = 60 * 60
FIRST_EARNING = 100
EARNING_INCREASE = 10

# Prevent simultaneous claims inside this bot process.
_EARN_LOCKS = {}


def get_user_lock(user_id: int):
    if user_id not in _EARN_LOCKS:
        _EARN_LOCKS[user_id] = asyncio.Lock()

    return _EARN_LOCKS[user_id]


def initialize_earn_database():
    """Initialize the shared database and verify earn_data."""

    initialize_database()

    with get_connection() as connection:
        columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(earn_data)"
            ).fetchall()
        }

        required = {
            "last_earn_at",
            "daily_earnings",
            "reset_date",
        }

        missing = required - columns

        if missing:
            raise RuntimeError(
                f"Missing earn_data columns: {missing}"
            )

    print("[EARN] Database initialized successfully.")


def is_registered(user_id: int) -> bool:
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT user_id
            FROM players
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()

    return row is not None


def add_glimmers(user_id: int, amount: int) -> int:
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO balances (user_id, glimmers)
            VALUES (?, ?)
            ON CONFLICT(user_id)
            DO UPDATE SET
                glimmers = balances.glimmers + excluded.glimmers
            """,
            (user_id, amount),
        )

        row = connection.execute(
            """
            SELECT glimmers
            FROM balances
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()

    return row["glimmers"]


def get_earn_data(user_id: int):
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT last_earn_at, daily_earnings, reset_date
            FROM earn_data
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()

        if row is None:
            today = datetime.now(
                timezone.utc
            ).date().isoformat()

            connection.execute(
                """
                INSERT INTO earn_data (
                    user_id,
                    last_earn_at,
                    daily_earnings,
                    reset_date
                )
                VALUES (?, NULL, ?, ?)
                """,
                (
                    user_id,
                    FIRST_EARNING,
                    today,
                ),
            )

            return {
                "last_earn_at": None,
                "daily_earnings": FIRST_EARNING,
                "reset_date": today,
            }

    return {
        "last_earn_at": row["last_earn_at"],
        "daily_earnings": row["daily_earnings"],
        "reset_date": row["reset_date"],
    }


def reset_daily_earnings_if_needed(user_id: int):
    today = datetime.now(
        timezone.utc
    ).date().isoformat()

    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT reset_date
            FROM earn_data
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()

        if row is None:
            connection.execute(
                """
                INSERT INTO earn_data (
                    user_id,
                    daily_earnings,
                    reset_date
                )
                VALUES (?, ?, ?)
                """,
                (
                    user_id,
                    FIRST_EARNING,
                    today,
                ),
            )

        elif row["reset_date"] != today:
            connection.execute(
                """
                UPDATE earn_data
                SET daily_earnings = ?,
                    reset_date = ?
                WHERE user_id = ?
                """,
                (
                    FIRST_EARNING,
                    today,
                    user_id,
                ),
            )


def process_earn(user_id: int, now: datetime):
    """Process an hourly earning claim."""

    if not is_registered(user_id):
        return {
            "status": "not_registered"
        }

    reset_daily_earnings_if_needed(user_id)

    data = get_earn_data(user_id)

    last_earn_at = data["last_earn_at"]
    earning_amount = data["daily_earnings"]

    if last_earn_at:
        last_earn = datetime.fromisoformat(last_earn_at)

        if last_earn.tzinfo is None:
            last_earn = last_earn.replace(
                tzinfo=timezone.utc
            )

        elapsed = (
            now - last_earn
        ).total_seconds()

        if elapsed < COOLDOWN_SECONDS:
            remaining = int(
                COOLDOWN_SECONDS - elapsed
            )

            return {
                "status": "cooldown",
                "remaining": remaining,
            }

    # --------------------------------------------------------
    # GIVE GLIMMERS
    # --------------------------------------------------------

    new_balance = add_glimmers(
        user_id,
        earning_amount,
    )

    # --------------------------------------------------------
    # WEEKLY CHALLENGE TRACKING
    # --------------------------------------------------------

    try:
        record_weekly_progress(
            user_id,
            "earn",
            1,
        )

    except Exception as error:
        # A weekly tracking failure must not cancel
        # an already successful earning claim.
        print(
            f"[EARN WEEKLY TRACKER ERROR] {error}"
        )

    # --------------------------------------------------------
    # UPDATE EARNING DATA
    # --------------------------------------------------------

    next_amount = (
        earning_amount + EARNING_INCREASE
    )

    with get_connection() as connection:
        connection.execute(
            """
            UPDATE earn_data
            SET last_earn_at = ?,
                daily_earnings = ?
            WHERE user_id = ?
            """,
            (
                now.isoformat(),
                next_amount,
                user_id,
            ),
        )

    return {
        "status": "success",
        "earning_amount": earning_amount,
        "new_balance": new_balance,
    }


# ============================================================
# EARN COG
# ============================================================

class Earn(commands.Cog):
    """Magic Cabinet earning commands."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(
        name="earn",
        description="Earn hourly Glimmers.",
    )
    async def earn(
        self,
        interaction: discord.Interaction,
    ):
        await interaction.response.defer(
            thinking=True,
            ephemeral=False,
        )

        user_id = interaction.user.id
        now = datetime.now(timezone.utc)

        try:
            async with get_user_lock(user_id):
                result = await asyncio.to_thread(
                    process_earn,
                    user_id,
                    now,
                )

            # ------------------------------------------------
            # NOT REGISTERED
            # ------------------------------------------------

            if result["status"] == "not_registered":
                embed = discord.Embed(
                    description=(
                        "You haven't awakened your Cabinet yet.\n\n"
                        "-# ✦ Use `/magic awaken` to begin."
                    ),
                    color=EMBED_COLOR,
                )

                await interaction.edit_original_response(
                    content=None,
                    embed=embed,
                )
                return

            # ------------------------------------------------
            # COOLDOWN
            # ------------------------------------------------

            if result["status"] == "cooldown":
                remaining = result["remaining"]

                hours = remaining // 3600
                minutes = (remaining % 3600) // 60
                seconds = remaining % 60

                if hours:
                    cooldown_text = (
                        f"{hours}h {minutes}m"
                    )
                elif minutes:
                    cooldown_text = (
                        f"{minutes}m {seconds}s"
                    )
                else:
                    cooldown_text = f"{seconds}s"

                embed = discord.Embed(
                    description=(
                        "Your purse is still resting. ✦\n\n"
                        f"-# Come back in **{cooldown_text}** "
                        "to `/earn` again."
                    ),
                    color=EMBED_COLOR,
                )

                await interaction.edit_original_response(
                    content=None,
                    embed=embed,
                )
                return

            # ------------------------------------------------
            # SUCCESS
            # ------------------------------------------------

            earning_amount = result["earning_amount"]
            new_balance = result["new_balance"]

            embed = discord.Embed(
                description=(
                    "╭────────────── ✦ ──────────────╮\n"
                    f"You earned **{earning_amount}** "
                    f"{GLIMMER_EMOTE} Glimmers!\n\n"
                    f"**New balance:** {new_balance:,} "
                    f"{GLIMMER_EMOTE}\n\n"
                    "-# ✦ Come back after 1 hour to `/earn` again."
                ),
                color=EMBED_COLOR,
            )

            await interaction.edit_original_response(
                content=None,
                embed=embed,
            )

        except Exception as error:
            print(
                f"[EARN ERROR] {type(error).__name__}: {error}"
            )
            traceback.print_exc()

            try:
                await interaction.edit_original_response(
                    content=(
                        "Something went wrong while processing "
                        "your earnings. Please try again."
                    ),
                    embed=None,
                )
            except Exception as response_error:
                print(
                    "[EARN RESPONSE ERROR] "
                    f"{type(response_error).__name__}: "
                    f"{response_error}"
                )


# ============================================================
# SETUP
# ============================================================

async def setup(bot: commands.Bot):
    await asyncio.to_thread(
        initialize_earn_database
    )

    await bot.add_cog(Earn(bot))
