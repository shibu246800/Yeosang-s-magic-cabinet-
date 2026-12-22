
"""Magic Cabinet weekly challenges."""

import asyncio
import json
import random
from datetime import datetime, timezone, timedelta

import discord
from discord import app_commands
from discord.ext import commands

from magic_cabinet.database import get_connection
from magic_cabinet.weekly_tracker import save_weekly_channel


EMBED_COLOR = discord.Color.from_str("#4E0017")

HEADER_URL = (
    "https://raw.githubusercontent.com/shibu246800/"
    "Yeosang-s-magic-cabinet-/refs/heads/main/"
    "magic_cabinet/cogs/profile/"
    "file_00000000547081fab003ef4454847adc.png"
)

FOOTER_URL = (
    "https://raw.githubusercontent.com/shibu246800/"
    "Yeosang-s-magic-cabinet-/refs/heads/main/"
    "magic_cabinet/cogs/profile/"
    "Untitled4_20261219174501.png"
)


# ============================================================
# WEEKLY TASKS
# ============================================================

WEEKLY_TASKS = {
    "drops": {
        "name": "Join Drops",
        "description": "Claim cards from drops.",
        "target": 5,
        "reward": 2500,
    },
    "daily": {
        "name": "Daily Magic",
        "description": "Claim your daily reward.",
        "target": 3,
        "reward": 2500,
    },
    "earn": {
        "name": "Gather Glimmers",
        "description": "Use /earn to collect Glimmers.",
        "target": 5,
        "reward": 2500,
    },
}


# ============================================================
# WEEK CALCULATION
# ============================================================

def get_week_start():
    """Return Monday 00:00 UTC for the current week."""

    now = datetime.now(timezone.utc)

    monday = (
        now - timedelta(days=now.weekday())
    ).replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    )

    return monday.isoformat()


# ============================================================
# CHALLENGE INITIALIZATION
# ============================================================

def get_or_create_weekly_challenge(user_id: int):
    """
    Get the player's current weekly challenge.

    A new weekly set is created automatically when the
    previous week's challenge has expired.

    The weekly starting bonus is awarded only once
    when a new weekly challenge is created.
    """

    week_start = get_week_start()

    with get_connection() as conn:

        row = conn.execute(
            """
            SELECT
                week_started,
                task_data,
                guaranteed_claimed,
                reward_claimed
            FROM weekly_challenges
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()

        # ----------------------------------------------------
        # EXISTING WEEK
        # ----------------------------------------------------

        if row and row["week_started"] == week_start:

            return {
                "week_started": row["week_started"],
                "task_data": row["task_data"],
                "guaranteed_claimed": row["guaranteed_claimed"],
                "reward_claimed": row["reward_claimed"],
            }

        # ----------------------------------------------------
        # NEW WEEK
        # ----------------------------------------------------

        chosen = random.sample(
            list(WEEKLY_TASKS.keys()),
            3,
        )

        tasks = {
            task_id: WEEKLY_TASKS[task_id].copy()
            for task_id in chosen
        }

        task_json = json.dumps(tasks)

        conn.execute(
            """
            INSERT INTO weekly_challenges (
                user_id,
                week_started,
                task_data,
                guaranteed_claimed,
                reward_claimed
            )
            VALUES (?, ?, ?, 0, 0)

            ON CONFLICT (user_id)
            DO UPDATE SET
                week_started = excluded.week_started,
                task_data = excluded.task_data,
                guaranteed_claimed = 0,
                reward_claimed = 0
            """,
            (
                user_id,
                week_start,
                task_json,
            ),
        )

        # Reset the previous week's progress.
        conn.execute(
            """
            DELETE FROM weekly_progress
            WHERE user_id = ?
            """,
            (user_id,),
        )

        # ----------------------------------------------------
        # WEEKLY STARTING BONUS
        # ----------------------------------------------------

        conn.execute(
            """
            INSERT INTO balances (
                user_id,
                glimmers
            )
            VALUES (?, 10000)

            ON CONFLICT (user_id)
            DO UPDATE SET
                glimmers = balances.glimmers + 10000
            """,
            (user_id,),
        )

        return {
            "week_started": week_start,
            "task_data": task_json,
            "guaranteed_claimed": 0,
            "reward_claimed": 0,
        }


# ============================================================
# PROGRESS DISPLAY DATA
# ============================================================

def get_weekly_display_data(user_id: int):
    """Get the current challenges and their progress."""

    challenge = get_or_create_weekly_challenge(user_id)

    task_data = challenge["task_data"]

    if isinstance(task_data, str):
        task_data = json.loads(task_data)

    with get_connection() as conn:

        progress_rows = conn.execute(
            """
            SELECT
                task_id,
                progress,
                completed
            FROM weekly_progress
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchall()

    progress = {
        row["task_id"]: {
            "progress": row["progress"],
            "completed": row["completed"],
        }
        for row in progress_rows
    }

    return task_data, progress


# ============================================================
# WEEKLY COG
# ============================================================

class Weekly(commands.Cog):

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    # ========================================================
    # /WEEKLY
    # ========================================================

    @app_commands.command(
        name="weekly",
        description="View your weekly challenges and rewards.",
    )
    async def weekly(
        self,
        interaction: discord.Interaction,
    ):

        user_id = interaction.user.id

        await interaction.response.defer(
            thinking=True,
        )

        try:

            task_data, progress = await asyncio.to_thread(
                get_weekly_display_data,
                user_id,
            )

            # ------------------------------------------------
            # MAIN EMBED
            # ------------------------------------------------

            embed = discord.Embed(
                title="✦ Weekly Challenges ✦",
                description=(
                    "Complete your challenges to earn Glimmers "
                    "and unlock the grand reward."
                ),
                color=EMBED_COLOR,
            )

            # ------------------------------------------------
            # INDIVIDUAL CHALLENGES
            # ------------------------------------------------

            for task_id, task in task_data.items():

                row = progress.get(task_id)

                current = (
                    row["progress"]
                    if row else 0
                )

                completed = (
                    bool(row["completed"])
                    if row else False
                )

                status = (
                    "✓ Completed"
                    if completed
                    else f"{current}/{task['target']}"
                )

                embed.add_field(
                    name=f"{task['name']} — {status}",
                    value=(
                        f"{task['description']}\n"
                        f"Reward: **{task['reward']:,} Glimmers**"
                    ),
                    inline=False,
                )

            # ------------------------------------------------
            # GRAND REWARD PROGRESS
            # ------------------------------------------------

            completed_count = sum(
                1
                for task_id in task_data
                if (
                    task_id in progress
                    and bool(progress[task_id]["completed"])
                )
            )

            total_challenges = len(task_data)

            embed.add_field(
                name="Grand Reward",
                value=(
                    f"Challenges completed: "
                    f"**{completed_count}/{total_challenges}**\n"
                    "Complete all three to unlock "
                    "**25,000 Glimmers, 1 Epic card, "
                    "and 1 Blind Box**."
                ),
                inline=False,
            )

            # ------------------------------------------------
            # FOOTER
            # ------------------------------------------------

            embed.set_footer(
                text="A new weekly set begins on Monday (UTC)."
            )

            # ------------------------------------------------
            # HEADER IMAGE
            # ------------------------------------------------

            header_embed = discord.Embed(
                color=EMBED_COLOR,
            )

            header_embed.set_image(
                url=HEADER_URL,
            )

            # ------------------------------------------------
            # FOOTER IMAGE
            # ------------------------------------------------

            footer_embed = discord.Embed(
                color=EMBED_COLOR,
            )

            footer_embed.set_image(
                url=FOOTER_URL,
            )

            # ------------------------------------------------
            # SEND EMBEDS
            # ------------------------------------------------

            await interaction.edit_original_response(
                embeds=[
                    header_embed,
                    embed,
                    footer_embed,
                ]
            )

            # ------------------------------------------------
            # SAVE NOTIFICATION CHANNEL
            # ------------------------------------------------

            try:

                await asyncio.to_thread(
                    save_weekly_channel,
                    user_id,
                    interaction.guild_id,
                    interaction.channel_id,
                )

            except Exception as error:

                print(
                    f"[WEEKLY] Channel save error: {error}"
                )

        except Exception as error:

            print(
                f"[WEEKLY] Error loading challenges: {error}"
            )

            await interaction.edit_original_response(
                content=(
                    "Something went wrong while loading your "
                    "weekly challenges. Please try again."
                ),
                embeds=[],
            )


# ============================================================
# SETUP
# ============================================================

async def setup(bot: commands.Bot):

    await bot.add_cog(
        Weekly(bot)
    )
