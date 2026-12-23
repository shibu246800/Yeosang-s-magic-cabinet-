
"""Drop command for Yeosang's Magic Cabinet.

Loads uploaded cards from Turso automatically while retaining support for
legacy cards stored in the Python data files.
Includes persistent automatic cooldown reminders.

Event cards:
- Only eligible while their associated event is active.
- Never eligible before the event starts or after it expires.
- Immediately excluded when an event is manually disabled.
- Cannot be claimed by a player who already owns that card.
- Are only distributed through /drop.
"""

import asyncio
import logging
import random
import time
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands, tasks

from magic_cabinet.card_display import create_card_strip
from magic_cabinet.data.collections import COLLECTIONS
from magic_cabinet.data.epic import CARDS as EPIC_CARDS
from magic_cabinet.data.limited import CARDS as LIMITED_CARDS
from magic_cabinet.data.normal import CARDS as NORMAL_CARDS
from magic_cabinet.data.rare import CARDS as RARE_CARDS
from magic_cabinet.database import get_connection
from magic_cabinet.weekly_tracker import record_weekly_progress


DROP_CARD_COUNT = 3
DROP_DURATION = 20

OWNER_CLAIM_COOLDOWN = 20 * 60
OWNER_SKIP_COOLDOWN = 5 * 60

REMINDER_CHECK_INTERVAL = 15

OWNER_EMOTE = "<:owner_bag:1552939106731032646>"
GLIMMER_EMOTE = "<:glimmer:1554842064464773172>"
MOONVEIL_EMOTE = "<:moonveil:1556516914539532288>"

CABINET_COLOR = discord.Color.from_str("#4E0017")
DROP_OWNER_REWARD = 30

DROP_RATES = {
    "★": 65,
    "★★": 20,
    "★★★": 9,
    "★★★★": 6,
}

EVENT_DROP_RATE = 0.0

POSITION_EMOTES = {
    1: "<:emoji_16:1555890252118368336>",
    2: "<:emoji_17:1555890288667402241>",
    3: "<:emoji_18:1555890318057013248>",
}

RARITY_REWARDS = {
    "★": 50,
    "★★": 80,
    "★★★": 120,
    "★★★★": 180,
}

LEGACY_RARITY_CARDS = {
    "★": NORMAL_CARDS,
    "★★": RARE_CARDS,
    "★★★": EPIC_CARDS,
    "★★★★": LIMITED_CARDS,
}

RARITY_EMOTES = {
    "★": "<:silver_normal:1552761791606689933>",
    "★★": "<:sapphire_rare:1552761835587899513>",
    "★★★": "<:eclipse_epic:1552761873076850758>",
    "★★★★": "<:bloodrose_limited:1552761891472810144>",
    "★★★★★": "<:golden_legendary:1552761908652671056>",
}

VAULT_SERIES = {
    "BB": "Velvet Moon",
    "GG": "Roseglass",
    "BG": "Golden Thread",
}

VALID_VAULTS = {"BB", "GG", "BG"}
VALID_DROP_RARITIES = set(DROP_RATES)

logger = logging.getLogger(__name__)


# ============================================================
# EVENT ELIGIBILITY
# ============================================================

def _parse_event_datetime(value) -> datetime | None:
    """Convert an event timestamp into an aware UTC datetime."""

    if not value:
        return None

    try:
        parsed = datetime.fromisoformat(
            str(value).replace("Z", "+00:00")
        )

        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)

        return parsed.astimezone(timezone.utc)

    except (TypeError, ValueError):
        return None


def get_active_event_collections() -> dict[str, float]:
    """
    Return currently eligible EVENT collections and their configured rates.

    An event must:
    - Have active status.
    - Be approved.
    - Not be manually disabled.
    - Have reached its start time.
    - Not have passed its end time.
    - Have a positive collection drop rate.
    """

    now = datetime.now(timezone.utc)

    query = """
        SELECT
            e.start_at,
            e.duration_seconds,
            ec.collection_id,
            COALESCE(ecr.drop_rate, 0) AS drop_rate,
            c.vault
        FROM events AS e
        JOIN event_collections AS ec
            ON ec.event_id = e.event_id
        JOIN collections AS c
            ON c.collection_id = ec.collection_id
        LEFT JOIN event_collection_rates AS ecr
            ON ecr.event_id = ec.event_id
            AND ecr.collection_id = ec.collection_id
        WHERE e.status = 'active'
          AND e.approved = 1
          AND e.manual_disabled = 0
          AND c.vault = 'EVENT'
    """

    with get_connection() as connection:
        rows = connection.execute(query).fetchall()

    active_collections = {}

    for row in rows:
        start_at = _parse_event_datetime(row["start_at"])

        if start_at is None:
            continue

        try:
            duration = int(row["duration_seconds"])
            rate = float(row["drop_rate"])
        except (TypeError, ValueError):
            continue

        if duration <= 0 or rate <= 0:
            continue

        start_timestamp = start_at.timestamp()
        end_timestamp = start_timestamp + duration
        now_timestamp = now.timestamp()

        if now_timestamp < start_timestamp:
            continue

        if now_timestamp >= end_timestamp:
            continue

        collection_id = str(row["collection_id"])

        active_collections[collection_id] = (
            active_collections.get(collection_id, 0.0) + rate
        )

    return active_collections


def is_event_card_eligible(card_id: int) -> bool:
    """Check whether an event card currently belongs to an active event."""

    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT collection_id, vault
            FROM cards
            WHERE card_id = ?
            """,
            (card_id,),
        ).fetchone()

    if row is None or row["vault"] != "EVENT":
        return False

    active_collections = get_active_event_collections()

    return (
        str(row["collection_id"]) in active_collections
        and active_collections[str(row["collection_id"])] > 0
    )


def _load_active_event_cards(
    active_collections: dict[str, float],
) -> list[dict]:
    """Load cards from collections belonging to active events only."""

    if not active_collections:
        return []

    collection_ids = list(active_collections)
    placeholders = ", ".join("?" for _ in collection_ids)

    query = f"""
        SELECT
            c.card_id,
            c.collection_id,
            c.rarity,
            c.vault,
            c.image_url,
            co.name AS collection_name,
            co.series AS series
        FROM cards AS c
        JOIN collections AS co
            ON co.collection_id = c.collection_id
        WHERE c.collection_id IN ({placeholders})
          AND c.vault = 'EVENT'
          AND c.rarity IN (?, ?, ?, ?)
    """

    parameters = tuple(collection_ids) + tuple(DROP_RATES.keys())

    with get_connection() as connection:
        rows = connection.execute(
            query,
            parameters,
        ).fetchall()

    cards = []

    for row in rows:
        if not row["image_url"]:
            continue

        cards.append({
            "id": int(row["card_id"]),
            "stars": row["rarity"],
            "image": row["image_url"],
            "collection_id": str(row["collection_id"]),
            "vault": "EVENT",
            "name": f"Card {row['card_id']}",
            "collection_name": row["collection_name"] or "Unknown Collection",
            "series": row["series"] or "Event",
            "source": "event",
        })

    return cards


# ============================================================
# CARD SELECTION
# ============================================================

def _legacy_collection(collection_id: str) -> dict:
    return COLLECTIONS.get(
        collection_id,
        {
            "name": "Unknown Collection",
            "vault": collection_id.split("_")[0],
        },
    )


def _normalise_legacy_card(card: dict) -> dict | None:
    """Convert a legacy Python card to the common drop-card format."""

    try:
        card_id = int(card["id"])
        rarity = card["stars"]
        collection_id = str(card["collection_id"])
        image_url = card.get("image", "")
    except (KeyError, TypeError, ValueError):
        return None

    if rarity not in VALID_DROP_RARITIES or not image_url:
        return None

    collection = _legacy_collection(collection_id)
    vault = collection.get(
        "vault",
        collection_id.split("_")[0],
    )

    if vault not in VALID_VAULTS:
        return None

    return {
        "id": card_id,
        "stars": rarity,
        "image": image_url,
        "collection_id": collection_id,
        "vault": vault,
        "name": card.get("name", f"Card {card_id}"),
        "collection_name": collection.get(
            "name",
            "Unknown Collection",
        ),
        "series": collection.get("series") or VAULT_SERIES.get(
            vault,
            "Unknown Series",
        ),
        "source": "legacy",
    }


def _load_database_cards(selected_vaults: list[str]) -> list[dict]:
    """Load eligible uploaded regular cards and collection metadata."""

    vaults = [
        vault
        for vault in selected_vaults
        if vault in VALID_VAULTS
    ]

    if not vaults:
        return []

    placeholders = ", ".join("?" for _ in vaults)

    query = f"""
        SELECT
            c.card_id,
            c.collection_id,
            c.rarity,
            c.vault,
            c.image_url,
            co.name AS collection_name,
            co.series AS series
        FROM cards AS c
        LEFT JOIN collections AS co
            ON co.collection_id = c.collection_id
        WHERE c.vault IN ({placeholders})
          AND c.rarity IN (?, ?, ?, ?)
    """

    parameters = tuple(vaults) + tuple(DROP_RATES.keys())

    with get_connection() as connection:
        rows = connection.execute(
            query,
            parameters,
        ).fetchall()

    cards = []

    for row in rows:
        try:
            card_id = int(row["card_id"])
            rarity = row["rarity"]
            vault = row["vault"]
            collection_id = str(row["collection_id"])
            image_url = row["image_url"]

        except (KeyError, TypeError, ValueError):
            logger.exception(
                "Skipping malformed card row from Turso."
            )
            continue

        if rarity not in VALID_DROP_RARITIES:
            continue

        if vault not in vaults or not image_url:
            continue

        collection_name = (
            row["collection_name"]
            or "Unknown Collection"
        )

        series = (
            row["series"]
            or VAULT_SERIES.get(vault, "Unknown Series")
        )

        cards.append({
            "id": card_id,
            "stars": rarity,
            "image": image_url,
            "collection_id": collection_id,
            "vault": vault,
            "name": f"Card {card_id}",
            "collection_name": collection_name,
            "series": series,
            "source": "database",
        })

    return cards


def load_drop_pool(selected_vaults: list[str]) -> list[dict]:
    """Combine legacy and Turso regular cards."""

    selected = set(selected_vaults) & VALID_VAULTS

    if not selected:
        return []

    database_cards = _load_database_cards(
        sorted(selected)
    )

    database_ids = {
        card["id"]
        for card in database_cards
    }

    legacy_cards = []

    for rarity_cards in LEGACY_RARITY_CARDS.values():

        for original_card in rarity_cards:

            card = _normalise_legacy_card(original_card)

            if card is None or card["vault"] not in selected:
                continue

            if card["id"] in database_ids:
                continue

            legacy_cards.append(card)

    seen_ids = set(database_ids)
    unique_legacy = []

    for card in legacy_cards:

        if card["id"] in seen_ids:
            continue

        seen_ids.add(card["id"])
        unique_legacy.append(card)

    return database_cards + unique_legacy


def choose_drop_cards(
    selected_vaults: list[str],
    count: int = DROP_CARD_COUNT,
    excluded_card_ids: set[int] | None = None,
) -> list[dict]:
    """
    Choose regular and event cards.

    Regular rarity weights remain unchanged.

    Event collection rates are used as percentages per card position.
    The combined event chance is capped at 5%.
    """

    regular_cards = load_drop_pool(selected_vaults)

    if excluded_card_ids:
        regular_cards = [
            card for card in regular_cards
            if int(card["id"]) not in excluded_card_ids
        ]

    active_event_collections = get_active_event_collections()

    event_cards = _load_active_event_cards(
        active_event_collections
    )

    if excluded_card_ids:
        event_cards = [
            card for card in event_cards
            if int(card["id"]) not in excluded_card_ids
        ]

    selected_cards = []
    used_ids = set()

    for _ in range(count):

        available_events = [
            card for card in event_cards
            if card["id"] not in used_ids
        ]

        available_regular = [
            card for card in regular_cards
            if card["id"] not in used_ids
        ]

        event_collection_rates = {}

        for card in available_events:
            collection_id = card["collection_id"]

            if collection_id not in event_collection_rates:
                event_collection_rates[collection_id] = (
                    active_event_collections.get(collection_id, 0.0)
                )

        event_collection_rates = {
            collection_id: rate
            for collection_id, rate in event_collection_rates.items()
            if rate > 0
        }

        total_event_rate = min(
            sum(event_collection_rates.values()),
            5.0,
        )

        choose_event = (
            bool(available_events)
            and total_event_rate > 0
            and random.random() * 100 < total_event_rate
        )

        selected_card = None

        if choose_event:

            eligible_collections = [
                collection_id
                for collection_id in event_collection_rates
                if any(
                    card["collection_id"] == collection_id
                    for card in available_events
                )
            ]

            if eligible_collections:

                selected_collection = random.choices(
                    eligible_collections,
                    weights=[
                        event_collection_rates[collection_id]
                        for collection_id in eligible_collections
                    ],
                    k=1,
                )[0]

                collection_cards = [
                    card for card in available_events
                    if card["collection_id"] == selected_collection
                ]

                selected_card = random.choice(collection_cards)

        if selected_card is None:

            if not available_regular:
                raise RuntimeError(
                    "There are not enough eligible cards to create this drop."
                )

            cards_by_rarity = {
                rarity: [
                    card for card in available_regular
                    if card["stars"] == rarity
                ]
                for rarity in DROP_RATES
            }

            available_rarities = [
                rarity for rarity, cards in cards_by_rarity.items()
                if cards
            ]

            if not available_rarities:
                raise RuntimeError(
                    "The regular drop pool has no eligible cards."
                )

            selected_rarity = random.choices(
                available_rarities,
                weights=[
                    DROP_RATES[rarity]
                    for rarity in available_rarities
                ],
                k=1,
            )[0]

            selected_card = random.choice(
                cards_by_rarity[selected_rarity]
            )

        selected_cards.append(selected_card)
        used_ids.add(selected_card["id"])

    return selected_cards


# ============================================================
# COLLECTION INFORMATION
# ============================================================

def get_collection(collection_id: str) -> dict:
    return _legacy_collection(collection_id)


def get_collection_name(
    collection_id: str,
    card: dict | None = None,
) -> str:

    if card and card.get("collection_name"):
        return card["collection_name"]

    return get_collection(
        collection_id
    ).get(
        "name",
        "Unknown Collection",
    )


def get_series(
    collection_id: str,
    card: dict | None = None,
) -> str:

    if card and card.get("series"):
        return card["series"]

    collection = get_collection(collection_id)

    if collection.get("series"):
        return collection["series"]

    vault = collection.get(
        "vault",
        collection_id.split("_")[0],
    )

    return VAULT_SERIES.get(
        vault,
        "Unknown Series",
    )


def get_card_name(card: dict) -> str:
    return card.get(
        "name",
        f"Card {card['id']}",
    )


def get_card_image(card: dict) -> str:
    return card.get("image", "")


def get_card_vault(card: dict) -> str:

    if card.get("vault"):
        return card["vault"]

    collection_id = card["collection_id"]
    collection = get_collection(collection_id)

    return collection.get(
        "vault",
        collection_id.split("_")[0],
    )


def get_rarity_reward(card: dict) -> int:
    return RARITY_REWARDS.get(
        card["stars"],
        0,
    )


# ============================================================
# DATABASE HELPERS
# ============================================================

def ensure_drop_cooldown_table():
    """Create the persistent cooldown table if it does not exist."""

    with get_connection() as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS drop_cooldowns (
                user_id INTEGER PRIMARY KEY,
                available_at INTEGER NOT NULL
            )
            """
        )


def ensure_drop_reminder_table():
    """Create the persistent cooldown reminder table."""

    with get_connection() as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS drop_cooldown_reminders (
                user_id INTEGER PRIMARY KEY,
                channel_id INTEGER NOT NULL,
                available_at INTEGER NOT NULL
            )
            """
        )


def get_drop_cooldown(user_id: int) -> int:
    """Return the remaining owner cooldown in seconds."""

    ensure_drop_cooldown_table()

    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT available_at
            FROM drop_cooldowns
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()

    if row is None:
        return 0

    return max(
        0,
        int(row["available_at"]) - int(time.time()),
    )


def set_drop_cooldown(
    user_id: int,
    owner_claimed: bool,
    channel_id: int,
):
    """Save the owner's cooldown and reminder in Turso."""

    cooldown = (
        OWNER_CLAIM_COOLDOWN
        if owner_claimed
        else OWNER_SKIP_COOLDOWN
    )

    available_at = int(time.time()) + cooldown

    ensure_drop_cooldown_table()
    ensure_drop_reminder_table()

    with get_connection() as connection:

        connection.execute(
            """
            INSERT INTO drop_cooldowns (
                user_id,
                available_at
            )
            VALUES (?, ?)

            ON CONFLICT(user_id)
            DO UPDATE SET
                available_at = excluded.available_at
            """,
            (
                user_id,
                available_at,
            ),
        )

        connection.execute(
            """
            INSERT INTO drop_cooldown_reminders (
                user_id,
                channel_id,
                available_at
            )
            VALUES (?, ?, ?)

            ON CONFLICT(user_id)
            DO UPDATE SET
                channel_id = excluded.channel_id,
                available_at = excluded.available_at
            """,
            (
                user_id,
                channel_id,
                available_at,
            ),
        )


def get_due_drop_reminders() -> list[dict]:
    """Return reminders whose cooldowns have expired."""

    ensure_drop_reminder_table()

    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT
                user_id,
                channel_id,
                available_at
            FROM drop_cooldown_reminders
            WHERE available_at <= ?
            """,
            (int(time.time()),),
        ).fetchall()

    return [
        {
            "user_id": int(row["user_id"]),
            "channel_id": int(row["channel_id"]),
            "available_at": int(row["available_at"]),
        }
        for row in rows
    ]


def delete_drop_reminder(
    user_id: int,
    available_at: int,
):
    """Delete only the reminder that was successfully delivered."""

    with get_connection() as connection:
        connection.execute(
            """
            DELETE FROM drop_cooldown_reminders
            WHERE user_id = ?
              AND available_at = ?
            """,
            (
                user_id,
                available_at,
            ),
        )


def get_bag_quantity(
    user_id: int,
    card_id: int,
) -> int:

    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT quantity
            FROM bag
            WHERE user_id = ?
              AND card_id = ?
            """,
            (
                user_id,
                card_id,
            ),
        ).fetchone()

    return int(row["quantity"]) if row else 0


def get_owned_card_ids(user_id: int) -> set[int]:
    """Fetch every card ID already held by a player."""

    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT card_id
            FROM bag
            WHERE user_id = ?
              AND quantity > 0
            """,
            (user_id,),
        ).fetchall()

    return {
        int(row["card_id"])
        for row in rows
    }


def get_active_moonveil_ticket(
    user_id: int,
) -> int | None:
    """Return the active Moonveil ticket with an unused charge."""

    now = datetime.now(
        timezone.utc
    ).isoformat()

    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT ticket_id
            FROM booster_tickets
            WHERE user_id = ?
              AND booster_id = 'moonveil'
              AND activated_at IS NOT NULL
              AND expires_at > ?
              AND uses_remaining > 0
            ORDER BY activated_at ASC
            LIMIT 1
            """,
            (
                user_id,
                now,
            ),
        ).fetchone()

    return int(row["ticket_id"]) if row else None


def consume_moonveil_use(
    user_id: int,
    ticket_id: int,
) -> bool:
    """Consume one Moonveil use after the drop has been created."""

    now = datetime.now(
        timezone.utc
    ).isoformat()

    with get_connection() as connection:
        cursor = connection.execute(
            """
            UPDATE booster_tickets
            SET uses_remaining = uses_remaining - 1
            WHERE ticket_id = ?
              AND user_id = ?
              AND booster_id = 'moonveil'
              AND activated_at IS NOT NULL
              AND expires_at > ?
              AND uses_remaining > 0
            """,
            (
                ticket_id,
                user_id,
                now,
            ),
        )

    return cursor.rowcount == 1


def consume_active_dreamstep_use(user_id: int) -> bool:
    """
    Consume one active Dreamstep use when the drop owner first selects a card.

    The use is not consumed when the owner does not make a selection.
    """

    now = datetime.now(
        timezone.utc
    ).isoformat()

    with get_connection() as connection:
        cursor = connection.execute(
            """
            UPDATE booster_tickets
            SET uses_remaining = uses_remaining - 1
            WHERE ticket_id = (
                SELECT ticket_id
                FROM booster_tickets
                WHERE user_id = ?
                  AND booster_id = 'dreamstep'
                  AND activated_at IS NOT NULL
                  AND expires_at > ?
                  AND uses_remaining > 0
                ORDER BY activated_at ASC
                LIMIT 1
            )
              AND user_id = ?
              AND booster_id = 'dreamstep'
              AND activated_at IS NOT NULL
              AND expires_at > ?
              AND uses_remaining > 0
            """,
            (
                user_id,
                now,
                user_id,
                now,
            ),
        )

    return cursor.rowcount == 1


def has_active_glimmerfall(user_id: int) -> bool:
    """Check whether the player has an active Glimmerfall."""

    now = datetime.now(
        timezone.utc
    ).isoformat()

    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT ticket_id
            FROM booster_tickets
            WHERE user_id = ?
              AND booster_id = 'glimmerfall'
              AND activated_at IS NOT NULL
              AND expires_at > ?
            LIMIT 1
            """,
            (
                user_id,
                now,
            ),
        ).fetchone()

    return row is not None


def add_to_bag(
    user_id: int,
    card_id: int,
    copies: int = 1,
) -> tuple[int, bool]:
    """Add copies of a card, protecting event-card ownership."""

    # Check event eligibility before opening the Bag write connection.
    # Event cards can only be received while their event is active.
    with get_connection() as connection:
        card_row = connection.execute(
            """
            SELECT vault
            FROM cards
            WHERE card_id = ?
            """,
            (card_id,),
        ).fetchone()

    if card_row and card_row["vault"] == "EVENT":

        if not is_event_card_eligible(card_id):
            raise RuntimeError(
                "This event is no longer active. The card cannot be claimed."
            )

        # Event cards are unique per player.
        copies = 1

    with get_connection() as connection:

        row = connection.execute(
            """
            SELECT quantity
            FROM bag
            WHERE user_id = ?
              AND card_id = ?
            """,
            (
                user_id,
                card_id,
            ),
        ).fetchone()

        if card_row and card_row["vault"] == "EVENT":
            if row is not None and int(row["quantity"]) > 0:
                raise RuntimeError(
                    "You already own this event card."
                )

        if row is None:

            connection.execute(
                """
                INSERT INTO bag (
                    user_id,
                    card_id,
                    quantity
                )
                VALUES (?, ?, ?)
                """,
                (
                    user_id,
                    card_id,
                    copies,
                ),
            )

            return copies, True

        new_quantity = row["quantity"] + copies

        connection.execute(
            """
            UPDATE bag
            SET quantity = ?
            WHERE user_id = ?
              AND card_id = ?
            """,
            (
                new_quantity,
                user_id,
                card_id,
            ),
        )

        return new_quantity, False


def add_glimmers(
    user_id: int,
    amount: int,
):
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO balances (
                user_id,
                glimmers
            )
            VALUES (?, ?)

            ON CONFLICT(user_id)
            DO UPDATE SET
                glimmers = balances.glimmers + excluded.glimmers
            """,
            (
                user_id,
                amount,
            ),
        )


def get_player_vaults(user_id: int) -> list[str]:
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT vault
            FROM player_vaults
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchall()

    return [
        row["vault"]
        for row in rows
        if row["vault"] in VALID_VAULTS
    ]


def get_saved_drop_channels(guild_id: int) -> list[int]:
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT
                channel1_id,
                channel2_id,
                channel3_id,
                channel4_id,
                channel5_id
            FROM drop_channels
            WHERE guild_id = ?
            """,
            (guild_id,),
        ).fetchone()

    if row is None:
        return []

    return [
        row[f"channel{number}_id"]
        for number in range(1, 6)
        if row[f"channel{number}_id"] is not None
    ]


# ============================================================
# CLAIM REWARDS
# ============================================================

def process_claim_rewards(
    user_id: int,
    card_id: int,
    rarity_reward: int,
    is_owner: bool,
    dreamstep: bool = False,
) -> tuple[int, bool, int]:
    """Process a card claim and its rewards outside Discord's event loop."""

    copies_to_add = (
        2
        if is_owner and dreamstep
        else 1
    )

    quantity, was_new = add_to_bag(
        user_id,
        card_id,
        copies=copies_to_add,
    )

    total_reward = rarity_reward

    if is_owner:
        total_reward += DROP_OWNER_REWARD

    if has_active_glimmerfall(user_id):
        total_reward *= 2

    add_glimmers(
        user_id,
        total_reward,
    )

    try:
        record_weekly_progress(
            user_id,
            "drops",
            1,
        )

    except Exception:
        logger.exception(
            "Could not record weekly drop progress for user %s.",
            user_id,
        )

    return quantity, was_new, total_reward


# ============================================================
# CARD FORMATTING
# ============================================================

def format_card(
    card: dict,
    owner_card_ids: set[int],
    position: int,
) -> str:

    rarity_emote = RARITY_EMOTES[card["stars"]]
    position_emote = POSITION_EMOTES[position]
    collection_id = card["collection_id"]

    vault = get_card_vault(card)

    collection_name = get_collection_name(
        collection_id,
        card,
    )

    owner_has_card = (
        int(card["id"]) in owner_card_ids
    )

    owner_marker = (
        f"{OWNER_EMOTE} "
        if owner_has_card
        else ""
    )

    return (
        f"{owner_marker}{rarity_emote} ❖ {position_emote} "
        f"`{vault}` • **{collection_name}**"
    )


# ============================================================
# CARD BUTTONS
# ============================================================

class CardButton(discord.ui.Button):

    def __init__(
        self,
        card: dict,
        number: int,
        owner_id: int,
        view: "CardDropView",
    ):

        self.card = card
        self.number = number
        self.owner_id = owner_id
        self.card_view = view
        self.claimant: discord.Member | discord.User | None = None

        super().__init__(
            label="0",
            emoji=discord.PartialEmoji.from_str(
                RARITY_EMOTES[card["stars"]]
            ),
            style=discord.ButtonStyle.secondary,
            custom_id=f"cabinet_card_{card['id']}_{number}",
        )

    async def callback(
        self,
        interaction: discord.Interaction,
    ):

        await interaction.response.defer()

        view = self.card_view
        user_id = interaction.user.id

        async with view.claim_lock:

            if view.expired:
                await interaction.followup.send(
                    embed=discord.Embed(
                        description="✦ This drop has already ended.",
                        color=CABINET_COLOR,
                    ),
                    ephemeral=True,
                )
                return

            selected_vaults = await asyncio.to_thread(
                get_player_vaults,
                user_id,
            )

            if not selected_vaults:
                await interaction.followup.send(
                    embed=discord.Embed(
                        description=(
                            "🔒 Your Cabinet Vaults are not set yet.\n\n"
                            "Use `/magic awaken` to choose your Vaults first."
                        ),
                        color=CABINET_COLOR,
                    ),
                    ephemeral=True,
                )
                return

            card_vault = get_card_vault(self.card)

            # Event cards are global event rewards.
            # They do not require the player to select an EVENT Vault.
            if card_vault == "EVENT":

                eligible = await asyncio.to_thread(
                    is_event_card_eligible,
                    int(self.card["id"]),
                )

                if not eligible:
                    await interaction.followup.send(
                        embed=discord.Embed(
                            description=(
                                "✦ This event has ended or is not active. "
                                "This card can no longer be claimed."
                            ),
                            color=CABINET_COLOR,
                        ),
                        ephemeral=True,
                    )
                    return

                owned_quantity = await asyncio.to_thread(
                    get_bag_quantity,
                    user_id,
                    int(self.card["id"]),
                )

                if owned_quantity > 0:
                    await interaction.followup.send(
                        embed=discord.Embed(
                            description=(
                                "✦ You already own this event card! "
                                "Event cards cannot be claimed twice."
                            ),
                            color=CABINET_COLOR,
                        ),
                        ephemeral=True,
                    )
                    return

            elif card_vault not in selected_vaults:

                await interaction.followup.send(
                    embed=discord.Embed(
                        description=(
                            f"🔒 This card belongs to the **{card_vault} Vault**.\n\n"
                            "You haven't selected this Vault, so you cannot "
                            "claim this card.\n\nYour selected Vaults:\n"
                            + "\n".join(
                                f"➤ **{vault}**"
                                for vault in selected_vaults
                            )
                        ),
                        color=CABINET_COLOR,
                    ),
                    ephemeral=True,
                )
                return

            is_owner = user_id == view.owner_id

            previous_choice = view.player_choices.get(user_id)

            if not is_owner:

                if previous_choice is not None:
                    await interaction.followup.send(
                        embed=discord.Embed(
                            description=(
                                "✦ You have already claimed a card from this "
                                "drop.\n\nOnly one card may be claimed per "
                                "player in each drop."
                            ),
                            color=CABINET_COLOR,
                        ),
                        ephemeral=True,
                    )
                    return

                if self.claimant is not None:
                    await interaction.followup.send(
                        embed=discord.Embed(
                            description="✦ This card has already been claimed.",
                            color=CABINET_COLOR,
                        ),
                        ephemeral=True,
                    )
                    return

                self.claimant = interaction.user
                view.player_choices[user_id] = self.number

            else:

                if previous_choice == self.number:
                    await interaction.followup.send(
                        embed=discord.Embed(
                            description=(
                                f"{OWNER_EMOTE} You are already claiming "
                                "this card."
                            ),
                            color=CABINET_COLOR,
                        ),
                        ephemeral=True,
                    )
                    return

                if previous_choice is not None:

                    previous_button = view.get_button(
                        previous_choice
                    )

                    if (
                        previous_button is not None
                        and previous_button.claimant is not None
                        and previous_button.claimant.id == user_id
                    ):
                        previous_button.claimant = None
                        previous_button.label = "0"

                if (
                    self.claimant is not None
                    and self.claimant.id != user_id
                ):

                    previous_claimant = self.claimant

                    if (
                        view.player_choices.get(previous_claimant.id)
                        == self.number
                    ):
                        del view.player_choices[
                            previous_claimant.id
                        ]

                self.claimant = interaction.user
                view.player_choices[user_id] = self.number

                if not view.dreamstep_triggered:

                    try:
                        dreamstep_consumed = await asyncio.to_thread(
                            consume_active_dreamstep_use,
                            user_id,
                        )

                    except Exception:
                        logger.exception(
                            "Could not consume Dreamstep for the drop owner."
                        )
                        dreamstep_consumed = False

                    if dreamstep_consumed:
                        view.dreamstep_triggered = True

            self.label = (
                "1"
                if self.claimant
                else "0"
            )

            await interaction.edit_original_response(
                view=view
            )


# ============================================================
# DROP VIEW
# ============================================================

class CardDropView(discord.ui.View):

    def __init__(
        self,
        cards: list[dict],
        owner_id: int,
        channel_id: int,
    ):

        super().__init__(
            timeout=DROP_DURATION
        )

        self.cards = cards
        self.owner_id = owner_id
        self.channel_id = channel_id

        self.player_choices: dict[int, int] = {}

        self.expired = False
        self.message: discord.Message | None = None

        self.claim_lock = asyncio.Lock()
        self.dreamstep_triggered = False

        for number, card in enumerate(
            cards,
            start=1,
        ):
            self.add_item(
                CardButton(
                    card,
                    number,
                    owner_id,
                    self,
                )
            )

    def get_button(
        self,
        number: int,
    ) -> CardButton | None:

        for item in self.children:
            if (
                isinstance(item, CardButton)
                and item.number == number
            ):
                return item

        return None

    async def on_timeout(self):

        async with self.claim_lock:

            self.expired = True

            for item in self.children:
                if isinstance(item, CardButton):
                    item.disabled = True

            owner_claimed = any(
                isinstance(item, CardButton)
                and item.claimant is not None
                and item.claimant.id == self.owner_id
                for item in self.children
            )

        try:
            await asyncio.to_thread(
                set_drop_cooldown,
                self.owner_id,
                owner_claimed,
                self.channel_id,
            )

        except Exception:
            logger.exception(
                "Failed to save the drop owner's cooldown."
            )

        if self.message is not None:

            try:
                await self.message.edit(
                    view=self
                )

            except discord.NotFound:
                pass

            except discord.HTTPException:
                logger.exception(
                    "Could not disable expired drop buttons."
                )

            await self.send_results()

    async def send_results(self):

        if self.message is None:
            return

        result_lines = []

        for item in self.children:

            if not isinstance(item, CardButton):
                continue

            card = item.card
            card_number = item.number

            image_url = get_card_image(card)
            rarity = card["stars"]
            rarity_reward = get_rarity_reward(card)

            collection_id = card["collection_id"]

            vault = get_card_vault(card)

            collection_name = get_collection_name(
                collection_id,
                card,
            )

            series_name = get_series(
                collection_id,
                card,
            )

            position_emote = POSITION_EMOTES[card_number]

            if item.claimant is None:

                result_lines.append(
                    f"**{position_emote}**\n"
                    "No selections\n"
                    f"-# ☆ Card ID: `{card['id']}` ☆ Collection ID: "
                    f"`{collection_id}` ({collection_name}) ☆ "
                    f"Series: {series_name} ({vault})"
                )

                continue

            claimant = item.claimant
            is_owner = claimant.id == self.owner_id

            owner_gets_dreamstep = (
                is_owner and self.dreamstep_triggered
            )

            try:

                quantity, was_new, total_reward = await asyncio.to_thread(
                    process_claim_rewards,
                    claimant.id,
                    card["id"],
                    rarity_reward,
                    is_owner,
                    owner_gets_dreamstep,
                )

            except RuntimeError as error:

                result_lines.append(
                    f"**{position_emote}**\n"
                    f"{claimant.mention}\n"
                    f"-# ✦ Card ID: `{card['id']}`\n"
                    f"✦ Claim unsuccessful: {error}"
                )

                continue

            if owner_gets_dreamstep:

                status = (
                    "💫 **Dreamstep activated!** You received **2 copies** "
                    "of this card!\n"
                    f"You now have **{quantity}** copies!"
                )

                if not was_new:
                    status += (
                        "\nYou got a dupie! You can either: "
                        "`/sell` or `/merge`"
                    )

            else:

                status = (
                    "You got a new card!"
                    if was_new
                    else (
                        f"You now have **{quantity}** copies!\n"
                        "You got a dupie! You can either: `/sell` or `/merge`"
                    )
                )

            if is_owner:

                normal_reward = (
                    rarity_reward + DROP_OWNER_REWARD
                )

                reward_text = (
                    f"-# {rarity} 》 {rarity_reward} + {DROP_OWNER_REWARD} "
                    f"(drop rewards) = {total_reward} {GLIMMER_EMOTE} "
                    "are added to your purse!"
                )

                if total_reward == normal_reward * 2:
                    reward_text += (
                        f"\n-# ✨ Glimmerfall bonus: "
                        f"2× {normal_reward} Glimmers!"
                    )

            else:

                reward_text = (
                    f"-# {rarity} 》 {rarity_reward} {GLIMMER_EMOTE} "
                    "of glimmers are added to your purse!"
                )

                if total_reward == rarity_reward * 2:
                    reward_text += (
                        f"\n-# ✨ Glimmerfall bonus: "
                        f"2× {rarity_reward} Glimmers!"
                    )

            view_line = (
                f"[View]({image_url}) {claimant.mention}"
                if image_url
                else claimant.mention
            )

            result_lines.append(
                f"**{position_emote}**\n{view_line}\n"
                f"-# ☆ Card ID: `{card['id']}` ☆ Collection ID: "
                f"`{collection_id}` ({collection_name}) ☆ "
                f"Series: {series_name} ({vault})\n\n"
                f"{status}\n\n{reward_text}"
            )

        result_text = (
            "╭────────────── ✦ ──────────────╮\n"
            "           ✨ CONGRATS! The results are in.\n"
            "╰────────────── ✦ ──────────────╯\n\n"
            + "\n╰─────── ⋆⋅☆⋅⋆ ───────╯\n".join(
                result_lines
            )
            + "\n╰─────── ⋆⋅☆⋅⋆ ───────╯"
        )

        await self.message.reply(
            embed=discord.Embed(
                description=result_text,
                color=CABINET_COLOR,
            )
        )


# ============================================================
# /DROP COMMAND
# ============================================================

class Drop(commands.Cog):

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self):

        await asyncio.to_thread(
            ensure_drop_cooldown_table
        )

        await asyncio.to_thread(
            ensure_drop_reminder_table
        )

        if not self.cooldown_reminder.is_running():
            self.cooldown_reminder.start()

    async def cog_unload(self):
        self.cooldown_reminder.cancel()

    @tasks.loop(seconds=REMINDER_CHECK_INTERVAL)
    async def cooldown_reminder(self):
        """Send automatic reminders when owner cooldowns expire."""

        try:

            reminders = await asyncio.to_thread(
                get_due_drop_reminders
            )

            for reminder in reminders:

                user_id = reminder["user_id"]
                channel_id = reminder["channel_id"]
                available_at = reminder["available_at"]

                current_remaining = await asyncio.to_thread(
                    get_drop_cooldown,
                    user_id,
                )

                if current_remaining > 0:
                    continue

                channel = self.bot.get_channel(
                    channel_id
                )

                if channel is None:

                    try:
                        channel = await self.bot.fetch_channel(
                            channel_id
                        )

                    except discord.NotFound:
                        logger.warning(
                            "Reminder channel %s no longer exists.",
                            channel_id,
                        )
                        continue

                    except discord.HTTPException:
                        logger.exception(
                            "Could not fetch reminder channel %s.",
                            channel_id,
                        )
                        continue

                try:

                    await channel.send(
                        content=(
                            f"🔔 <@{user_id}>\n\n"
                            "The Magic Master is calling! "
                            "Your cooldown has ended. ✨\n\n"
                            "You can now use `/drop` again! ♡"
                        ),
                        allowed_mentions=discord.AllowedMentions(
                            users=True,
                            roles=False,
                            everyone=False,
                        ),
                    )

                    await asyncio.to_thread(
                        delete_drop_reminder,
                        user_id,
                        available_at,
                    )

                except discord.Forbidden:
                    logger.warning(
                        "Missing permission to send reminder in channel %s.",
                        channel_id,
                    )

                except discord.HTTPException:
                    logger.exception(
                        "Could not send cooldown reminder to %s.",
                        user_id,
                    )

        except Exception:
            logger.exception(
                "Cooldown reminder background task failed."
            )

    @cooldown_reminder.before_loop
    async def before_cooldown_reminder(self):
        await self.bot.wait_until_ready()

    @app_commands.command(
        name="drop",
        description="Drop three cards from the Magic Cabinet.",
    )
    async def drop(
        self,
        interaction: discord.Interaction,
    ):

        await interaction.response.defer()

        try:

            cabinet = self.bot.get_cog("cabinet")

            if cabinet is None:

                await interaction.followup.send(
                    embed=discord.Embed(
                        description=(
                            "The Magic Cabinet setup is currently unavailable."
                        ),
                        color=CABINET_COLOR,
                    )
                )

                return

            if (
                interaction.guild_id is None
                or interaction.guild is None
            ):

                await interaction.followup.send(
                    embed=discord.Embed(
                        description=(
                            "This command can only be used inside a server."
                        ),
                        color=CABINET_COLOR,
                    )
                )

                return

            allowed = await asyncio.to_thread(
                cabinet.is_drop_channel,
                interaction.guild_id,
                interaction.channel_id,
            )

            if not allowed:

                saved_channels = await asyncio.to_thread(
                    get_saved_drop_channels,
                    interaction.guild_id,
                )

                channel_mentions = []

                for channel_id in saved_channels:

                    channel = interaction.guild.get_channel(
                        channel_id
                    )

                    if channel is not None:
                        channel_mentions.append(
                            channel.mention
                        )

                channel_text = (
                    " • ".join(channel_mentions)
                    if channel_mentions
                    else "No configured Drop channels."
                )

                await interaction.followup.send(
                    embed=discord.Embed(
                        description=(
                            "This command can only be used in a configured "
                            "Drop channel.\n\n"
                            f"➷ {channel_text}"
                        ),
                        color=CABINET_COLOR,
                    )
                )

                return

            remaining = await asyncio.to_thread(
                get_drop_cooldown,
                interaction.user.id,
            )

            if remaining > 0:

                minutes, seconds = divmod(
                    remaining,
                    60,
                )

                await interaction.followup.send(
                    embed=discord.Embed(
                        description=(
                            "⏳ **The Cabinet needs a little rest!**\n\n"
                            f"You can start your next drop in "
                            f"**{minutes}m {seconds}s**.\n\n"
                            "Please wait until your cooldown ends."
                        ),
                        color=CABINET_COLOR,
                    ),
                    ephemeral=True,
                )

                return

            selected_vaults = await asyncio.to_thread(
                get_player_vaults,
                interaction.user.id,
            )

            if not selected_vaults:

                await interaction.followup.send(
                    embed=discord.Embed(
                        description=(
                            "🔒 This vault remains sealed.\n"
                            "You haven't chosen a Vault yet.\n\n"
                            "Use `/magic awaken` to begin your Cabinet journey."
                        ),
                        color=CABINET_COLOR,
                    )
                )

                return

            moonveil_ticket_id = await asyncio.to_thread(
                get_active_moonveil_ticket,
                interaction.user.id,
            )

            owner_card_ids = await asyncio.to_thread(
                get_owned_card_ids,
                interaction.user.id,
            )

            excluded_ids = (
                owner_card_ids
                if moonveil_ticket_id
                else None
            )

            cards = await asyncio.to_thread(
                choose_drop_cards,
                selected_vaults,
                DROP_CARD_COUNT,
                excluded_ids,
            )

            card_information = "\n\n".join(
                format_card(
                    card,
                    owner_card_ids,
                    position,
                )
                for position, card in enumerate(
                    cards,
                    start=1,
                )
            )

            card_strip = await create_card_strip(
                cards
            )

            file = discord.File(
                card_strip,
                filename="cabinet_drop.png",
            )

            description = (
                "╭─ ⋆⋅☆⋅⋆ ─╮\n"
                "**This drop is active for 20 seconds.**\n"
                "Unlimited players may participate, but the "
                "drop owner's authority stays put.\n"
                "╰─ ⋆⋅☆⋅⋆ ─╯\n\n"
                "-# ✦ Select a card before the 20 seconds end.\n"
                f"-# {OWNER_EMOTE} = already exist in the drop owner's Bag\n\n"
            )

            if moonveil_ticket_id:

                description += (
                    f"{MOONVEIL_EMOTE} **Moonveil Active**\n"
                    "-# All three cards are new to the drop owner.\n\n"
                )

            description += card_information

            embed = discord.Embed(
                description=description,
                color=CABINET_COLOR,
            )

            embed.set_image(
                url="attachment://cabinet_drop.png"
            )

            view = CardDropView(
                cards,
                interaction.user.id,
                interaction.channel_id,
            )

            message = await interaction.followup.send(
                content=(
                    f"**Oh {interaction.user.mention} is dropping! Attention!**"
                ),
                embed=embed,
                file=file,
                view=view,
                wait=True,
            )

            view.message = message

            if moonveil_ticket_id:

                try:

                    consumed = await asyncio.to_thread(
                        consume_moonveil_use,
                        interaction.user.id,
                        moonveil_ticket_id,
                    )

                except Exception:
                    logger.exception(
                        "Could not consume Moonveil after creating the drop."
                    )
                    consumed = False

                if not consumed:

                    view.stop()

                    try:
                        await message.delete()

                    except discord.HTTPException:
                        logger.exception(
                            "Could not delete a drop after Moonveil "
                            "consumption failed."
                        )

                    await interaction.followup.send(
                        embed=discord.Embed(
                            description=(
                                f"{MOONVEIL_EMOTE} Moonveil could not be "
                                "consumed. Your drop was cancelled. "
                                "Please try again."
                            ),
                            color=CABINET_COLOR,
                        ),
                        ephemeral=True,
                    )

                    return

        except RuntimeError as error:

            logger.warning(
                "Drop could not be created: %s",
                error,
            )

            await interaction.followup.send(
                embed=discord.Embed(
                    description=(
                        "The Cabinet doesn't have enough eligible cards "
                        "in your selected Vaults to create this drop.\n\n"
                        "If Moonveil is active, it may be because you "
                        "already own too many cards."
                    ),
                    color=CABINET_COLOR,
                ),
                ephemeral=True,
            )

        except Exception:

            logger.exception(
                "Unexpected error while creating a Cabinet drop."
            )

            await interaction.followup.send(
                "The Cabinet could not start this drop. Please try again.",
                ephemeral=True,
            )


# ============================================================
# SETUP
# ============================================================

async def setup(bot: commands.Bot):
    await bot.add_cog(
        Drop(bot)
    )
