
"""Yeosang's Magic Cabinet help command."""

import discord
from discord.ext import commands


EMBED_COLOR = discord.Color.from_str("#4E0017")


class MagicCabinetHelp(commands.Cog):

    def __init__(self, bot):
        self.bot = bot

    @commands.command(name="yhelp")
    @commands.guild_only()
    async def yhelp(self, ctx):
        """Display the Magic Cabinet command directory."""

        embed = discord.Embed(
            title="Yeosang's Magic Cabinet",
            description=(
                "*A little guide to the magic within the Cabinet.*\n\n"
                "Explore the commands below to discover everything "
                "the Cabinet has to offer."
            ),
            color=EMBED_COLOR,
        )

        # -------------------------------------------------
        # GENERAL
        # -------------------------------------------------

        embed.add_field(
            name="✦ General",
            value=(
                "`!yhelp` — View the command directory.\n"
                "`/cabinet setup` — Configure the Cabinet."
            ),
            inline=False,
        )

        # -------------------------------------------------
        # PLAYER
        # -------------------------------------------------

        embed.add_field(
            name="✦ Player",
            value=(
                "`/magic awaken` — Awaken your Magic Cabinet.\n"
                "`/profile` — View your player profile.\n"
                "`/purse` — Check your Glimmer balance."
            ),
            inline=False,
        )

        # -------------------------------------------------
        # CARDS & COLLECTIONS
        # -------------------------------------------------

        embed.add_field(
            name="✦ Cards & Collections",
            value=(
                "`/drop` — Discover a random card.\n"
                "`/bag` — View your card inventory.\n"
                "`/album` — View your collected cards.\n"
                "`/collection` — Browse collections.\n"
                "`/merge` — Merge duplicate cards.\n"
                "`/wild` — Access Wild Card features."
            ),
            inline=False,
        )

        # -------------------------------------------------
        # ECONOMY
        # -------------------------------------------------

        embed.add_field(
            name="✦ Economy",
            value=(
                "`/daily` — Claim your daily rewards.\n"
                "`/weekly` — Claim your weekly rewards.\n"
                "`/earn` — Earn Glimmers.\n"
                "`/gamble` — Sell unwanted cards to the Gambler."
            ),
            inline=False,
        )

        # -------------------------------------------------
        # BOOSTERS & EVENTS
        # -------------------------------------------------

        embed.add_field(
            name="✦ Boosters & Events",
            value=(
                "`/booster` — Explore and activate boosters.\n"
                "`/event` — Explore available events.\n"
                "`/rewards` — View available rewards."
            ),
            inline=False,
        )

        # -------------------------------------------------
        # FOOTER
        # -------------------------------------------------

        embed.set_footer(
            text="Yeosang's Magic Cabinet • Command Guide"
        )

        await ctx.send(embed=embed)


async def setup(bot):
    await bot.add_cog(MagicCabinetHelp(bot))
