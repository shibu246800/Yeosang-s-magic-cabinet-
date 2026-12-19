
"""Owner-only Event Settings for Yeosang's Magic Cabinet."""

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import discord
from discord import app_commands
from discord.ext import commands, tasks

from magic_cabinet.database import get_connection


OWNER_ID = 986907099617452032
COLOR = discord.Color.from_str("#4E0017")
MAX_EVENT_RATE = 5.0

logger = logging.getLogger(__name__)


# =========================================================
# TIME HELPERS
# =========================================================

def utc_now():
    return datetime.now(timezone.utc)


def to_db_time(value):
    return value.astimezone(timezone.utc).isoformat()


def parse_db_time(value):
    if not value:
        return None

    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)

    return parsed.astimezone(timezone.utc)


def format_datetime(value):
    parsed = parse_db_time(value)

    if parsed is None:
        return "Not set"

    return parsed.strftime("%d %b %Y, %H:%M UTC")


def make_event_id(name):
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return f"{slug[:35]}_{uuid4().hex[:6]}"


def event_end(event):
    start = parse_db_time(event["start_at"])
    duration = event["duration_seconds"]

    if start is None or duration is None:
        return None

    return start + timedelta(seconds=int(duration))


def event_is_expired(event):
    end = event_end(event)
    return end is not None and utc_now() >= end


# =========================================================
# DATABASE HELPERS
# All functions in this section are synchronous.
# Call them through asyncio.to_thread() from Discord callbacks.
# =========================================================

def get_event(event_id):
    with get_connection() as db:
        return db.execute(
            "SELECT * FROM events WHERE event_id = ?",
            (event_id,),
        ).fetchone()


def get_events():
    with get_connection() as db:
        return db.execute(
            """
            SELECT *
            FROM events
            ORDER BY created_at DESC
            """
        ).fetchall()


def get_event_collections(event_id):
    with get_connection() as db:
        return db.execute(
            """
            SELECT
                ec.collection_id,
                c.name,
                ecr.drop_rate
            FROM event_collections ec
            JOIN collections c
                ON c.collection_id = ec.collection_id
            LEFT JOIN event_collection_rates ecr
                ON ecr.event_id = ec.event_id
               AND ecr.collection_id = ec.collection_id
            WHERE ec.event_id = ?
            ORDER BY c.name
            """,
            (event_id,),
        ).fetchall()


def get_available_collections():
    with get_connection() as db:
        return db.execute(
            """
            SELECT collection_id, name
            FROM collections
            WHERE vault = 'EVENT'
            ORDER BY name
            """
        ).fetchall()


def get_event_rate(event_id):
    with get_connection() as db:
        row = db.execute(
            """
            SELECT COALESCE(SUM(drop_rate), 0) AS total
            FROM event_collection_rates
            WHERE event_id = ?
            """,
            (event_id,),
        ).fetchone()

    return float(row["total"] or 0)


def get_active_rate(exclude_event_id=None):
    with get_connection() as db:
        rows = db.execute(
            """
            SELECT
                e.event_id,
                COALESCE(SUM(r.drop_rate), 0) AS total
            FROM events e
            LEFT JOIN event_collection_rates r
                ON r.event_id = e.event_id
            WHERE e.status = 'active'
              AND e.manual_disabled = 0
            GROUP BY e.event_id
            """
        ).fetchall()

    return sum(
        float(row["total"] or 0)
        for row in rows
        if row["event_id"] != exclude_event_id
    )


def create_event_record(name, mode, start_at, duration_days):
    event_id = make_event_id(name)
    now = to_db_time(utc_now())

    start_value = to_db_time(start_at) if start_at else None

    with get_connection() as db:
        db.execute(
            """
            INSERT INTO events (
                event_id,
                name,
                status,
                activation_mode,
                start_at,
                duration_seconds,
                approved,
                manual_disabled,
                manually_activated,
                created_at,
                updated_at
            )
            VALUES (?, ?, 'draft', ?, ?, ?, 0, 0, 0, ?, ?)
            """,
            (
                event_id,
                name,
                mode,
                start_value,
                duration_days * 86400,
                now,
                now,
            ),
        )

    return event_id


def approve_event(event_id):
    event = get_event(event_id)

    if event is None:
        raise ValueError("Event not found.")

    if event["activation_mode"] == "scheduled":
        if not event["start_at"] or not event["duration_seconds"]:
            raise ValueError(
                "A scheduled event needs a start date and duration."
            )

        status = "scheduled"
    else:
        status = "approved"

    now = to_db_time(utc_now())

    with get_connection() as db:
        db.execute(
            """
            UPDATE events
            SET approved = 1,
                status = ?,
                approved_at = ?,
                updated_at = ?
            WHERE event_id = ?
            """,
            (status, now, now, event_id),
        )


def activate_event(event_id):
    event = get_event(event_id)

    if event is None:
        raise ValueError("Event not found.")

    if not event["approved"]:
        raise ValueError("Approve this event before activating it.")

    if event["manual_disabled"]:
        raise ValueError(
            "This event is manually disabled. Use Enable Event first."
        )

    event_rate = get_event_rate(event_id)
    other_rate = get_active_rate(event_id)
    combined = other_rate + event_rate

    if combined > MAX_EVENT_RATE + 0.000001:
        raise ValueError(
            f"Combined event probability would be {combined:.2f}%. "
            "The maximum is 5%."
        )

    # Activate Now starts the duration from this moment,
    # regardless of the event's original activation mode.
    now = utc_now()
    now_value = to_db_time(now)

    with get_connection() as db:
        db.execute(
            """
            UPDATE events
            SET status = 'active',
                start_at = ?,
                manually_activated = 1,
                manual_disabled = 0,
                updated_at = ?
            WHERE event_id = ?
            """,
            (now_value, now_value, event_id),
        )


def disable_event(event_id):
    event = get_event(event_id)

    if event is None:
        raise ValueError("Event not found.")

    now = to_db_time(utc_now())

    with get_connection() as db:
        db.execute(
            """
            UPDATE events
            SET status = 'disabled',
                manual_disabled = 1,
                manually_activated = 0,
                updated_at = ?
            WHERE event_id = ?
            """,
            (now, event_id),
        )


def enable_event(event_id):
    event = get_event(event_id)

    if event is None:
        raise ValueError("Event not found.")

    if not event["approved"]:
        raise ValueError("Approve the event first.")

    now = utc_now()

    if event["activation_mode"] == "manual":
        status = "active"
        start_value = to_db_time(now)

    else:
        start = parse_db_time(event["start_at"])

        if start is None:
            raise ValueError("This event has no scheduled start.")

        if now < start:
            status = "scheduled"
            start_value = event["start_at"]

        elif event_is_expired(event):
            raise ValueError(
                "The scheduled duration has ended. "
                "Create a new event to run it again."
            )

        else:
            status = "active"
            start_value = event["start_at"]

    if status == "active":
        event_rate = get_event_rate(event_id)
        other_rate = get_active_rate(event_id)

        if other_rate + event_rate > MAX_EVENT_RATE + 0.000001:
            raise ValueError(
                "Enabling this event would exceed the combined 5% limit."
            )

    now_value = to_db_time(now)

    with get_connection() as db:
        db.execute(
            """
            UPDATE events
            SET status = ?,
                start_at = ?,
                manual_disabled = 0,
                updated_at = ?
            WHERE event_id = ?
            """,
            (status, start_value, now_value, event_id),
        )


def add_event_collections(event_id, collection_ids):
    if get_event(event_id) is None:
        raise ValueError("Event not found.")

    with get_connection() as db:
        for collection_id in collection_ids:
            row = db.execute(
                """
                SELECT collection_id
                FROM collections
                WHERE collection_id = ?
                  AND vault = 'EVENT'
                """,
                (collection_id,),
            ).fetchone()

            if row is None:
                continue

            db.execute(
                """
                INSERT OR IGNORE INTO event_collections (
                    event_id,
                    collection_id
                )
                VALUES (?, ?)
                """,
                (event_id, collection_id),
            )

            db.execute(
                """
                INSERT OR IGNORE INTO event_collection_rates (
                    event_id,
                    collection_id,
                    drop_rate
                )
                VALUES (?, ?, 0)
                """,
                (event_id, collection_id),
            )


def set_collection_rate(event_id, collection_id, new_rate):
    if not 0 <= new_rate <= MAX_EVENT_RATE:
        raise ValueError("A collection rate must be between 0% and 5%.")

    with get_connection() as db:
        event = db.execute(
            "SELECT * FROM events WHERE event_id = ?",
            (event_id,),
        ).fetchone()

        if event is None:
            raise ValueError("Event not found.")

        association = db.execute(
            """
            SELECT 1
            FROM event_collections
            WHERE event_id = ?
              AND collection_id = ?
            """,
            (event_id, collection_id),
        ).fetchone()

        if association is None:
            raise ValueError(
                "That collection is not assigned to this event."
            )

        old = db.execute(
            """
            SELECT drop_rate
            FROM event_collection_rates
            WHERE event_id = ?
              AND collection_id = ?
            """,
            (event_id, collection_id),
        ).fetchone()

        old_rate = float(old["drop_rate"] or 0) if old else 0

        if event["status"] == "active" and not event["manual_disabled"]:
            rows = db.execute(
                """
                SELECT
                    e.event_id,
                    COALESCE(SUM(r.drop_rate), 0) AS total
                FROM events e
                LEFT JOIN event_collection_rates r
                    ON r.event_id = e.event_id
                WHERE e.status = 'active'
                  AND e.manual_disabled = 0
                GROUP BY e.event_id
                """
            ).fetchall()

            current_total = sum(
                float(row["total"] or 0)
                for row in rows
            )

            if (
                current_total - old_rate + new_rate
                > MAX_EVENT_RATE + 0.000001
            ):
                raise ValueError(
                    "This change would exceed the combined active "
                    "event rate limit of 5%."
                )

        db.execute(
            """
            INSERT INTO event_collection_rates (
                event_id,
                collection_id,
                drop_rate
            )
            VALUES (?, ?, ?)
            ON CONFLICT(event_id, collection_id)
            DO UPDATE SET drop_rate = excluded.drop_rate
            """,
            (event_id, collection_id, new_rate),
        )


# =========================================================
# SCHEDULER
# =========================================================

def scheduler_tick():
    now = utc_now()

    with get_connection() as db:
        events = db.execute(
            """
            SELECT *
            FROM events
            WHERE status IN ('scheduled', 'active')
              AND approved = 1
            """
        ).fetchall()

    for event in events:
        event_id = event["event_id"]

        # Manual disable always overrides automatic scheduling.
        if event["manual_disabled"]:
            continue

        start = parse_db_time(event["start_at"])
        end = event_end(event)

        if start is None or end is None:
            continue

        if now >= end:
            with get_connection() as db:
                db.execute(
                    """
                    UPDATE events
                    SET status = 'expired',
                        updated_at = ?
                    WHERE event_id = ?
                      AND manual_disabled = 0
                    """,
                    (to_db_time(now), event_id),
                )
            continue

        if (
            event["status"] == "scheduled"
            and event["activation_mode"] == "scheduled"
            and now >= start
        ):
            event_rate = get_event_rate(event_id)
            other_rate = get_active_rate(event_id)

            if other_rate + event_rate <= MAX_EVENT_RATE + 0.000001:
                with get_connection() as db:
                    db.execute(
                        """
                        UPDATE events
                        SET status = 'active',
                            updated_at = ?
                        WHERE event_id = ?
                          AND status = 'scheduled'
                          AND manual_disabled = 0
                        """,
                        (to_db_time(now), event_id),
                    )


# =========================================================
# EMBEDS
# =========================================================

def event_embed(event_id=None):
    embed = discord.Embed(
        title="✦ Magic Cabinet · Event Settings",
        description=(
            "Manage special events, collection rates and schedules."
        ),
        color=COLOR,
    )

    if event_id is None:
        events = get_events()

        active_count = sum(
            1 for event in events
            if event["status"] == "active"
        )

        embed.add_field(
            name="🌸 Event Overview",
            value=(
                f"**Total events:** {len(events)}\n"
                f"**Active events:** {active_count}\n"
                f"**Combined event rate:** "
                f"{get_active_rate():.2f}% / 5%"
            ),
            inline=False,
        )

        embed.set_footer(
            text="Magic Cabinet • All schedule times use UTC"
        )
        return embed

    event = get_event(event_id)

    if event is None:
        return discord.Embed(
            title="Event not found",
            color=COLOR,
        )

    collections = get_event_collections(event_id)

    total_rate = sum(
        float(row["drop_rate"] or 0)
        for row in collections
    )

    end = event_end(event)

    collection_lines = [
        (
            f"• **{row['name']}** — "
            f"{float(row['drop_rate'] or 0):.2f}%"
        )
        for row in collections
    ]

    embed.title = f"🌸 {event['name']}"

    embed.description = (
        f"**Status:** `{event['status'].upper()}`\n"
        f"**Mode:** `{event['activation_mode'].upper()}`\n"
        f"**Approved:** {'Yes' if event['approved'] else 'No'}\n"
        f"**Manual override:** "
        f"{'Disabled' if event['manual_disabled'] else 'Not disabled'}"
    )

    embed.add_field(
        name="🕰️ Schedule · UTC",
        value=(
            f"**Start:** {format_datetime(event['start_at'])}\n"
            f"**Duration:** "
            f"{int(event['duration_seconds'] or 0) // 86400} days\n"
            f"**End:** "
            f"{end.strftime('%d %b %Y, %H:%M UTC') if end else 'Not set'}"
        ),
        inline=False,
    )

    embed.add_field(
        name=f"📚 Event Collections ({len(collections)})",
        value=(
            "\n".join(collection_lines)
            if collection_lines
            else "No collections assigned."
        ),
        inline=False,
    )

    embed.add_field(
        name="✨ Drop Allocation",
        value=(
            f"**This event:** {total_rate:.2f}%\n"
            f"**All active events:** "
            f"{get_active_rate():.2f}% / 5%"
        ),
        inline=False,
    )

    embed.set_footer(
        text="Collection rates are temporary event allocations."
    )

    return embed


# =========================================================
# ASYNC PANEL LOADER
# =========================================================

def load_panel(event_id=None):
    """Load database-backed panel information off the event loop."""

    embed = event_embed(event_id)
    events = get_events()

    collections = (
        get_available_collections()
        if event_id
        else []
    )

    assigned = (
        get_event_collections(event_id)
        if event_id
        else []
    )

    return embed, EventSettingsView(
        selected_event_id=event_id,
        events=events,
        available_collections=collections,
        assigned_collections=assigned,
    )


# =========================================================
# MODALS
# =========================================================

class CreateEventModal(discord.ui.Modal, title="Create Event"):

    name = discord.ui.TextInput(
        label="Event name",
        placeholder="Christmas 2026",
        max_length=80,
    )

    mode = discord.ui.TextInput(
        label="Activation mode",
        placeholder="scheduled or manual",
        default="scheduled",
        max_length=10,
    )

    start = discord.ui.TextInput(
        label="Start date/time (UTC)",
        placeholder="2026-12-20 00:00",
        required=False,
        max_length=20,
    )

    duration = discord.ui.TextInput(
        label="Duration in days",
        placeholder="5",
        max_length=5,
    )

    async def on_submit(self, interaction: discord.Interaction):
        if interaction.user.id != OWNER_ID:
            await interaction.response.send_message(
                "🔒 Only the Cabinet owner can manage events.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)

        try:
            mode = self.mode.value.strip().lower()

            if mode not in {"scheduled", "manual"}:
                raise ValueError(
                    "Mode must be scheduled or manual."
                )

            name = self.name.value.strip()

            if not name:
                raise ValueError("Enter an event name.")

            days = int(self.duration.value)

            if not 1 <= days <= 365:
                raise ValueError(
                    "Duration must be between 1 and 365 days."
                )

            start_at = None

            if self.start.value.strip():
                start_at = datetime.strptime(
                    self.start.value.strip(),
                    "%Y-%m-%d %H:%M",
                ).replace(tzinfo=timezone.utc)

            if mode == "scheduled":
                if start_at is None:
                    raise ValueError(
                        "Scheduled events need a start date and time."
                    )

                if start_at <= utc_now():
                    raise ValueError(
                        "The scheduled start must be in the future."
                    )

            elif start_at is not None:
                raise ValueError(
                    "For manual mode, leave the start date blank."
                )

            event_id = await asyncio.to_thread(
                create_event_record,
                name,
                mode,
                start_at,
                days,
            )

            embed, view = await asyncio.to_thread(
                load_panel,
                event_id,
            )

            await interaction.followup.send(
                embed=embed,
                view=view,
                ephemeral=True,
            )

        except ValueError as error:
            await interaction.followup.send(
                f"⚠️ {error}",
                ephemeral=True,
            )

        except Exception:
            logger.exception("Could not create event.")
            await interaction.followup.send(
                "⚠️ The event could not be saved. Check Render logs.",
                ephemeral=True,
            )


class RateModal(discord.ui.Modal, title="Set Collection Drop Rate"):

    rate = discord.ui.TextInput(
        label="Drop percentage (0 to 5)",
        placeholder="3",
        max_length=5,
    )

    def __init__(self, event_id, collection_id, collection_name):
        super().__init__()
        self.event_id = event_id
        self.collection_id = collection_id
        self.title = f"Rate · {collection_name[:35]}"

    async def on_submit(self, interaction: discord.Interaction):
        if interaction.user.id != OWNER_ID:
            await interaction.response.send_message(
                "🔒 Only the Cabinet owner can manage events.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)

        try:
            value = float(self.rate.value.strip())

            await asyncio.to_thread(
                set_collection_rate,
                self.event_id,
                self.collection_id,
                value,
            )

            embed, view = await asyncio.to_thread(
                load_panel,
                self.event_id,
            )

            await interaction.followup.send(
                embed=embed,
                view=view,
                ephemeral=True,
            )

        except ValueError as error:
            await interaction.followup.send(
                f"⚠️ {error}",
                ephemeral=True,
            )

        except Exception:
            logger.exception("Could not update collection rate.")
            await interaction.followup.send(
                "⚠️ Could not update the collection rate.",
                ephemeral=True,
            )


# =========================================================
# SELECT MENUS
# =========================================================

class EventPicker(discord.ui.Select):

    def __init__(self, events):
        options = [
            discord.SelectOption(
                label=event["name"][:100],
                value=event["event_id"],
                description=f"Status: {event['status']}"[:100],
            )
            for event in events[:25]
        ]

        if not options:
            options = [
                discord.SelectOption(
                    label="No events yet",
                    value="none",
                )
            ]

        super().__init__(
            placeholder="Choose an event...",
            min_values=1,
            max_values=1,
            options=options,
            row=0,
        )

    async def callback(self, interaction: discord.Interaction):
        if self.values[0] == "none":
            await interaction.response.send_message(
                "There are no events yet. Create one first.",
                ephemeral=True,
            )
            return

        await interaction.response.defer()

        try:
            embed, view = await asyncio.to_thread(
                load_panel,
                self.values[0],
            )

            await interaction.edit_original_response(
                embed=embed,
                view=view,
            )

        except Exception:
            logger.exception("Could not open selected event.")
            await interaction.followup.send(
                "⚠️ Could not load this event.",
                ephemeral=True,
            )


class EventCollectionPicker(discord.ui.Select):

    def __init__(self, event_id, collections, assigned):
        self.event_id = event_id

        assigned_ids = {
            row["collection_id"]
            for row in assigned
        }

        options = [
            discord.SelectOption(
                label=row["name"][:100],
                value=row["collection_id"],
                description=row["collection_id"][:100],
                default=row["collection_id"] in assigned_ids,
            )
            for row in collections[:25]
        ]

        if not options:
            options = [
                discord.SelectOption(
                    label="No EVENT collections found",
                    value="none",
                )
            ]

        super().__init__(
            placeholder="Add EVENT collections...",
            min_values=1,
            max_values=len(options),
            options=options,
            row=1,
        )

    async def callback(self, interaction: discord.Interaction):
        if self.values == ["none"]:
            await interaction.response.send_message(
                "No EVENT collections are available yet.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)

        try:
            await asyncio.to_thread(
                add_event_collections,
                self.event_id,
                self.values,
            )

            embed, view = await asyncio.to_thread(
                load_panel,
                self.event_id,
            )

            await interaction.followup.send(
                "🌸 Collections saved.",
                embed=embed,
                view=view,
                ephemeral=True,
            )

        except Exception:
            logger.exception("Could not assign event collections.")
            await interaction.followup.send(
                "⚠️ Could not save the event collections.",
                ephemeral=True,
            )


class RateCollectionPicker(discord.ui.Select):

    def __init__(self, event_id, collections):
        self.event_id = event_id

        options = [
            discord.SelectOption(
                label=row["name"][:100],
                value=row["collection_id"],
                description=(
                    f"Current rate: "
                    f"{float(row['drop_rate'] or 0):.2f}%"
                )[:100],
            )
            for row in collections[:25]
        ]

        if not options:
            options = [
                discord.SelectOption(
                    label="Assign collections first",
                    value="none",
                )
            ]

        super().__init__(
            placeholder="Choose a collection to edit its rate...",
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction):
        collection_id = self.values[0]

        if collection_id == "none":
            await interaction.response.send_message(
                "Assign EVENT collections first.",
                ephemeral=True,
            )
            return

        # The collection name is already stored in the select options.
        # No database query is needed before opening the modal.
        selected_option = next(
            (
                option for option in self.options
                if option.value == collection_id
            ),
            None,
        )

        collection_name = (
            selected_option.label
            if selected_option
            else collection_id
        )

        await interaction.response.send_modal(
            RateModal(
                self.event_id,
                collection_id,
                collection_name,
            )
        )


# =========================================================
# VIEWS
# =========================================================

class RatePickerView(discord.ui.View):

    def __init__(self, event_id, collections):
        super().__init__(timeout=180)
        self.add_item(
            RateCollectionPicker(event_id, collections)
        )


class EventSettingsView(discord.ui.View):

    def __init__(
        self,
        selected_event_id=None,
        events=None,
        available_collections=None,
        assigned_collections=None,
    ):
        super().__init__(timeout=300)

        self.selected_event_id = selected_event_id

        # These are passed in from load_panel().
        # View construction performs no database calls.
        events = events or []
        available_collections = available_collections or []
        assigned_collections = assigned_collections or []

        self.add_item(EventPicker(events))

        if selected_event_id:
            self.add_item(
                EventCollectionPicker(
                    selected_event_id,
                    available_collections,
                    assigned_collections,
                )
            )

    async def interaction_check(self, interaction):
        if interaction.user.id != OWNER_ID:
            await interaction.response.send_message(
                "🔒 Only the Cabinet owner can use these controls.",
                ephemeral=True,
            )
            return False

        return True

    async def refresh_panel(self, interaction):
        embed, view = await asyncio.to_thread(
            load_panel,
            self.selected_event_id,
        )

        await interaction.edit_original_response(
            embed=embed,
            view=view,
        )

    @discord.ui.button(
        label="Create Event",
        emoji="✨",
        style=discord.ButtonStyle.primary,
        row=2,
    )
    async def create_event(self, interaction, button):
        # A modal must be the immediate response.
        await interaction.response.send_modal(
            CreateEventModal()
        )

    @discord.ui.button(
        label="Approve",
        emoji="✅",
        style=discord.ButtonStyle.success,
        row=2,
    )
    async def approve(self, interaction, button):
        if not self.selected_event_id:
            await interaction.response.send_message(
                "Choose an event first.",
                ephemeral=True,
            )
            return

        await interaction.response.defer()

        try:
            await asyncio.to_thread(
                approve_event,
                self.selected_event_id,
            )
            await self.refresh_panel(interaction)

        except ValueError as error:
            await interaction.followup.send(
                f"⚠️ {error}",
                ephemeral=True,
            )

        except Exception:
            logger.exception("Could not approve event.")
            await interaction.followup.send(
                "⚠️ Could not approve this event.",
                ephemeral=True,
            )

    @discord.ui.button(
        label="Activate Now",
        emoji="▶️",
        style=discord.ButtonStyle.success,
        row=2,
    )
    async def activate(self, interaction, button):
        if not self.selected_event_id:
            await interaction.response.send_message(
                "Choose an event first.",
                ephemeral=True,
            )
            return

        await interaction.response.defer()

        try:
            await asyncio.to_thread(
                activate_event,
                self.selected_event_id,
            )
            await self.refresh_panel(interaction)

        except ValueError as error:
            await interaction.followup.send(
                f"⚠️ {error}",
                ephemeral=True,
            )

        except Exception:
            logger.exception("Could not activate event.")
            await interaction.followup.send(
                "⚠️ Could not activate this event.",
                ephemeral=True,
            )

    @discord.ui.button(
        label="Set Drop Rates",
        emoji="📊",
        style=discord.ButtonStyle.primary,
        row=3,
    )
    async def rates(self, interaction, button):
        if not self.selected_event_id:
            await interaction.response.send_message(
                "Choose an event first.",
                ephemeral=True,
            )
            return

        # Acknowledge immediately; database reads happen in a thread.
        await interaction.response.defer(ephemeral=True)

        try:
            collections = await asyncio.to_thread(
                get_event_collections,
                self.selected_event_id,
            )

            view = RatePickerView(
                self.selected_event_id,
                collections,
            )

            await interaction.followup.send(
                "Choose an assigned collection to edit its rate.",
                view=view,
                ephemeral=True,
            )

        except Exception:
            logger.exception("Could not open rate picker.")
            await interaction.followup.send(
                "⚠️ Could not load collection rates.",
                ephemeral=True,
            )

    @discord.ui.button(
        label="Enable Event",
        emoji="🔓",
        style=discord.ButtonStyle.success,
        row=3,
    )
    async def enable(self, interaction, button):
        if not self.selected_event_id:
            await interaction.response.send_message(
                "Choose an event first.",
                ephemeral=True,
            )
            return

        await interaction.response.defer()

        try:
            await asyncio.to_thread(
                enable_event,
                self.selected_event_id,
            )
            await self.refresh_panel(interaction)

        except ValueError as error:
            await interaction.followup.send(
                f"⚠️ {error}",
                ephemeral=True,
            )

        except Exception:
            logger.exception("Could not enable event.")
            await interaction.followup.send(
                "⚠️ Could not enable this event.",
                ephemeral=True,
            )

    @discord.ui.button(
        label="Disable",
        emoji="⛔",
        style=discord.ButtonStyle.danger,
        row=3,
    )
    async def disable(self, interaction, button):
        if not self.selected_event_id:
            await interaction.response.send_message(
                "Choose an event first.",
                ephemeral=True,
            )
            return

        await interaction.response.defer()

        try:
            await asyncio.to_thread(
                disable_event,
                self.selected_event_id,
            )
            await self.refresh_panel(interaction)

        except ValueError as error:
            await interaction.followup.send(
                f"⚠️ {error}",
                ephemeral=True,
            )

        except Exception:
            logger.exception("Could not disable event.")
            await interaction.followup.send(
                "⚠️ Could not disable this event.",
                ephemeral=True,
            )

    @discord.ui.button(
        label="Refresh",
        emoji="🔄",
        style=discord.ButtonStyle.secondary,
        row=3,
    )
    async def refresh(self, interaction, button):
        await interaction.response.defer()

        try:
            await self.refresh_panel(interaction)

        except Exception:
            logger.exception("Could not refresh event panel.")
            await interaction.followup.send(
                "⚠️ Could not refresh the panel.",
                ephemeral=True,
            )


# =========================================================
# COG AND SLASH COMMAND
# =========================================================

class Event(commands.Cog):

    event_group = app_commands.Group(
        name="event",
        description="Manage Magic Cabinet events.",
    )

    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        self.event_scheduler.start()

    async def cog_unload(self):
        self.event_scheduler.cancel()

    @tasks.loop(seconds=30)
    async def event_scheduler(self):
        try:
            await asyncio.to_thread(scheduler_tick)

        except Exception:
            logger.exception("Event scheduler failed.")

    @event_scheduler.before_loop
    async def before_event_scheduler(self):
        await self.bot.wait_until_ready()

    @event_group.command(
        name="settings",
        description="Open the Magic Cabinet event settings panel.",
    )
    async def settings(self, interaction: discord.Interaction):
        if interaction.user.id != OWNER_ID:
            await interaction.response.send_message(
                "🔒 Only the Magic Cabinet owner can manage events.",
                ephemeral=True,
            )
            return

        # Acknowledge the slash command immediately.
        await interaction.response.defer(ephemeral=True)

        try:
            embed, view = await asyncio.to_thread(
                load_panel,
                None,
            )

            await interaction.followup.send(
                embed=embed,
                view=view,
                ephemeral=True,
            )

        except Exception:
            logger.exception(
                "Could not open event settings panel."
            )

            await interaction.followup.send(
                "⚠️ The event settings panel could not be loaded. "
                "Please check Render logs.",
                ephemeral=True,
            )


async def setup(bot):
    await bot.add_cog(Event(bot))
