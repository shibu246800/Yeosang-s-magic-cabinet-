
"""Magic Cabinet Bag."""

import asyncio
import math
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands

from magic_cabinet.database import get_connection


EMBED_COLOR = discord.Color.from_str("#4E0017")
CARDS_PER_PAGE = 12

HEADER_URL = (
    "https://raw.githubusercontent.com/shibu246800/"
    "Yeosang-s-magic-cabinet-/refs/heads/main/"
    "magic_cabinet/cogs/profile/"
    "file_00000000caa48211872d4e797972c0e0.png"
)

DIVIDER_URL = (
    "https://raw.githubusercontent.com/shibu246800/"
    "Yeosang-s-magic-cabinet-/refs/heads/main/"
    "magic_cabinet/cogs/profile/"
    "Untitled4_20261219174501.png"
)

GLIMMER_EMOTE = "<:glimmer:1554842064464773172>"

STARBOX_COST = 1000
STARBOX_COPIES = 4

RARITY_ORDER = {
    "★": 1,
    "★★": 2,
    "★★★": 3,
    "★★★★": 4,
}

FILTERS = {
    "all": "All Duplicates",
    "normal": "Normal",
    "rare": "Rare",
    "epic": "Epic",
    "limited": "Limited",
    "duplicates": "3+ Duplicates",
}


# ============================================================
# TURSO CARD CATALOGUE
# ============================================================

def get_all_card_data() -> dict[int, dict]:
    """
    Fetch ALL uploaded cards directly from Turso.

    No Python card imports are required.

    Newly uploaded cards become available to Bag and Starbox
    automatically.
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
            """
        ).fetchall()

    return {
        int(row["card_id"]): {
            "id": int(row["card_id"]),
            "collection_id": row["collection_id"],
            "stars": row["rarity"],
            "vault": row["vault"],
            "image": row["image_url"],
        }
        for row in rows
    }


# ============================================================
# EMBEDS
# ============================================================

def build_header_embed() -> discord.Embed:
    embed = discord.Embed(color=EMBED_COLOR)
    embed.set_image(url=HEADER_URL)
    return embed


def build_divider_embed() -> discord.Embed:
    embed = discord.Embed(color=EMBED_COLOR)
    embed.set_image(url=DIVIDER_URL)
    return embed


# ============================================================
# BAG INVENTORY
# ============================================================

def get_bag_cards(
    user_id: int,
    filter_name: str = "all",
) -> list[dict]:
    """
    Return duplicate copies from the player's Bag.

    quantity = 1:
        First copy. Not displayed in Bag.

    quantity = 2:
        One duplicate.

    quantity = 3:
        Two duplicates.

    Only copies after the first appear in Bag.
    """

    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT card_id, quantity
            FROM bag
            WHERE user_id = ?
              AND quantity > 1
            """,
            (user_id,),
        ).fetchall()

    if not rows:
        return []

    quantities = {
        int(row["card_id"]): int(row["quantity"])
        for row in rows
    }

    # Get the current card catalogue from Turso.
    card_data = get_all_card_data()

    cards = []

    for card_id, quantity in quantities.items():

        card = card_data.get(card_id)

        # Ignore removed or invalid card references.
        if card is None:
            continue

        duplicates = quantity - 1
        stars = card["stars"]

        if filter_name == "normal" and stars != "★":
            continue

        if filter_name == "rare" and stars != "★★":
            continue

        if filter_name == "epic" and stars != "★★★":
            continue

        if filter_name == "limited" and stars != "★★★★":
            continue

        if filter_name == "duplicates" and duplicates < 3:
            continue

        cards.append(
            {
                **card,
                "quantity": quantity,
                "duplicates": duplicates,
            }
        )

    cards.sort(
        key=lambda card: (
            RARITY_ORDER.get(card["stars"], 99),
            card["id"],
        )
    )

    return cards


def search_bag_cards(
    user_id: int,
    query: str,
) -> list[dict]:
    """Search duplicate cards by Card ID or Collection ID."""

    query = query.strip().upper()

    cards = get_bag_cards(user_id)

    if not query:
        return cards

    if query.isdigit():
        card_id = int(query)

        return [
            card
            for card in cards
            if card["id"] == card_id
        ]

    return [
        card
        for card in cards
        if card["collection_id"].upper() == query
    ]


# ============================================================
# STARBOX EXCHANGE
# ============================================================

def process_starbox_exchange(
    user_id: int,
    card_id: int,
) -> str:
    """
    Exchange an active Starbox for four copies of a card.

    Returns:
        success
        invalid_card
        no_starbox
        insufficient_glimmers
    """

    # Validate against the live Turso catalogue.
    card_data = get_all_card_data()

    if card_id not in card_data:
        return "invalid_card"

    now = datetime.now(timezone.utc).isoformat()

    with get_connection() as connection:

        # Find an active Starbox with an unused exchange.
        ticket = connection.execute(
            """
            SELECT ticket_id
            FROM booster_tickets
            WHERE user_id = ?
              AND booster_id = 'starbox'
              AND activated_at IS NOT NULL
              AND expires_at > ?
              AND uses_remaining > 0
            ORDER BY activated_at ASC
            LIMIT 1
            """,
            (user_id, now),
        ).fetchone()

        if ticket is None:
            return "no_starbox"

        # Deduct the exchange fee.
        balance_update = connection.execute(
            """
            UPDATE balances
            SET glimmers = glimmers - ?
            WHERE user_id = ?
              AND glimmers >= ?
            """,
            (
                STARBOX_COST,
                user_id,
                STARBOX_COST,
            ),
        )

        if balance_update.rowcount != 1:
            return "insufficient_glimmers"

        # Consume one Starbox use.
        booster_update = connection.execute(
            """
            UPDATE booster_tickets
            SET uses_remaining = uses_remaining - 1
            WHERE ticket_id = ?
              AND user_id = ?
              AND booster_id = 'starbox'
              AND uses_remaining > 0
              AND expires_at > ?
            """,
            (
                ticket["ticket_id"],
                user_id,
                now,
            ),
        )

        if booster_update.rowcount != 1:
            raise RuntimeError(
                "Starbox was no longer available."
            )

        # Add four copies without overwriting existing copies.
        connection.execute(
            """
            INSERT INTO bag (
                user_id,
                card_id,
                quantity
            )
            VALUES (?, ?, ?)

            ON CONFLICT(user_id, card_id)
            DO UPDATE SET
                quantity = bag.quantity + excluded.quantity
            """,
            (
                user_id,
                card_id,
                STARBOX_COPIES,
            ),
        )

    return "success"


class StarboxExchangeModal(discord.ui.Modal):

    def __init__(self, user_id: int):

        super().__init__(title="Starbox Exchange")

        self.user_id = user_id

        self.card_id_input = discord.ui.TextInput(
            label="Card ID",
            placeholder="Enter the Card ID you want",
            required=True,
            max_length=10,
        )

        self.add_item(self.card_id_input)

    async def on_submit(
        self,
        interaction: discord.Interaction,
    ) -> None:

        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "✦ This Starbox belongs to another player.",
                ephemeral=True,
            )
            return

        value = self.card_id_input.value.strip()

        if not value.isdigit():
            await interaction.response.send_message(
                "✦ Please enter a valid numerical Card ID.",
                ephemeral=True,
            )
            return

        card_id = int(value)

        await interaction.response.defer(
            ephemeral=True,
            thinking=True,
        )

        try:

            result = await asyncio.to_thread(
                process_starbox_exchange,
                self.user_id,
                card_id,
            )

            card_data = None

            if result == "success":
                all_cards = await asyncio.to_thread(
                    get_all_card_data
                )
                card_data = all_cards.get(card_id)

        except Exception as error:

            print(
                f"[STARBOX EXCHANGE] Turso error: {error}"
            )

            await interaction.followup.send(
                "✦ The Cabinet couldn't complete your exchange. "
                "Please try again.",
                ephemeral=True,
            )
            return

        if result == "invalid_card":

            message = (
                "✦ That Card ID does not exist "
                "in the Cabinet's card catalogue."
            )

        elif result == "no_starbox":

            message = (
                "✦ You don't have an active Starbox "
                "with an unused exchange."
            )

        elif result == "insufficient_glimmers":

            message = (
                f"✦ You need **{STARBOX_COST:,}** "
                f"{GLIMMER_EMOTE} to use Starbox."
            )

        elif result == "success" and card_data:

            message = (
                "✦ **Starbox Exchange Successful!**\n\n"
                f"**Card:** `{card_id}`\n"
                f"**Collection:** "
                f"`{card_data['collection_id']}`\n"
                f"**Copies received:** "
                f"**{STARBOX_COPIES}**\n"
                f"**Cost:** **{STARBOX_COST:,}** "
                f"{GLIMMER_EMOTE}\n\n"
                "Your new copies have been added to your Bag."
            )

        else:

            message = (
                "✦ Your exchange was processed, "
                "but the card details could not be loaded."
            )

        await interaction.followup.send(
            embed=discord.Embed(
                description=message,
                color=EMBED_COLOR,
            ),
            ephemeral=True,
        )


# ============================================================
# BAG VIEW
# ============================================================

class BagView(discord.ui.View):

    def __init__(
        self,
        user_id: int,
        cards: list[dict],
    ):

        super().__init__(timeout=180)

        self.user_id = user_id
        self.cards = cards
        self.page = 0
        self.message = None
        self.filter_name = "all"

        self.update_buttons()

    @property
    def total_pages(self) -> int:

        return max(
            1,
            math.ceil(
                len(self.cards) / CARDS_PER_PAGE
            ),
        )

    def update_buttons(self) -> None:

        self.previous_button.disabled = self.page <= 0

        self.next_button.disabled = (
            self.page >= self.total_pages - 1
        )

    def get_page_cards(self) -> list[dict]:

        start = self.page * CARDS_PER_PAGE

        return self.cards[
            start:start + CARDS_PER_PAGE
        ]

    def build_content_embed(
        self,
        user: discord.User | discord.Member,
    ) -> discord.Embed:

        lines = [
            f"**{user.mention}'s BAG**",
            "",
        ]

        page_cards = self.get_page_cards()

        current_rarity = None

        if not page_cards:

            lines.append("✦ Your Bag is empty.")
            lines.append("")
            lines.append(
                "Only duplicate copies appear here."
            )

        else:

            for card in page_cards:

                rarity = card["stars"]

                if rarity != current_rarity:

                    if current_rarity is not None:
                        lines.append("")

                    lines.append(f"**{rarity}**")

                    current_rarity = rarity

                lines.append(
                    f"`[{card['id']}]` "
                    f"[View]({card['image']}) "
                    f"{card['vault']} × "
                    f"**{card['duplicates']}**"
                )

        lines.extend(
            [
                "",
                f"-# Page {self.page + 1}/{self.total_pages}",
            ]
        )

        return discord.Embed(
            description="\n".join(lines),
            color=EMBED_COLOR,
        )

    def get_embeds(
        self,
        user: discord.User | discord.Member,
    ) -> list[discord.Embed]:

        return [
            build_header_embed(),
            self.build_content_embed(user),
            build_divider_embed(),
        ]

    async def interaction_check(
        self,
        interaction: discord.Interaction,
    ) -> bool:

        if interaction.user.id != self.user_id:

            await interaction.response.send_message(
                "✦ This Bag belongs to another player.",
                ephemeral=True,
            )

            return False

        return True

    # --------------------------------------------------------
    # PREVIOUS PAGE
    # --------------------------------------------------------

    @discord.ui.button(
        label="《",
        style=discord.ButtonStyle.secondary,
        row=0,
    )
    async def previous_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:

        if self.page > 0:
            self.page -= 1

        self.update_buttons()

        await interaction.response.edit_message(
            embeds=self.get_embeds(interaction.user),
            view=self,
        )

    # --------------------------------------------------------
    # NEXT PAGE
    # --------------------------------------------------------

    @discord.ui.button(
        label="》",
        style=discord.ButtonStyle.secondary,
        row=0,
    )
    async def next_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:

        if self.page < self.total_pages - 1:
            self.page += 1

        self.update_buttons()

        await interaction.response.edit_message(
            embeds=self.get_embeds(interaction.user),
            view=self,
        )

    # --------------------------------------------------------
    # SORT
    # --------------------------------------------------------

    @discord.ui.button(
        label="Sort",
        style=discord.ButtonStyle.secondary,
        row=0,
    )
    async def sort_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:

        await interaction.response.send_message(
            embed=discord.Embed(
                description=(
                    "✦ Choose how you want to sort your Bag."
                ),
                color=EMBED_COLOR,
            ),
            view=SortView(
                self,
                self.user_id,
            ),
            ephemeral=True,
        )

    # --------------------------------------------------------
    # SEARCH
    # --------------------------------------------------------

    @discord.ui.button(
        label="Search",
        style=discord.ButtonStyle.secondary,
        row=0,
    )
    async def search_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:

        await interaction.response.send_modal(
            BagSearchModal(
                self,
                self.user_id,
            )
        )


# ============================================================
# SORT SELECT
# ============================================================

class SortSelect(discord.ui.Select):

    def __init__(
        self,
        parent_view: BagView,
        user_id: int,
    ):

        self.parent_view = parent_view
        self.user_id = user_id

        options = [
            discord.SelectOption(
                label="All Duplicates",
                value="all",
                description="Show all duplicate cards.",
            ),
            discord.SelectOption(
                label="Normal",
                value="normal",
                description="Show Normal duplicates.",
            ),
            discord.SelectOption(
                label="Rare",
                value="rare",
                description="Show Rare duplicates.",
            ),
            discord.SelectOption(
                label="Epic",
                value="epic",
                description="Show Epic duplicates.",
            ),
            discord.SelectOption(
                label="Limited",
                value="limited",
                description="Show Limited duplicates.",
            ),
            discord.SelectOption(
                label="3+ Duplicates",
                value="duplicates",
                description=(
                    "Show cards with at least "
                    "3 extra copies."
                ),
            ),
        ]

        super().__init__(
            placeholder="Choose a Bag filter",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(
        self,
        interaction: discord.Interaction,
    ) -> None:

        if interaction.user.id != self.user_id:

            await interaction.response.send_message(
                "✦ This Bag belongs to another player.",
                ephemeral=True,
            )

            return

        await interaction.response.defer()

        selected = self.values[0]

        view = self.parent_view

        cards = await asyncio.to_thread(
            get_bag_cards,
            self.user_id,
            selected,
        )

        view.filter_name = selected
        view.cards = cards
        view.page = 0

        view.update_buttons()

        if view.message is not None:

            await view.message.edit(
                embeds=view.get_embeds(
                    interaction.user
                ),
                view=view,
            )

        await interaction.edit_original_response(
            content="✦ Bag filter applied.",
            embed=None,
            view=None,
        )


class SortView(discord.ui.View):

    def __init__(
        self,
        parent_view: BagView,
        user_id: int,
    ):

        super().__init__(timeout=60)

        self.add_item(
            SortSelect(
                parent_view,
                user_id,
            )
        )


# ============================================================
# BAG SEARCH MODAL
# ============================================================

class BagSearchModal(discord.ui.Modal):

    def __init__(
        self,
        parent_view: BagView,
        user_id: int,
    ):

        super().__init__(title="Search Bag")

        self.parent_view = parent_view
        self.user_id = user_id

        self.search = discord.ui.TextInput(
            label="Card ID or Collection ID",
            placeholder="Enter a Card ID or Collection ID",
            required=True,
            max_length=50,
        )

        self.add_item(self.search)

    async def on_submit(
        self,
        interaction: discord.Interaction,
    ) -> None:

        if interaction.user.id != self.user_id:

            await interaction.response.send_message(
                "✦ This Bag belongs to another player.",
                ephemeral=True,
            )

            return

        await interaction.response.defer(
            ephemeral=True
        )

        view = self.parent_view

        cards = await asyncio.to_thread(
            search_bag_cards,
            self.user_id,
            self.search.value,
        )

        view.cards = cards
        view.page = 0
        view.filter_name = "search"

        view.update_buttons()

        if view.message is not None:

            await view.message.edit(
                embeds=view.get_embeds(
                    interaction.user
                ),
                view=view,
            )

        await interaction.followup.send(
            "✦ Bag search applied.",
            ephemeral=True,
        )


# ============================================================
# BAG COMMAND
# ============================================================

class Bag(commands.Cog):

    def __init__(
        self,
        bot: commands.Bot,
    ):

        self.bot = bot

    @app_commands.command(
        name="bag",
        description="View your duplicate card inventory.",
    )
    async def bag(
        self,
        interaction: discord.Interaction,
    ) -> None:

        await interaction.response.defer(
            thinking=True
        )

        try:

            user_id = interaction.user.id

            cards = await asyncio.to_thread(
                get_bag_cards,
                user_id,
            )

            view = BagView(
                user_id=user_id,
                cards=cards,
            )

            await interaction.followup.send(
                embeds=view.get_embeds(
                    interaction.user
                ),
                view=view,
            )

            view.message = (
                await interaction.original_response()
            )

        except Exception as error:

            print(f"[BAG] Error: {error}")

            await interaction.followup.send(
                "✦ The Cabinet could not load your Bag. "
                "Please try again.",
                ephemeral=True,
            )


# ============================================================
# STARBOX COMMAND
# ============================================================

class Starbox(
    commands.GroupCog,
    name="starbox",
):

    def __init__(
        self,
        bot: commands.Bot,
    ):

        self.bot = bot

    @app_commands.command(
        name="exchange",
        description=(
            "Exchange an active Starbox "
            "for four card copies."
        ),
    )
    async def exchange(
        self,
        interaction: discord.Interaction,
    ) -> None:

        await interaction.response.send_modal(
            StarboxExchangeModal(
                interaction.user.id
            )
        )


# ============================================================
# SETUP
# ============================================================

async def setup(
    bot: commands.Bot,
) -> None:

    await bot.add_cog(
        Bag(bot)
    )

    await bot.add_cog(
        Starbox(bot)
    )
