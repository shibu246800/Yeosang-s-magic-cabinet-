
"""Yeosang's Magic Cabinet help command."""

import discord
from discord.ext import commands


EMBED_COLOR = discord.Color.from_str("#4E0017")


class MagicCabinetHelp(commands.Cog):

    def __init__(self, bot):
        self.bot = bot

    @commands.command(name="yhelp")
    async def yhelp(self, ctx):
        """Display the Magic Cabinet command directory."""

        embed = discord.Embed(
            title="Yeosang's Magic Cabinet",
            description=(
                "*A little guide to the magic within the Cabinet.*\n\n"
                "Here are the commands available to players."
            ),
            color=EMBED_COLOR,
        )

        tree = self.bot.tree.get_commands()

        for root in tree:
            category = root.name.replace("_", " ").title()

            if isinstance(root, discord.app_commands.Group):
                entries = []

                def collect_commands(group):
                    for command in group.commands:
                        if isinstance(
                            command,
                            discord.app_commands.Group
                        ):
                            collect_commands(command)
                        else:
                            entries.append(
                                f"`/{command.qualified_name}` — "
                                f"{command.description}"
                            )

                collect_commands(root)

            else:
                category = "General"
                entries = [
                    f"`/{root.name}` — {root.description}"
                ]

            if not entries:
                continue

            # Keep each embed field within Discord's limits.
            chunks = []
            current_chunk = ""

            for entry in entries:
                addition = entry + "\n"

                if len(current_chunk) + len(addition) > 1000:
                    chunks.append(current_chunk)
                    current_chunk = ""

                current_chunk += addition

            if current_chunk:
                chunks.append(current_chunk)

            for index, chunk in enumerate(chunks):
                if len(embed.fields) >= 25:
                    break

                field_name = (
                    category if index == 0
                    else f"{category} (continued)"
                )

                embed.add_field(
                    name=field_name,
                    value=chunk,
                    inline=False,
                )

        embed.set_footer(
            text="Yeosang's Magic Cabinet • Command Guide"
        )

        await ctx.send(embed=embed)


async def setup(bot):
    await bot.add_cog(MagicCabinetHelp(bot))
