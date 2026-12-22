
"""Magic Cabinet reward center."""

import asyncio
import random
from io import BytesIO

import aiohttp
import discord
from PIL import Image, ImageDraw
from discord import app_commands
from discord.ext import commands

from magic_cabinet.database import get_connection


EMBED_COLOR = discord.Color.from_str("#4E0017")
GLIMMER_EMOTE = "<:glimmer:1554842064464773172>"
MAGIC_EMOTE = "<:magic:1556011745770741832>"

WEEKLY_GRAND_GLIMMERS = 25_000

# Blind Box animation frames
BLIND_BOX_FRAMES = [
    "https://raw.githubusercontent.com/shibu246800/Yeosang-s-magic-cabinet-/refs/heads/main/magic_cabinet/cogs/profile/Untitled18_20261005113854.png",
    "https://raw.githubusercontent.com/shibu246800/Yeosang-s-magic-cabinet-/refs/heads/main/magic_cabinet/cogs/profile/Untitled18_20261005113858.png",
    "https://raw.githubusercontent.com/shibu246800/Yeosang-s-magic-cabinet-/refs/heads/main/magic_cabinet/cogs/profile/Untitled18_20261005113858.png",
    "https://raw.githubusercontent.com/shibu246800/Yeosang-s-magic-cabinet-/refs/heads/main/magic_cabinet/cogs/profile/Untitled18_20261005113908.png",
]

CARD_WIDTH = 450
CARD_HEIGHT = 630

TEMPLATE_WIDTH = 480
TEMPLATE_HEIGHT = 660

CARD_GAP = 70
ROW_GAP = 35

BACKGROUND = (0, 0, 0, 0)
GOLD = (212, 175, 55, 255)
LIGHT_GOLD = (238, 220, 160, 255)

# Database rarity values
RARE_RARITY = "★★"
EPIC_RARITY = "★★★"

BLIND_BOX_VAULTS = ("BB", "GG", "BG")


# --------------------------------------------------
# DATABASE INITIALIZATION
# --------------------------------------------------

def initialize_rewards_database():
    with get_connection() as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS blind_boxes (
                user_id INTEGER PRIMARY KEY,
                quantity INTEGER NOT NULL DEFAULT 0
            )
            """
        )


# --------------------------------------------------
# WEEKLY REWARDS
# --------------------------------------------------

def get_pending_rewards(user_id: int):
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT reward_id, reward_type, amount, task_id
            FROM weekly_pending_rewards
            WHERE user_id = ? AND claimed = 0
            ORDER BY reward_id ASC
            """,
            (user_id,),
        ).fetchall()

    return [dict(row) for row in rows]


def get_blind_box_count(user_id: int) -> int:
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT quantity
            FROM blind_boxes
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()

    return int(row["quantity"]) if row else 0


def add_blind_boxes(user_id: int, amount: int):
    if amount <= 0:
        return

    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO blind_boxes (user_id, quantity)
            VALUES (?, ?)
            ON CONFLICT(user_id)
            DO UPDATE SET
                quantity = blind_boxes.quantity + excluded.quantity
            """,
            (user_id, amount),
        )


def remove_blind_box(user_id: int) -> bool:
    with get_connection() as connection:
        cursor = connection.execute(
            """
            UPDATE blind_boxes
            SET quantity = quantity - 1
            WHERE user_id = ? AND quantity > 0
            """,
            (user_id,),
        )

        return cursor.rowcount > 0


# --------------------------------------------------
# BLIND BOX CARD SELECTION
# --------------------------------------------------

def choose_blind_box_cards(user_id: int):
    """
    Fetch currently uploaded Rare and Epic cards from Turso.

    Only regular BB, GG and BG cards are eligible.
    Duplicate cards are allowed.
    """

    with get_connection() as connection:

        rows = connection.execute(
            """
            SELECT
                card_id,
                collection_id,
                rarity,
                vault,
                image_url
            FROM cards
            WHERE rarity IN (?, ?)
              AND vault IN (?, ?, ?)
            """,
            (
                RARE_RARITY,
                EPIC_RARITY,
                *BLIND_BOX_VAULTS,
            ),
        ).fetchall()

        eligible_cards = [
            {
                "id": int(row["card_id"]),
                "collection_id": row["collection_id"],
                "rarity": row["rarity"],
                "vault": row["vault"],
                "image": row["image_url"],
            }
            for row in rows
            if row["image_url"]
        ]

        if not eligible_cards:
            return {
                "status": "empty_pool",
                "cards": [],
            }

        selected_cards = random.choices(
            eligible_cards,
            k=5,
        )

        cursor = connection.execute(
            """
            UPDATE blind_boxes
            SET quantity = quantity - 1
            WHERE user_id = ?
              AND quantity > 0
            """,
            (user_id,),
        )

        if cursor.rowcount == 0:
            return {
                "status": "no_box",
                "cards": [],
            }

        return {
            "status": "success",
            "cards": selected_cards,
        }


# --------------------------------------------------
# BAG SYSTEM
# --------------------------------------------------

def get_bag_quantity(user_id: int, card_id: int) -> int:
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT quantity
            FROM bag
            WHERE user_id = ? AND card_id = ?
            """,
            (user_id, card_id),
        ).fetchone()

    return int(row["quantity"]) if row else 0


def add_to_bag(user_id: int, card_id: int):
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO bag (user_id, card_id, quantity)
            VALUES (?, ?, 1)
            ON CONFLICT(user_id, card_id)
            DO UPDATE SET quantity = bag.quantity + 1
            """,
            (user_id, card_id),
        )

        row = connection.execute(
            """
            SELECT quantity
            FROM bag
            WHERE user_id = ? AND card_id = ?
            """,
            (user_id, card_id),
        ).fetchone()

    return row["quantity"], row["quantity"] == 1


def add_blind_box_cards(user_id: int, cards: list[dict]):
    """Add all five revealed cards to the player's Bag."""

    with get_connection() as connection:
        for card in cards:
            connection.execute(
                """
                INSERT INTO bag (user_id, card_id, quantity)
                VALUES (?, ?, 1)
                ON CONFLICT(user_id, card_id)
                DO UPDATE SET quantity = bag.quantity + 1
                """,
                (user_id, int(card["id"])),
            )


# --------------------------------------------------
# GLIMMERS
# --------------------------------------------------

def add_glimmers(user_id: int, amount: int):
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


# --------------------------------------------------
# WEEKLY EPIC REWARD
# --------------------------------------------------

def choose_new_epic(connection, user_id: int):
    """
    Select a currently uploaded Epic card from Turso.

    Newly uploaded cards are automatically included.
    Already-owned cards are excluded.
    """

    rows = connection.execute(
        """
        SELECT
            c.card_id,
            c.collection_id,
            c.rarity,
            c.vault,
            c.image_url
        FROM cards AS c
        WHERE c.rarity = ?
          AND c.vault IN (?, ?, ?)
          AND c.image_url IS NOT NULL
          AND c.image_url != ''
          AND NOT EXISTS (
              SELECT 1
              FROM bag AS b
              WHERE b.user_id = ?
                AND b.card_id = c.card_id
          )
        """,
        (
            EPIC_RARITY,
            *BLIND_BOX_VAULTS,
            user_id,
        ),
    ).fetchall()

    if not rows:
        return None

    row = random.choice(rows)

    return {
        "id": int(row["card_id"]),
        "collection_id": row["collection_id"],
        "rarity": row["rarity"],
        "vault": row["vault"],
        "image": row["image_url"],
    }


# --------------------------------------------------
# BLIND BOX ARTWORK
# --------------------------------------------------

def draw_ornament(draw: ImageDraw.ImageDraw, x: int, y: int):
    draw.ellipse(
        (x - 14, y - 2, x - 10, y + 2),
        fill=LIGHT_GOLD,
    )

    draw.ellipse(
        (x + 10, y - 2, x + 14, y + 2),
        fill=LIGHT_GOLD,
    )

    draw.polygon(
        [
            (x, y - 11),
            (x + 4, y - 4),
            (x + 11, y),
            (x + 4, y + 4),
            (x, y + 11),
            (x - 4, y + 4),
            (x - 11, y),
            (x - 4, y - 4),
        ],
        fill=GOLD,
    )


async def create_blind_box_display(cards: list[dict]) -> BytesIO:
    images = []

    timeout = aiohttp.ClientTimeout(total=30)

    async with aiohttp.ClientSession(timeout=timeout) as session:

        for card in cards:

            async with session.get(card["image"]) as response:
                response.raise_for_status()
                image_data = await response.read()

            image = Image.open(
                BytesIO(image_data)
            ).convert("RGBA")

            image.thumbnail(
                (CARD_WIDTH, CARD_HEIGHT)
            )

            canvas = Image.new(
                "RGBA",
                (TEMPLATE_WIDTH, TEMPLATE_HEIGHT),
                BACKGROUND,
            )

            x = (TEMPLATE_WIDTH - image.width) // 2
            y = (TEMPLATE_HEIGHT - image.height) // 2

            canvas.paste(
                image,
                (x, y),
                image,
            )

            images.append(canvas)

    top_width = (
        TEMPLATE_WIDTH * 3
        + CARD_GAP * 2
    )

    total_height = (
        TEMPLATE_HEIGHT * 2
        + ROW_GAP
    )

    display = Image.new(
        "RGBA",
        (top_width, total_height),
        BACKGROUND,
    )

    draw = ImageDraw.Draw(display)

    # First row: 3 cards
    for index in range(3):

        x = index * (TEMPLATE_WIDTH + CARD_GAP)

        display.alpha_composite(
            images[index],
            (x, 0),
        )

        if index < 2:
            draw_ornament(
                draw,
                x + TEMPLATE_WIDTH + CARD_GAP // 2,
                TEMPLATE_HEIGHT // 2,
            )

    # Second row: 2 centered cards
    bottom_width = (
        TEMPLATE_WIDTH * 2
        + CARD_GAP
    )

    bottom_start = (
        top_width - bottom_width
    ) // 2

    for index in range(2):

        x = (
            bottom_start
            + index * (TEMPLATE_WIDTH + CARD_GAP)
        )

        display.alpha_composite(
            images[index + 3],
            (
                x,
                TEMPLATE_HEIGHT + ROW_GAP,
            ),
        )

        if index == 0:
            draw_ornament(
                draw,
                x + TEMPLATE_WIDTH + CARD_GAP // 2,
                TEMPLATE_HEIGHT + ROW_GAP + TEMPLATE_HEIGHT // 2,
            )

    output = BytesIO()

    display.save(
        output,
        format="PNG",
        optimize=True,
    )

    output.seek(0)

    return output


# --------------------------------------------------
# CLAIM WEEKLY REWARDS
# --------------------------------------------------

def claim_rewards(user_id: int):
    """
    Claim available weekly rewards.

    Individual challenge rewards can be claimed even when
    no unowned Epic card is available.

    The grand reward remains pending until an eligible
    new Epic card becomes available.
    """

    with get_connection() as connection:

        pending = connection.execute(
            """
            SELECT reward_id, reward_type, amount, task_id
            FROM weekly_pending_rewards
            WHERE user_id = ? AND claimed = 0
            ORDER BY reward_id ASC
            """,
            (user_id,),
        ).fetchall()

        if not pending:
            return None

        task_rewards = [
            reward
            for reward in pending
            if reward["reward_type"] == "task_glimmers"
        ]

        grand_rewards = [
            reward
            for reward in pending
            if reward["reward_type"] == "grand_reward"
        ]

        task_glimmers = sum(
            int(reward["amount"])
            for reward in task_rewards
        )

        has_grand = bool(grand_rewards)

        epic_card = None

        if has_grand:
            epic_card = choose_new_epic(
                connection,
                user_id,
            )

        # ------------------------------------------------
        # INDIVIDUAL CHALLENGE REWARDS
        # ------------------------------------------------

        if task_glimmers:

            connection.execute(
                """
                INSERT INTO balances (user_id, glimmers)
                VALUES (?, ?)
                ON CONFLICT(user_id)
                DO UPDATE SET
                    glimmers = balances.glimmers + excluded.glimmers
                """,
                (
                    user_id,
                    task_glimmers,
                ),
            )

            task_ids = [
                int(reward["reward_id"])
                for reward in task_rewards
            ]

            placeholders = ",".join(
                "?" for _ in task_ids
            )

            connection.execute(
                f"""
                UPDATE weekly_pending_rewards
                SET claimed = 1
                WHERE user_id = ?
                  AND reward_id IN ({placeholders})
                  AND claimed = 0
                """,
                (
                    user_id,
                    *task_ids,
                ),
            )

        # ------------------------------------------------
        # GRAND REWARD
        # ------------------------------------------------

        grand_claimed = False

        if has_grand and epic_card is not None:

            connection.execute(
                """
                INSERT INTO balances (user_id, glimmers)
                VALUES (?, ?)
                ON CONFLICT(user_id)
                DO UPDATE SET
                    glimmers = balances.glimmers + excluded.glimmers
                """,
                (
                    user_id,
                    WEEKLY_GRAND_GLIMMERS,
                ),
            )

            connection.execute(
                """
                INSERT INTO bag (user_id, card_id, quantity)
                VALUES (?, ?, 1)
                ON CONFLICT(user_id, card_id)
                DO UPDATE SET quantity = bag.quantity + 1
                """,
                (
                    user_id,
                    epic_card["id"],
                ),
            )

            connection.execute(
                """
                INSERT INTO blind_boxes (user_id, quantity)
                VALUES (?, 1)
                ON CONFLICT(user_id)
                DO UPDATE SET
                    quantity = blind_boxes.quantity + 1
                """,
                (user_id,),
            )

            grand_ids = [
                int(reward["reward_id"])
                for reward in grand_rewards
            ]

            placeholders = ",".join(
                "?" for _ in grand_ids
            )

            connection.execute(
                f"""
                UPDATE weekly_pending_rewards
                SET claimed = 1
                WHERE user_id = ?
                  AND reward_id IN ({placeholders})
                  AND claimed = 0
                """,
                (
                    user_id,
                    *grand_ids,
                ),
            )

            grand_claimed = True

        return {
            "task_glimmers": task_glimmers,
            "grand_glimmers": (
                WEEKLY_GRAND_GLIMMERS
                if grand_claimed
                else 0
            ),
            "total_glimmers": (
                task_glimmers
                + (
                    WEEKLY_GRAND_GLIMMERS
                    if grand_claimed
                    else 0
                )
            ),
            "epic": epic_card if grand_claimed else None,
            "blind_boxes": 1 if grand_claimed else 0,
            "grand_pending_no_epic": (
                has_grand and not grand_claimed
            ),
        }


# --------------------------------------------------
# REWARD EMBED
# --------------------------------------------------

def build_reward_embed(
    user: discord.User | discord.Member,
    pending,
):

    task_total = sum(
        int(reward["amount"])
        for reward in pending
        if reward["reward_type"] == "task_glimmers"
    )

    has_grand = any(
        reward["reward_type"] == "grand_reward"
        for reward in pending
    )

    lines = [
        f"**{user.mention}**",
        "",
        "✦ ───── ⋆⋅☆⋅⋆ ───── ✦",
        "",
        "**REWARDS WAITING**",
        "",
    ]

    if task_total:
        lines.append(
            f"+ **{task_total:,}** {GLIMMER_EMOTE}"
        )

    if has_grand:
        lines.extend(
            [
                "",
                "**Weekly Grand Reward**",
                f"+ **{WEEKLY_GRAND_GLIMMERS:,}** {GLIMMER_EMOTE}",
                f"+ **1 Blind Box** {MAGIC_EMOTE}",
                "+ **1 NEW Epic card**",
            ]
        )

    lines.extend(
        [
            "",
            "✦ ───── ⋆⋅☆⋅⋆ ───── ✦",
            "",
            "-# ✧ Claim everything waiting for you.",
        ]
    )

    return discord.Embed(
        description="\n".join(lines),
        color=EMBED_COLOR,
    )


# --------------------------------------------------
# REWARDS VIEW
# --------------------------------------------------

class RewardsView(discord.ui.View):

    def __init__(self, user_id: int):
        super().__init__(timeout=120)
        self.user_id = user_id

    @discord.ui.button(
        label="Claim",
        emoji="⬇️",
        style=discord.ButtonStyle.danger,
    )
    async def claim(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):

        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                embed=discord.Embed(
                    description="✦ These rewards belong to another player.",
                    color=EMBED_COLOR,
                ),
                ephemeral=True,
            )
            return

        await interaction.response.defer()

        try:

            result = await asyncio.to_thread(
                claim_rewards,
                interaction.user.id,
            )

            if result is None:
                await interaction.followup.send(
                    embed=discord.Embed(
                        description="✦ You have no rewards waiting.",
                        color=EMBED_COLOR,
                    ),
                    ephemeral=True,
                )
                return

            lines = [
                f"**{interaction.user.mention}**",
                "",
                "✦ ───── ⋆⋅☆⋅⋆ ───── ✦",
                "",
            ]

            if result["task_glimmers"]:
                lines.extend(
                    [
                        "**Challenge Rewards Claimed!**",
                        f"+ **{result['task_glimmers']:,}** {GLIMMER_EMOTE}",
                    ]
                )

            if result["grand_glimmers"]:
                lines.extend(
                    [
                        "",
                        "**Grand Reward Claimed!**",
                        f"+ **{result['grand_glimmers']:,}** {GLIMMER_EMOTE}",
                        "+ **1 NEW Epic card**",
                        "+ **1 Blind Box**",
                    ]
                )

            if result["grand_pending_no_epic"]:
                lines.extend(
                    [
                        "",
                        "**Grand Reward Still Waiting**",
                        "There are no eligible unowned Epic cards available right now.",
                        "Your grand reward remains safely pending.",
                    ]
                )

            lines.extend(
                [
                    "",
                    "✦ ───── ⋆⋅☆⋅⋆ ───── ✦",
                ]
            )

            button.disabled = True

            await interaction.edit_original_response(
                embed=discord.Embed(
                    description="\n".join(lines),
                    color=EMBED_COLOR,
                ),
                view=self,
            )

        except Exception as error:

            print(f"[REWARDS] Claim error: {error}")

            await interaction.followup.send(
                embed=discord.Embed(
                    description=(
                        "✦ Something went wrong while claiming "
                        "your rewards. Please try again."
                    ),
                    color=EMBED_COLOR,
                ),
                ephemeral=True,
            )


# --------------------------------------------------
# BLIND BOX CLAIM VIEW
# --------------------------------------------------

class BlindBoxView(discord.ui.View):

    def __init__(
        self,
        user_id: int,
        cards: list[dict],
    ):
        super().__init__(timeout=120)

        self.user_id = user_id
        self.cards = cards
        self.claimed = False

    @discord.ui.button(
        label="Claim",
        emoji=MAGIC_EMOTE,
        style=discord.ButtonStyle.danger,
    )
    async def claim(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):

        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                embed=discord.Embed(
                    description="✦ This Blind Box belongs to another player.",
                    color=EMBED_COLOR,
                ),
                ephemeral=True,
            )
            return

        if self.claimed:
            await interaction.response.send_message(
                embed=discord.Embed(
                    description="✦ This Blind Box has already been claimed.",
                    color=EMBED_COLOR,
                ),
                ephemeral=True,
            )
            return

        await interaction.response.defer()

        self.claimed = True

        try:

            await asyncio.to_thread(
                add_blind_box_cards,
                self.user_id,
                self.cards,
            )

            button.disabled = True

            await interaction.edit_original_response(
                attachments=[],
                embeds=[],
                view=self,
            )

            await interaction.followup.send(
                embed=discord.Embed(
                    description=(
                        "✦ Your 5 Blind Box cards have been "
                        "added to your Bag."
                    ),
                    color=EMBED_COLOR,
                ),
                ephemeral=True,
            )

        except Exception as error:

            self.claimed = False

            print(f"[BLIND BOX] Claim error: {error}")

            await interaction.followup.send(
                embed=discord.Embed(
                    description=(
                        "✦ Something went wrong while adding "
                        "your cards. Please try again."
                    ),
                    color=EMBED_COLOR,
                ),
                ephemeral=True,
            )


# --------------------------------------------------
# REWARDS COG
# --------------------------------------------------

class Rewards(commands.Cog):

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    # --------------------------------------------------
    # /REWARDS
    # --------------------------------------------------

    @app_commands.command(
        name="rewards",
        description="View and claim your waiting rewards.",
    )
    async def rewards(
        self,
        interaction: discord.Interaction,
    ):

        await interaction.response.defer(
            thinking=True
        )

        try:

            pending = await asyncio.to_thread(
                get_pending_rewards,
                interaction.user.id,
            )

            if not pending:
                await interaction.edit_original_response(
                    embed=discord.Embed(
                        description=(
                            "✦ You have no rewards waiting right now."
                        ),
                        color=EMBED_COLOR,
                    )
                )
                return

            await interaction.edit_original_response(
                embed=build_reward_embed(
                    interaction.user,
                    pending,
                ),
                view=RewardsView(interaction.user.id),
            )

        except Exception as error:

            print(f"[REWARDS] Display error: {error}")

            await interaction.edit_original_response(
                content=(
                    "Something went wrong while checking "
                    "your rewards. Please try again."
                ),
                embed=None,
            )

    # --------------------------------------------------
    # /BLINDBOX
    # --------------------------------------------------

    @app_commands.command(
        name="blindbox",
        description="Open a Blind Box.",
    )
    async def blindbox(
        self,
        interaction: discord.Interaction,
    ):

        await interaction.response.defer(
            thinking=True
        )

        try:

            result = await asyncio.to_thread(
                choose_blind_box_cards,
                interaction.user.id,
            )

            if result["status"] == "no_box":

                await interaction.delete_original_response()

                await interaction.followup.send(
                    embed=discord.Embed(
                        description="✦ You don't have a Blind Box.",
                        color=EMBED_COLOR,
                    ),
                    ephemeral=True,
                )
                return

            if result["status"] == "empty_pool":

                await interaction.delete_original_response()

                await interaction.followup.send(
                    embed=discord.Embed(
                        description=(
                            "✦ The Blind Box card pool is currently empty. "
                            "Please try again later. Your Blind Box "
                            "has not been consumed."
                        ),
                        color=EMBED_COLOR,
                    ),
                    ephemeral=True,
                )
                return

            cards = result["cards"]

            view = BlindBoxView(
                interaction.user.id,
                cards,
            )

            # Animation frame 1
            await interaction.edit_original_response(
                embed=discord.Embed().set_image(
                    url=BLIND_BOX_FRAMES[0]
                ),
            )

            await asyncio.sleep(5)

            # Animation frame 2
            await interaction.edit_original_response(
                embed=discord.Embed().set_image(
                    url=BLIND_BOX_FRAMES[1]
                ),
            )

            await asyncio.sleep(5)

            # Animation frame 3
            await interaction.edit_original_response(
                embed=discord.Embed().set_image(
                    url=BLIND_BOX_FRAMES[2]
                ),
            )

            await asyncio.sleep(5)

            # Animation frame 4
            await interaction.edit_original_response(
                embed=discord.Embed().set_image(
                    url=BLIND_BOX_FRAMES[3]
                ),
            )

            await asyncio.sleep(5)

            image = await create_blind_box_display(cards)

            await interaction.edit_original_response(
                embed=discord.Embed(
                    color=EMBED_COLOR
                ).set_image(
                    url="attachment://blind_box_cards.png"
                ),
                attachments=[
                    discord.File(
                        image,
                        filename="blind_box_cards.png",
                    )
                ],
                view=view,
            )

        except Exception as error:

            print(f"[BLIND BOX] Opening error: {error}")

            await interaction.edit_original_response(
                content=(
                    "Something went wrong while opening "
                    "your Blind Box. Please contact staff "
                    "before trying again."
                ),
                embed=None,
                attachments=[],
                view=None,
            )


# --------------------------------------------------
# SETUP
# --------------------------------------------------

async def setup(bot: commands.Bot):

    await asyncio.to_thread(
        initialize_rewards_database
    )

    await bot.add_cog(
        Rewards(bot)
    )
