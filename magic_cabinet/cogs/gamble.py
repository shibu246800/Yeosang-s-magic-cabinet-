"""Gambler system for Yeosang's Magic Cabinet.

Includes multi-card sales, protected first copies, channel setup, offers and
confirmation, Sunflare, mood, timed specials, lucky counters, favourites,
trade milestones, jackpots, autonomous announcements, and Gambler stickers.

Install as magic_cabinet/cogs/gamble.py and load with the normal extension loader.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
from collections import Counter
from datetime import datetime, timezone
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from magic_cabinet.database import get_connection
from magic_cabinet.data.collections import COLLECTIONS
from magic_cabinet.data.normal import CARDS as NORMAL_CARDS
from magic_cabinet.data.rare import CARDS as RARE_CARDS
from magic_cabinet.data.epic import CARDS as EPIC_CARDS
from magic_cabinet.data.limited import CARDS as LIMITED_CARDS


log = logging.getLogger(__name__)
COLOR = discord.Color.from_str("#4E0017")
GLIMMER = "<:glimmer:1554842064464773172>"
RARITY_EMOTES = {
    "★": "<:silver_normal:1552761791606689933>",
    "★★": "<:sapphire_rare:1552761835587899513>",
    "★★★": "<:eclipse_epic:1552761873076850758>",
    "★★★★": "<:bloodrose_limited:1552761891472810144>",
    "★★★★★": "<:golden_legendary:1552761908652671056>",
}
RARITY_MINIMUMS = {"★": 150, "★★": 300, "★★★": 500, "★★★★": 800}
RARITY_NAMES = {
    "★": "Normal", "★★": "Rare", "★★★": "Epic",
    "★★★★": "Limited", "★★★★★": "Legendary",
}
LEGACY_CARDS = (NORMAL_CARDS, RARE_CARDS, EPIC_CARDS, LIMITED_CARDS)
MOOD_MIN = 0
MOOD_MAX = 100
MAX_CARD_IDS = 20

# The 12 official Gambler stickers. Keep these URLs in this file only.
GAMBLER_STICKERS = {
    "victory": "https://jrtbbpyrzzhuziklibkh.supabase.co/storage/v1/object/public/Gambler%20stickers/Untitled6_20261219203006.png",
    "crying": "https://jrtbbpyrzzhuziklibkh.supabase.co/storage/v1/object/public/Gambler%20stickers/Untitled6_20261219203003.png",
    "affectionate": "https://jrtbbpyrzzhuziklibkh.supabase.co/storage/v1/object/public/Gambler%20stickers/Untitled6_20261219202958.png",
    "sleeping": "https://jrtbbpyrzzhuziklibkh.supabase.co/storage/v1/object/public/Gambler%20stickers/Untitled6_20261219202955.png",
    "angry": "https://jrtbbpyrzzhuziklibkh.supabase.co/storage/v1/object/public/Gambler%20stickers/Untitled6_20261219202944.png",
    "jackpot": "https://jrtbbpyrzzhuziklibkh.supabase.co/storage/v1/object/public/Gambler%20stickers/Untitled6_20261219202942.png",
    "shocked": "https://jrtbbpyrzzhuziklibkh.supabase.co/storage/v1/object/public/Gambler%20stickers/Untitled6_20261219202939.png",
    "love": "https://jrtbbpyrzzhuziklibkh.supabase.co/storage/v1/object/public/Gambler%20stickers/Untitled6_20261219202936.png",
    "gloomy": "https://jrtbbpyrzzhuziklibkh.supabase.co/storage/v1/object/public/Gambler%20stickers/Untitled6_20261219202933.png",
    "smirk": "https://jrtbbpyrzzhuziklibkh.supabase.co/storage/v1/object/public/Gambler%20stickers/Untitled6_20261219202930.png",
    "bored": "https://jrtbbpyrzzhuziklibkh.supabase.co/storage/v1/object/public/Gambler%20stickers/Untitled6_20261219202927.png",
    "excited": "https://jrtbbpyrzzhuziklibkh.supabase.co/storage/v1/object/public/Gambler%20stickers/Untitled6_20261219202512.png",
}

STICKER_COOLDOWN_SECONDS = 12 * 60
OFFER_TIMEOUT_SECONDS = 5 * 60
DEMAND_REQUEST_CHANCE = 0.04  # Rarely, the Gambler asks the player to name a price.


def _now() -> int:
    return int(time.time())


def _sticker_for(context: str, mood: int = 50) -> str | None:
    """Choose a sticker that fits the event, with a little randomness."""
    choices = {
        "offer": ["smirk", "excited", "shocked", "bored"],
        "counteroffer": ["smirk", "angry", "shocked"],
        "accepted": ["victory", "excited", "jackpot"],
        "rejected": ["crying", "angry", "gloomy"],
        "jackpot": ["jackpot", "excited", "victory"],
        "special": ["excited", "smirk", "love"],
        "announcement": ["smirk", "bored", "sleeping", "excited"],
        "generous": ["love", "affectionate", "excited"],
        "low_mood": ["angry", "gloomy", "bored"],
        "playful": ["affectionate", "love", "smirk"],
    }
    if mood < 30 and context in ("announcement", "offer"):
        key = "low_mood"
    elif mood >= 90 and context in ("announcement", "offer"):
        key = "generous"
    else:
        key = context
    pool = choices.get(key, [])
    if not pool:
        return None
    return GAMBLER_STICKERS[random.choice(pool)]


def _apply_sticker(embed: discord.Embed, context: str, mood: int = 50) -> discord.Embed:
    """Attach one contextual sticker to an embed, without affecting its content."""
    url = _sticker_for(context, mood)
    if url:
        embed.set_image(url=url)
    return embed


def _ensure_schema() -> None:
    """Create Gambler-owned tables only; never alters Drop or existing tables."""
    with get_connection() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS gamble_channels (
            guild_id INTEGER PRIMARY KEY,
            channel1_id INTEGER NOT NULL,
            channel2_id INTEGER, channel3_id INTEGER, channel4_id INTEGER,
            channel5_id INTEGER,
            announcement_channel_id INTEGER NOT NULL
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS gambler_state (
            guild_id INTEGER PRIMARY KEY,
            mood INTEGER NOT NULL DEFAULT 50,
            last_mood_update INTEGER NOT NULL DEFAULT 0,
            favourite_collection_id TEXT,
            event_type TEXT,
            event_value TEXT,
            event_until INTEGER NOT NULL DEFAULT 0,
            lucky_card_ids TEXT,
            lucky_until INTEGER NOT NULL DEFAULT 0,
            last_announcement INTEGER NOT NULL DEFAULT 0
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS gambler_player_stats (
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            successful_sales INTEGER NOT NULL DEFAULT 0,
            last_sale_at INTEGER NOT NULL DEFAULT 0,
            streak INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (guild_id, user_id)
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS gambler_sale_log (
            sale_id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            card_ids TEXT NOT NULL,
            base_amount INTEGER NOT NULL,
            bonus_amount INTEGER NOT NULL,
            paid_amount INTEGER NOT NULL,
            special_name TEXT,
            created_at INTEGER NOT NULL
        )""")
        db.execute("""INSERT OR IGNORE INTO gambler_state
            (guild_id, mood, last_mood_update) VALUES (0, 50, 0)""")


def _legacy_card_map() -> dict[int, dict[str, Any]]:
    result: dict[int, dict[str, Any]] = {}
    for group in LEGACY_CARDS:
        for card in group:
            try:
                cid = int(card.get("id"))
                rarity = card.get("stars")
                collection_id = str(card.get("collection_id", ""))
                collection = COLLECTIONS.get(collection_id, {})
                if rarity not in RARITY_MINIMUMS:
                    continue
                result[cid] = {
                    "card_id": cid, "rarity": rarity,
                    "collection_id": collection_id,
                    "collection_name": collection.get("name", "Unknown Collection"),
                    "name": card.get("name", f"Card {cid}"),
                    "image_url": card.get("image", ""),
                    "vault": collection.get("vault", collection_id.split("_")[0]),
                }
            except (TypeError, ValueError):
                continue
    return result


LEGACY_CARD_MAP = _legacy_card_map()


def _get_cards(card_ids: list[int]) -> dict[int, dict[str, Any]]:
    if not card_ids:
        return {}
    placeholders = ",".join("?" for _ in card_ids)
    with get_connection() as db:
        rows = db.execute(f"""SELECT c.card_id, c.collection_id, c.rarity,
            c.vault, c.image_url, co.name AS collection_name
            FROM cards c LEFT JOIN collections co
            ON co.collection_id = c.collection_id
            WHERE c.card_id IN ({placeholders})""", tuple(card_ids)).fetchall()
    found: dict[int, dict[str, Any]] = {}
    for row in rows:
        cid = int(row["card_id"])
        found[cid] = {
            "card_id": cid, "rarity": row["rarity"],
            "collection_id": str(row["collection_id"]),
            "collection_name": row["collection_name"] or "Unknown Collection",
            "name": f"Card {cid}", "image_url": row["image_url"] or "",
            "vault": row["vault"] or "",
        }
    for cid in card_ids:
        if cid not in found and cid in LEGACY_CARD_MAP:
            found[cid] = LEGACY_CARD_MAP[cid]
    return found


def _get_saved_channels(guild_id: int) -> tuple[list[int], int | None]:
    with get_connection() as db:
        row = db.execute(
            "SELECT * FROM gamble_channels WHERE guild_id = ?", (guild_id,)
        ).fetchone()
    if not row:
        return [], None
    channels = [
        int(row[f"channel{i}_id"])
        for i in range(1, 6) if row[f"channel{i}_id"]
    ]
    announcement = row["announcement_channel_id"]
    return channels, int(announcement) if announcement else None


def _parse_ids(raw: str) -> Counter[int]:
    pieces = [p.strip() for p in raw.split(",") if p.strip()]
    if not pieces:
        raise ValueError("Enter at least one Card ID, separated by commas.")
    if len(pieces) > MAX_CARD_IDS:
        raise ValueError(f"You can submit up to {MAX_CARD_IDS} Card IDs at once.")
    if any(not re.fullmatch(r"\d+", p) for p in pieces):
        raise ValueError("Card IDs must be numbers separated by commas. Example: `101, 102, 103`.")
    return Counter(int(p) for p in pieces)


def _get_mood(guild_id: int) -> int:
    with get_connection() as db:
        db.execute(
            "INSERT OR IGNORE INTO gambler_state (guild_id, mood, last_mood_update) VALUES (?, 50, ?)",
            (guild_id, _now()),
        )
        row = db.execute(
            "SELECT mood, last_mood_update FROM gambler_state WHERE guild_id = ?",
            (guild_id,),
        ).fetchone()
        mood = int(row["mood"])
        last = int(row["last_mood_update"] or _now())
        hours = max(0, min(24, (_now() - last) // 3600))
        if hours:
            mood = max(15, min(95, mood + random.randint(-2, 1) * hours))
            db.execute(
                "UPDATE gambler_state SET mood = ?, last_mood_update = ? WHERE guild_id = ?",
                (mood, _now(), guild_id),
            )
        return mood


def _change_mood(guild_id: int, amount: int) -> int:
    mood = max(MOOD_MIN, min(MOOD_MAX, _get_mood(guild_id) + amount))
    with get_connection() as db:
        db.execute(
            "UPDATE gambler_state SET mood = ?, last_mood_update = ? WHERE guild_id = ?",
            (mood, _now(), guild_id),
        )
    return mood


def _get_state(guild_id: int) -> dict[str, Any]:
    with get_connection() as db:
        db.execute(
            "INSERT OR IGNORE INTO gambler_state (guild_id, mood, last_mood_update) VALUES (?, 50, ?)",
            (guild_id, _now()),
        )
        row = db.execute(
            "SELECT * FROM gambler_state WHERE guild_id = ?", (guild_id,)
        ).fetchone()
    return dict(row) if row else {"mood": 50}


def _set_event(guild_id: int, event_type: str, value: str = "", duration: int = 3600) -> None:
    with get_connection() as db:
        db.execute(
            "UPDATE gambler_state SET event_type = ?, event_value = ?, event_until = ? WHERE guild_id = ?",
            (event_type, value, _now() + duration, guild_id),
        )


def _active_sunflare(user_id: int) -> bool:
    """Return whether the player has an activated, unexpired Sunflare.

    NULL uses_remaining represents an unlimited-use ticket for its active
    24-hour window. Finite tickets are also supported defensively.
    """
    try:
        with get_connection() as db:
            cols = {r["name"] for r in db.execute("PRAGMA table_info(booster_tickets)").fetchall()}
            required = {"user_id", "booster_id", "expires_at", "activated_at", "uses_remaining"}
            if not required.issubset(cols):
                return False
            row = db.execute("""SELECT ticket_id FROM booster_tickets
                WHERE user_id = ? AND LOWER(booster_id) = 'sunflare'
                AND activated_at IS NOT NULL AND expires_at > ?
                AND (uses_remaining IS NULL OR uses_remaining > 0)
                ORDER BY activated_at ASC LIMIT 1""",
                (user_id, datetime.now(timezone.utc).isoformat())).fetchone()
            return row is not None
    except Exception:
        log.debug("Sunflare lookup unavailable; normal payout used.", exc_info=True)
        return False


def _validate_sale(user_id: int, requested: Counter[int]) -> tuple[list[dict[str, Any]], int]:
    ids = list(requested)
    cards = _get_cards(ids)
    missing = [cid for cid in ids if cid not in cards]
    if missing:
        raise ValueError("I cannot find these Card IDs: " + ", ".join(map(str, missing)))
    with get_connection() as db:
        rows = db.execute(
            "SELECT card_id, quantity FROM bag WHERE user_id = ? AND card_id IN (" +
            ",".join("?" for _ in ids) + ")",
            (user_id, *ids),
        ).fetchall()
    quantities = {int(r["card_id"]): int(r["quantity"]) for r in rows}
    sale_lines = []
    base_total = 0
    for cid, count in requested.items():
        card = cards[cid]
        rarity = card["rarity"]
        if rarity == "★★★★★":
            raise ValueError(f"Card `{cid}` is Legendary. The Gambler never buys Legendary cards.")
        if rarity not in RARITY_MINIMUMS:
            raise ValueError(f"Card `{cid}` has an unsupported rarity and cannot be sold.")
        sellable = max(0, quantities.get(cid, 0) - 1)
        if count > sellable:
            raise ValueError(
                f"Card `{cid}`: you requested {count}, but only {sellable} duplicate(s) are available in your Bag."
            )
        unit = RARITY_MINIMUMS[rarity]
        line = dict(card)
        line.update(count=count, unit_price=unit, line_total=unit * count)
        sale_lines.append(line)
        base_total += unit * count
    return sale_lines, base_total


def _choose_special(guild_id: int, lines: list[dict[str, Any]], base: int) -> dict[str, Any]:
    mood = _get_mood(guild_id)
    state = _get_state(guild_id)
    now = _now()
    active = state.get("event_type") if int(state.get("event_until") or 0) > now else None
    rarity_counts = Counter(line["rarity"] for line in lines)
    selected: dict[str, Any] = {"name": "Standard offer", "bonus": 0, "kind": "none"}

    if active == "collector_obsession":
        target = state.get("event_value")
        bonus = sum(line["unit_price"] * line["count"] for line in lines if line["rarity"] == target)
        if bonus:
            selected = {
                "name": "Collector's Obsession", "bonus": bonus,
                "kind": "collector", "detail": f"{target} cards pay double",
            }
    elif active == "golden_hour":
        selected = {"name": "Golden Hour", "bonus": max(50, int(base * 0.25)), "kind": "golden"}
    elif active == "lucky_counters":
        lucky = set(json.loads(state.get("lucky_card_ids") or "[]"))
        lucky_bonus = sum(
            line["unit_price"] * line["count"] * 4
            for line in lines if line["card_id"] in lucky
        )
        if lucky_bonus:
            selected = {
                "name": "Lucky Number",
                "bonus": lucky_bonus,
                "kind": "lucky",
                "detail": "Selected cards pay 5x their guaranteed minimum",
            }

    if selected["kind"] == "none" and len(rarity_counts) >= 2 and random.random() < 0.04:
        selected = {"name": "Full House Bonus", "bonus": max(75, int(base * 0.15)), "kind": "full_house"}
    if selected["kind"] == "none" and mood >= 60 and random.random() < 0.05:
        selected = {"name": "Generous Gambler", "bonus": max(50, int(base * 0.20)), "kind": "generous"}
    if selected["kind"] == "none" and mood > 90 and random.random() < 0.01:
        selected = {"name": "Mystery Envelope", "bonus": random.choice([500, 750, 1000]), "kind": "mystery"}
    if selected["kind"] == "none":
        favourite = state.get("favourite_collection_id")
        favourite_count = sum(line["count"] for line in lines if line["collection_id"] == favourite)
        if favourite and favourite_count and random.random() < 0.08:
            selected = {"name": "Gambler's Favourite", "bonus": 100 * favourite_count, "kind": "favourite"}
    if selected["kind"] == "none" and random.random() < 0.008:
        selected = {"name": "Jackpot!", "bonus": random.choice([300, 500, 750]), "kind": "jackpot"}
    return selected


def _get_player_stats(guild_id: int, user_id: int) -> dict[str, int]:
    with get_connection() as db:
        db.execute(
            "INSERT OR IGNORE INTO gambler_player_stats (guild_id, user_id) VALUES (?, ?)",
            (guild_id, user_id),
        )
        row = db.execute(
            "SELECT * FROM gambler_player_stats WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ).fetchone()
    return {k: int(row[k] or 0) for k in ("successful_sales", "last_sale_at", "streak")}


def _credit_glimmers(user_id: int, amount: int) -> None:
    with get_connection() as db:
        db.execute("""INSERT INTO balances (user_id, glimmers) VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET glimmers = balances.glimmers + excluded.glimmers""",
            (user_id, amount))


def _apply_sale(
    guild_id: int, user_id: int, lines: list[dict[str, Any]], base: int,
    bonus: int, special_name: str, use_sunflare: bool,
) -> tuple[int, bool, int]:
    requested = {line["card_id"]: line["count"] for line in lines}
    with get_connection() as db:
        # Revalidate all quantities immediately before modifying the Bag.
        for cid, count in requested.items():
            row = db.execute(
                "SELECT quantity FROM bag WHERE user_id = ? AND card_id = ?",
                (user_id, cid),
            ).fetchone()
            quantity = int(row["quantity"]) if row else 0
            if quantity - 1 < count:
                raise ValueError(
                    f"Your Bag changed before confirmation. Card `{cid}` no longer has enough duplicates."
                )
        for line in lines:
            row = db.execute("SELECT rarity FROM cards WHERE card_id = ?", (line["card_id"],)).fetchone()
            if row and row["rarity"] == "★★★★★":
                raise ValueError("A Legendary card cannot be sold.")

        for cid, count in requested.items():
            db.execute(
                "UPDATE bag SET quantity = quantity - ? WHERE user_id = ? AND card_id = ?",
                (count, user_id, cid),
            )

        raw_total = base + bonus
        sunflare_used = False
        if use_sunflare:
            try:
                cols = {r["name"] for r in db.execute("PRAGMA table_info(booster_tickets)").fetchall()}
                required = {"ticket_id", "user_id", "booster_id", "expires_at", "activated_at", "uses_remaining"}
                if required.issubset(cols):
                    ticket = db.execute("""SELECT ticket_id, uses_remaining FROM booster_tickets
                        WHERE user_id = ? AND LOWER(booster_id) = 'sunflare'
                        AND activated_at IS NOT NULL AND expires_at > ?
                        AND (uses_remaining IS NULL OR uses_remaining > 0)
                        ORDER BY activated_at ASC LIMIT 1""", (user_id, datetime.now(timezone.utc).isoformat())).fetchone()
                    if ticket:
                        # Unlimited Sunflare (NULL uses_remaining) lasts for its
                        # activated 24-hour window and is not consumed per sale.
                        if ticket["uses_remaining"] is not None:
                            db.execute(
                                "UPDATE booster_tickets SET uses_remaining = CASE "
                                "WHEN uses_remaining > 0 THEN uses_remaining - 1 "
                                "ELSE uses_remaining END WHERE ticket_id = ?",
                                (ticket["ticket_id"],),
                            )
                        raw_total *= 2
                        sunflare_used = True
            except Exception:
                log.exception("Sunflare lookup failed; paying the normal offer.")

        db.execute("""INSERT INTO balances (user_id, glimmers) VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET glimmers = balances.glimmers + excluded.glimmers""",
            (user_id, raw_total))
        db.execute("""INSERT INTO gambler_sale_log
            (guild_id, user_id, card_ids, base_amount, bonus_amount, paid_amount, special_name, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (guild_id, user_id, json.dumps(requested), base, bonus, raw_total, special_name, _now()))
        db.execute("""INSERT INTO gambler_player_stats
            (guild_id, user_id, successful_sales, last_sale_at, streak)
            VALUES (?, ?, 1, ?, 1)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET
              successful_sales = gambler_player_stats.successful_sales + 1,
              streak = gambler_player_stats.streak + 1,
              last_sale_at = excluded.last_sale_at""",
            (guild_id, user_id, _now()))
    return raw_total, sunflare_used, raw_total - base


class SaleView(discord.ui.View):
    def __init__(
        self, cog: "Gambler", guild_id: int, user_id: int,
        lines: list[dict[str, Any]], base: int, special: dict[str, Any],
        sunflare_available: bool,
    ):
        # Longer confirmation window prevents a player losing the buttons too quickly.
        super().__init__(timeout=OFFER_TIMEOUT_SECONDS)
        self.cog = cog
        self.guild_id = guild_id
        self.user_id = user_id
        self.lines = lines
        self.base = base
        self.special = special
        self.sunflare_available = sunflare_available
        self.finished = False
        self.message: discord.WebhookMessage | None = None
        self.bonus = int(special.get("bonus", 0))
        self.special_name = str(special.get("name", "Standard offer"))
        self.offer_embed = self._make_embed()

    def _make_embed(self) -> discord.Embed:
        lines_text = []
        for line in self.lines:
            emote = RARITY_EMOTES[line["rarity"]]
            lines_text.append(
                f"{emote} **{line['name']}** · `#{line['card_id']}` ×{line['count']}\n"
                f"-# {line['unit_price']} {GLIMMER} each · **{line['line_total']} {GLIMMER}**"
            )
        bonus_text = f"\n\n🎁 **{self.special_name}:** +{self.bonus:,} {GLIMMER}" if self.bonus else ""
        sunflare_text = (
            "\n\n🔥 **SUNFLARE DETECTED!** The Gambler notices your active booster. "
            "“Well, well… you've come prepared. Your accepted payout will be doubled!”"
            if self.sunflare_available else ""
        )
        mood = _get_mood(self.guild_id)
        embed = discord.Embed(
            title="🎩 The Gambler's Offer",
            description=(
                "*The Gambler adjusts his gloves and examines your cards.*\n\n"
                + "\n\n".join(lines_text)
                + f"{bonus_text}{sunflare_text}\n\n"
                f"**Guaranteed card value:** {self.base:,} {GLIMMER}\n"
                f"**Offer total:** {self.base + self.bonus:,} {GLIMMER}"
                + (f"\n**Sunflare payout (2×):** {(self.base + self.bonus) * 2:,} {GLIMMER}" if self.sunflare_available else "")
                + f"\n\n-# Gambler's mood: **{mood}%**"
                + "\n-# Legendary cards are never accepted. Your Album copy is protected."
            ),
            color=COLOR,
        )
        embed.set_footer(text=f"This offer expires in {OFFER_TIMEOUT_SECONDS // 60} minutes.")
        _apply_sticker(embed, "counteroffer" if self.special.get("kind") == "counter" else "offer", mood)
        return embed

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "This offer belongs to another player.", ephemeral=True
            )
            return False
        if self.finished:
            await interaction.response.send_message(
                "This offer has already been settled.", ephemeral=True
            )
            return False
        return True

    @discord.ui.button(label="Accept offer", style=discord.ButtonStyle.success, emoji="🤝")
    async def accept(self, interaction: discord.Interaction, button: discord.ui.Button):
        # Acknowledge the component interaction immediately; DB work follows.
        await interaction.response.defer()
        self.finished = True
        for child in self.children:
            child.disabled = True
        try:
            total, sunflare, _ = await asyncio.to_thread(
                _apply_sale, self.guild_id, self.user_id, self.lines, self.base,
                self.bonus, self.special_name, self.sunflare_available,
            )
            mood = await asyncio.to_thread(_change_mood, self.guild_id, random.randint(1, 4))
            stats = await asyncio.to_thread(_get_player_stats, self.guild_id, self.user_id)
            milestone = stats["successful_sales"] in (10, 20, 50, 100, 200)
            description = (
                "*The Gambler sweeps the cards into his coat.*\n\n"
                f"**Deal completed!** You received **{total:,} {GLIMMER}**.\n"
                f"Cards sold: **{sum(x['count'] for x in self.lines)}**\n"
                f"Your successful trades: **{stats['successful_sales']}**"
            )
            if sunflare:
                description += "\n🔥 **Sunflare activated for this deal:** your accepted payout was doubled!"
            if milestone:
                milestone_bonus = {10: 250, 20: 500, 50: 1500, 100: 4000, 200: 10000}[stats["successful_sales"]]
                await asyncio.to_thread(_credit_glimmers, self.user_id, milestone_bonus)
                total += milestone_bonus
                description += f"\n🏆 **Trade milestone!** The Gambler tosses you another **{milestone_bonus:,} {GLIMMER}**."
            context = "jackpot" if self.special_name == "Jackpot!" else (
                "special" if self.special_name != "Standard offer" else "accepted"
            )
            embed = discord.Embed(title="🎩 A Deal Is a Deal", description=description, color=COLOR)
            _apply_sticker(embed, context, mood)
            await interaction.edit_original_response(embed=embed, view=None)
            await self.cog.announce_if_special(self.guild_id, self.special_name, interaction.user, total)
        except Exception as exc:
            log.exception("Gamble confirmation failed")
            error_embed = discord.Embed(
                description=f"The deal could not be completed: {exc}", color=COLOR
            )
            _apply_sticker(error_embed, "rejected", _get_mood(self.guild_id))
            await interaction.edit_original_response(embed=error_embed, view=None)

    @discord.ui.button(label="Reject", style=discord.ButtonStyle.danger, emoji="✖️")
    async def reject(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.finished = True
        for child in self.children:
            child.disabled = True
        mood = await asyncio.to_thread(_get_mood, self.guild_id)
        embed = discord.Embed(
            description="*The Gambler snatches his offer back.*\n\n"
                        "**Deal cancelled.** Your cards and Glimmers remain untouched.",
            color=COLOR,
        )
        _apply_sticker(embed, "rejected", mood)
        await interaction.response.edit_message(embed=embed, view=None)

    async def on_timeout(self):
        if self.finished:
            return
        self.finished = True
        for child in self.children:
            child.disabled = True
        if self.message:
            try:
                embed = discord.Embed(
                    description="*The Gambler folds his arms and walks away.*\n\n"
                                "This offer expired. Your cards and Glimmers were not changed.",
                    color=COLOR,
                )
                _apply_sticker(embed, "bored", _get_mood(self.guild_id))
                await self.message.edit(embed=embed, view=None)
            except (discord.NotFound, discord.HTTPException):
                pass


class DemandPromptView(discord.ui.View):
    """Public prompt that lets the player submit their demanded total price."""

    def __init__(
        self, cog: "Gambler", guild_id: int, user_id: int,
        lines: list[dict[str, Any]], base: int, sunflare_available: bool,
    ):
        super().__init__(timeout=OFFER_TIMEOUT_SECONDS)
        self.cog = cog
        self.guild_id = guild_id
        self.user_id = user_id
        self.lines = lines
        self.base = base
        self.sunflare_available = sunflare_available
        self.message: discord.WebhookMessage | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "The Gambler is listening to the player who brought these cards.",
                ephemeral=True,
            )
            return False
        return True

    @discord.ui.button(
        label="Name your price", style=discord.ButtonStyle.primary, emoji="💰"
    )
    async def name_price(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        await interaction.response.send_modal(
            DemandModal(
                self.cog, self.guild_id, self.user_id,
                self.lines, self.base, self.sunflare_available,
            )
        )

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True
        if self.message:
            try:
                await self.message.edit(
                    content="*The Gambler loses interest and returns to polishing his glasses.*",
                    view=None,
                )
            except (discord.NotFound, discord.HTTPException):
                pass


class DemandModal(discord.ui.Modal, title="The Gambler — Your Demands"):
    demanded_glimmers = discord.ui.TextInput(
        label="How many Glimmers do you want?",
        placeholder="Enter your total demand, e.g. 1500",
        min_length=1,
        max_length=10,
        required=True,
    )

    def __init__(
        self, cog: "Gambler", guild_id: int, user_id: int,
        lines: list[dict[str, Any]], base: int, sunflare_available: bool,
    ):
        super().__init__(timeout=OFFER_TIMEOUT_SECONDS)
        self.cog = cog
        self.guild_id = guild_id
        self.user_id = user_id
        self.lines = lines
        self.base = base
        self.sunflare_available = sunflare_available

    async def on_submit(self, interaction: discord.Interaction):
        # Acknowledge the modal immediately. Database work and inventory
        # revalidation happen after the interaction has been deferred.
        await interaction.response.defer(ephemeral=False, thinking=True)

        if interaction.user.id != self.user_id:
            await interaction.followup.send(
                "These negotiations belong to another player.", ephemeral=True
            )
            return

        raw = str(self.demanded_glimmers.value).strip().replace(",", "").replace(" ", "")
        if not raw.isdigit():
            await interaction.followup.send(
                "Please enter a whole number of Glimmers.", ephemeral=True
            )
            return

        demand = int(raw)
        if demand <= 0 or demand > 2_000_000_000:
            await interaction.followup.send(
                "Enter an amount between 1 and 2,000,000,000 Glimmers.",
                ephemeral=True,
            )
            return

        if demand < self.base:
            await interaction.followup.send(
                f"Your demand must be at least the guaranteed card value of "
                f"**{self.base:,} {GLIMMER}**.",
                ephemeral=True,
            )
            return

        try:
            mood = await asyncio.to_thread(_get_mood, self.guild_id)
            maximum_acceptable = int(self.base * 1.25)

            if demand > maximum_acceptable:
                embed = discord.Embed(
                    title="🎩 The Gambler Refuses",
                    description=(
                        "*The Gambler studies your demand, then slowly shakes his head.*\\n\\n"
                        f"**Your demand:** {demand:,} {GLIMMER}\\n"
                        f"**His limit:** {maximum_acceptable:,} {GLIMMER}\\n\\n"
                        "“Goodness. I admire your confidence, but I am not made of money. "
                        "No deal.”\\n\\n"
                        "Your cards and Glimmers remain untouched."
                    ),
                    color=COLOR,
                )
                _apply_sticker(embed, "rejected", mood)
                await interaction.followup.send(embed=embed, ephemeral=False)
                return

            # Revalidate inventory before presenting the agreement. The sale
            # is checked once more inside the final transaction on acceptance.
            await asyncio.to_thread(
                _validate_sale, self.user_id,
                Counter({line["card_id"]: line["count"] for line in self.lines}),
            )

            embed = discord.Embed(
                title="🎩 The Gambler Accepts Your Demand",
                description=(
                    "*The Gambler taps his fingers against the table, then gives a small nod.*\\n\\n"
                    f"**Your demand:** {demand:,} {GLIMMER}\\n"
                    f"**Cards offered:** {sum(line['count'] for line in self.lines)}\\n\\n"
                    "“Hmph. I suppose I can live with that. We have a deal.”"
                    "\\n\\nPress **Accept deal** to complete the sale. Your cards will only "
                    "be removed after you accept."
                ),
                color=COLOR,
            )
            _apply_sticker(embed, "special", mood)
            view = DemandDecisionView(
                self.cog, self.guild_id, self.user_id, self.lines,
                demand, self.sunflare_available,
            )
            message = await interaction.followup.send(
                embed=embed, view=view, ephemeral=False, wait=True
            )
            view.message = message

        except ValueError as exc:
            # Inventory/ownership problems are Gambler-facing responses,
            # therefore public, not private command errors.
            embed = discord.Embed(
                title="🎩 The Gambler Withdraws",
                description=f"*The Gambler checks your Bag again.*\\n\\n{exc}",
                color=COLOR,
            )
            _apply_sticker(embed, "rejected", 50)
            await interaction.followup.send(embed=embed, ephemeral=False)
        except Exception:
            log.exception("Player-demand modal submission failed")
            await interaction.followup.send(
                "The Gambler couldn't finish checking your demand. Please try again.",
                ephemeral=True,
            )



class DemandDecisionView(SaleView):
    """Uses the normal safe sale transaction, but pays the player's demanded total."""

    def __init__(
        self, cog: "Gambler", guild_id: int, user_id: int,
        lines: list[dict[str, Any]], demand: int, sunflare_available: bool,
    ):
        super().__init__(
            cog, guild_id, user_id, lines, demand,
            {"name": "Player's Demand", "bonus": 0, "kind": "demand"},
            sunflare_available,
        )
        self.children[0].label = "Accept deal"

    def _make_embed(self) -> discord.Embed:
        cards_text = "\n".join(
            f"{RARITY_EMOTES[line['rarity']]} **{line['name']}** · "
            f"`#{line['card_id']}` ×{line['count']}"
            for line in self.lines
        )
        mood = _get_mood(self.guild_id)
        embed = discord.Embed(
            title="🎩 The Gambler Accepts Your Demand",
            description=(
                "*The Gambler slides the proposed amount across the table.*\n\n"
                f"{cards_text}\n\n"
                f"**Agreed payment:** {self.base:,} {GLIMMER}"
                + (
                    f"\n**Sunflare payout (2×):** {self.base * 2:,} {GLIMMER}"
                    if self.sunflare_available else ""
                )
                + "\n\nPress **Accept deal** to sell these duplicates, or **Reject** "
                  "to walk away. Your Album copies remain protected."
            ),
            color=COLOR,
        )
        embed.set_footer(text=f"This agreement expires in {OFFER_TIMEOUT_SECONDS // 60} minutes.")
        _apply_sticker(embed, "special", mood)
        return embed


class Gambler(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self):
        await asyncio.to_thread(_ensure_schema)
        if not self.gambler_voice.is_running():
            self.gambler_voice.start()

    def cog_unload(self):
        self.gambler_voice.cancel()

    @app_commands.command(name="gamble_setup", description="Configure Gambler channels (admin only).")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(
        channel1="Required: first channel where /gamble is allowed",
        announcement_channel="Required: Gambler's separate announcement channel",
        channel2="Optional second gambling channel", channel3="Optional third gambling channel",
        channel4="Optional fourth gambling channel", channel5="Optional fifth gambling channel",
    )
    async def gamble_setup(
        self, interaction: discord.Interaction,
        channel1: discord.TextChannel,
        announcement_channel: discord.TextChannel,
        channel2: discord.TextChannel | None = None,
        channel3: discord.TextChannel | None = None,
        channel4: discord.TextChannel | None = None,
        channel5: discord.TextChannel | None = None,
    ):
        # Acknowledge immediately: channel setup includes a database write.
        await interaction.response.defer(ephemeral=True, thinking=True)

        if not interaction.user.guild_permissions.administrator:
            await interaction.followup.send(
                "Administrator permission is required.", ephemeral=True
            )
            return

        selected = [
            c for c in (channel1, channel2, channel3, channel4, channel5)
            if c is not None
        ]

        if len({c.id for c in selected}) != len(selected):
            await interaction.followup.send(
                "Please choose each gambling channel only once.", ephemeral=True
            )
            return

        if announcement_channel.id in {c.id for c in selected}:
            await interaction.followup.send(
                "Keep the announcement channel separate from the gambling channels.",
                ephemeral=True,
            )
            return

        try:
            await asyncio.to_thread(
                _save_gamble_channels,
                interaction.guild_id,
                selected,
                announcement_channel,
            )
        except Exception:
            log.exception("Gambler channel setup failed")
            await interaction.followup.send(
                "The Gambler couldn't save his channel settings. Please try again.",
                ephemeral=True,
            )
            return

        await interaction.followup.send(
            embed=discord.Embed(
                title="🎩 Gambler's Den Configured",
                description=(
                    "**Allowed /gamble channels:**\\n"
                    + "\\n".join(c.mention for c in selected)
                    + f"\\n\\n**Announcement channel:** {announcement_channel.mention}\\n\\n"
                      "He may speak here whenever he pleases."
                ),
                color=COLOR,
            ),
            ephemeral=True,
        )

    @app_commands.command(name="gamble", description="Sell duplicate cards to the Gambler.")
    @app_commands.guild_only()
    @app_commands.describe(card_id="One or more Card IDs, separated by commas. Example: 101, 102, 103")
    async def gamble(self, interaction: discord.Interaction, card_id: str):
        # Defer immediately so Discord does not expire the slash-command interaction
        # while database lookups and offer construction are running.
        await interaction.response.defer(ephemeral=False, thinking=True)
        if interaction.guild_id is None:
            await interaction.followup.send("Use this command inside a server.", ephemeral=True)
            return
        try:
            allowed, _ = await asyncio.to_thread(_get_saved_channels, interaction.guild_id)
            if not allowed:
                await interaction.followup.send(
                    "The Gambler's Den has not been configured. Ask an administrator to use `/gamble_setup`.",
                    ephemeral=True,
                )
                return
            if interaction.channel_id not in allowed:
                mentions = " • ".join(f"<#{cid}>" for cid in allowed)
                await interaction.followup.send(
                    f"The Gambler only deals in his selected rooms.\n\n{mentions}",
                    ephemeral=True,
                )
                return

            requested = _parse_ids(card_id)
            lines, base = await asyncio.to_thread(_validate_sale, interaction.user.id, requested)
            special = await asyncio.to_thread(_choose_special, interaction.guild_id, lines, base)
            # Greedy counteroffers are rare. They never lower the guaranteed card value.
            if random.random() < 0.01:
                special = {
                    "name": "Greedy Negotiator's Counteroffer",
                    "bonus": max(0, int(base * 0.05)),
                    "kind": "counter",
                }
            sunflare = await asyncio.to_thread(_active_sunflare, interaction.user.id)

            # Rare alternative negotiation: the Gambler publicly invites the
            # player to name their total price instead of making the usual offer.
            if random.random() < DEMAND_REQUEST_CHANCE:
                mood = await asyncio.to_thread(_get_mood, interaction.guild_id)
                prompt = discord.Embed(
                    title="🎩 The Gambler Wants to Hear Your Demands",
                    description=(
                        "*The Gambler leans back, studying the cards in your hands.*\n\n"
                        "“Hmm… I would like to hear your demands. How much do you want?”"
                    ),
                    color=COLOR,
                )
                _apply_sticker(prompt, "offer", mood)
                view = DemandPromptView(
                    self, interaction.guild_id, interaction.user.id,
                    lines, base, sunflare,
                )
                message = await interaction.followup.send(
                    embed=prompt, view=view, ephemeral=False, wait=True
                )
                view.message = message
                return

            view = SaleView(
                self, interaction.guild_id, interaction.user.id,
                lines, base, special, sunflare,
            )
            message = await interaction.followup.send(
                embed=view.offer_embed, view=view, ephemeral=False, wait=True
            )
            view.message = message
        except ValueError as exc:
            error_embed = discord.Embed(description=f"🎩 {exc}", color=COLOR)
            _apply_sticker(error_embed, "rejected", 50)
            await interaction.followup.send(embed=error_embed, ephemeral=False)
        except Exception:
            log.exception("/gamble failed")
            await interaction.followup.send(
                "The Gambler is having trouble checking his ledger. Please try again later.",
                ephemeral=True,
            )

    async def announce_if_special(
        self, guild_id: int, special_name: str, user: discord.abc.User, amount: int
    ):
        if special_name == "Standard offer":
            return
        try:
            _, channel_id = await asyncio.to_thread(_get_saved_channels, guild_id)
            channel = self.bot.get_channel(channel_id) if channel_id else None
            if channel:
                embed = discord.Embed(
                    description=(
                        f"🎩 **The Gambler:** {user.mention} and I have concluded a rather "
                        f"interesting deal. **{special_name}!** {amount:,} {GLIMMER} changed hands. "
                        "Don't look so jealous."
                    ),
                    color=COLOR,
                )
                mood = await asyncio.to_thread(_get_mood, guild_id)
                _apply_sticker(embed, "jackpot" if "Jackpot" in special_name else "special", mood)
                await channel.send(embed=embed)
        except Exception:
            log.exception("Gambler special announcement failed")

    async def _start_random_event(self, guild: discord.Guild, channel: discord.abc.Messageable):
        state = await asyncio.to_thread(_get_state, guild.id)
        if int(state.get("event_until") or 0) > _now():
            return
        # Roll every minute so opportunities are spread throughout the day.
        # 0.0005 per minute keeps roughly the same overall rate as
        # 0.005 every 10 minutes, without favouring any timezone.
        if random.random() > 0.0005:
            return
        kind = random.choice([
            "collector_obsession", "golden_hour", "lucky_counters", "favourite_collection"
        ])
        if kind == "collector_obsession":
            rarity = random.choice(list(RARITY_MINIMUMS))
            await asyncio.to_thread(_set_event, guild.id, kind, rarity, 2 * 3600)
            text = (
                f"**COLLECTOR'S OBSESSION — 2 HOURS!**\n\n"
                f"The Gambler has developed an unhealthy interest in {RARITY_NAMES[rarity]} cards. "
                "Bring them to him. Their offers are doubled for a limited time."
            )
        elif kind == "golden_hour":
            await asyncio.to_thread(_set_event, guild.id, kind, "", 3600)
            text = (
                "**GOLDEN HOUR — 1 HOUR!**\n\nThe Gambler is feeling unusually extravagant. "
                "Every accepted deal receives a limited-time bonus."
            )
        elif kind == "lucky_counters":
            cards = await asyncio.to_thread(_random_lucky_cards)
            if not cards:
                return
            await asyncio.to_thread(_set_event, guild.id, "lucky_counters", "", 2 * 3600)
            with get_connection() as db:
                db.execute(
                    "UPDATE gambler_state SET lucky_card_ids = ?, lucky_until = ? WHERE guild_id = ?",
                    (json.dumps(cards), _now() + 2 * 3600, guild.id),
                )
            text = (
                "**LUCKY COUNTERS — 2 HOURS!**\n\nFive Card IDs have caught my eye. "
                "Bring them to me before I change my mind:\n**"
                + " • ".join(f"`{c}`" for c in cards)
                + "**\n\n*Bring your sacks over here.*"
            )
        else:
            favourite = await asyncio.to_thread(_random_favourite_collection)
            if not favourite:
                return
            with get_connection() as db:
                db.execute(
                    "UPDATE gambler_state SET favourite_collection_id = ? WHERE guild_id = ?",
                    (favourite["collection_id"], guild.id),
                )
            text = (
                f"**THE GAMBLER'S FAVOURITE — 6 HOURS!**\n\n"
                f"I have taken a liking to **{favourite['name']}**. "
                "Cards from this collection may earn an extra offer."
            )
        embed = discord.Embed(description=f"🎩 **The Gambler:** {text}", color=COLOR)
        mood = await asyncio.to_thread(_get_mood, guild.id)
        _apply_sticker(embed, "special", mood)
        await channel.send(embed=embed)

    @tasks.loop(seconds=60)
    async def gambler_voice(self):
        """Rarely announce a business event; never send routine idle chatter."""
        await self.bot.wait_until_ready()
        for guild in list(self.bot.guilds):
            try:
                _, announcement_id = await asyncio.to_thread(_get_saved_channels, guild.id)
                if not announcement_id:
                    continue
                channel = self.bot.get_channel(announcement_id)
                if channel is None:
                    continue
                # This method has its own very low random trigger chance.
                await self._start_random_event(guild, channel)
            except Exception:
                log.exception("Gambler event check failed for guild %s", guild.id)

    @gambler_voice.before_loop
    async def before_gambler_voice(self):
        await self.bot.wait_until_ready()


def _save_gamble_channels(
    guild_id: int, selected: list[discord.TextChannel],
    announcement_channel: discord.TextChannel,
) -> None:
    ids = [channel.id for channel in selected] + [None] * (5 - len(selected))
    with get_connection() as db:
        db.execute("""INSERT INTO gamble_channels
            (guild_id, channel1_id, channel2_id, channel3_id, channel4_id, channel5_id, announcement_channel_id)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
            channel1_id=excluded.channel1_id, channel2_id=excluded.channel2_id,
            channel3_id=excluded.channel3_id, channel4_id=excluded.channel4_id,
            channel5_id=excluded.channel5_id, announcement_channel_id=excluded.announcement_channel_id""",
            (guild_id, *ids, announcement_channel.id))


def _random_favourite_collection() -> dict[str, str] | None:
    with get_connection() as db:
        row = db.execute(
            "SELECT collection_id, name FROM collections ORDER BY RANDOM() LIMIT 1"
        ).fetchone()
    if row:
        return {"collection_id": str(row["collection_id"]), "name": str(row["name"])}
    if COLLECTIONS:
        key = random.choice(list(COLLECTIONS))
        return {"collection_id": str(key), "name": str(COLLECTIONS[key].get("name", key))}
    return None


def _random_lucky_cards() -> list[int]:
    with get_connection() as db:
        rows = db.execute(
            "SELECT card_id FROM cards WHERE rarity IN (?, ?, ?, ?) ORDER BY RANDOM() LIMIT 5",
            tuple(RARITY_MINIMUMS),
        ).fetchall()
    ids = [int(r["card_id"]) for r in rows]
    if len(ids) < 5:
        remaining = [cid for cid in LEGACY_CARD_MAP if cid not in ids]
        random.shuffle(remaining)
        ids.extend(remaining[:5 - len(ids)])
    return ids[:5]


def _pick_voice_line(mood: int) -> str:
    lines = [
        "🎩 *The Gambler:* The room is quiet. Suspiciously quiet. Someone bring me something interesting.",
        "🎩 *The Gambler:* I have changed my mind. I want Limited cards today. Don't ask why.",
        "🎩 *The Gambler:* Five cards have caught my eye. Unfortunately, I am not telling you which five. Yet.",
        "🎩 *The Gambler:* I do hope you're keeping your duplicates polished. I dislike dusty merchandise.",
        "🎩 *The Gambler:* I am not greedy. I am a collector with expensive taste. There is a difference.",
        "🎩 *The Gambler:* Someone made an excellent deal with me earlier. I am still deciding whether to be pleased or offended.",
        "🎩 *The Gambler:* Bring your sacks over here. I promise to look only slightly disappointed.",
        "🎩 *The Gambler:* I heard someone say they would never sell to me. Adorable.",
        "🎩 *The Gambler:* My vault is full, my patience is limited, and my taste remains impeccable.",
        "🎩 *The Gambler:* I am watching the market. The market is making poor decisions.",
    ]
    if mood >= 60:
        lines.extend([
            "🎩 *The Gambler:* Hm. I am in a generous mood. Do not make me regret it.",
            "🎩 *The Gambler:* Perhaps today I shall surprise someone with a rather lovely offer.",
        ])
    if mood > 90:
        lines.append(
            "🎩 *The Gambler:* I feel positively magnificent. Someone may even find a little mystery in my envelope."
        )
    if mood < 30:
        lines.extend([
            "🎩 *The Gambler:* Do not test my patience today. I am in no mood for foolish offers.",
            "🎩 *The Gambler:* I woke up irritated. Fortunately, your duplicates may improve my evening.",
        ])
    return random.choice(lines)


async def setup(bot: commands.Bot):
    await bot.add_cog(Gambler(bot))
