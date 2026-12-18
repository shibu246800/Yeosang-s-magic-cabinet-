
"""Owner-only Event Settings for Yeosang's Magic Cabinet."""

import asyncio
import re
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import discord
from discord import app_commands
from discord.ext import commands, tasks

from magic_cabinet.database import get_connection


OWNER_ID = 986907099617452032
COLOR = discord.Color.from_str("#4E0017")
GOLD = 0xD9A441
MAX_EVENT_RATE = 5.0


def utc_now():
    return datetime.now(timezone.utc)


def to_db_time(value):
    return value.astimezone(timezone.utc).isoformat()


def parse_db_time(value):
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def make_event_id(name):
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return f"{slug[:35]}_{uuid4().hex[:6]}"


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
            SELECT * FROM events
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
            SELECT e.event_id, COALESCE(SUM(r.drop_rate), 0) AS total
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


def event_end(event):
    start = parse_db_time(event["start_at"])
    if start is None or event["duration_seconds"] is None:
        return None
    return start + timedelta(seconds=int(event["duration_seconds"]))


def event_is_expired(event):
    end = event_end(event)
    return end is not None and utc_now() >= end


def format_datetime(value):
    if not value:
        return "Not set"
    parsed = parse_db_time(value)
    return parsed.strftime("%d %b %Y, %H:%M UTC")


def event_embed(event_id=None):
    embed = discord.Embed(
        title="✦ Magic Cabinet · Event Settings",
        description=(
            "Manage special events, collection drop rates, "
            "schedules and manual activation."
        ),
        color=COLOR,
    )

    if event_id is None:
        events = get_events()
        active_count = sum(
            1 for event in events if event["status"] == "active"
        )
        embed.add_field(
            name="🌸 Event Overview",
            value=(
                f"**Total events:** {len(events)}\n"
                f"**Active events:** {active_count}\n"
                f"**Combined active event rate:** "
                f"{get_active_rate():.2f}% / 5%"
            ),
            inline=False,
        )
        embed.set_footer(
            text="Magic Cabinet • All schedule times use UTC+0"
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

    collection_lines = []
    for row in collections:
        collection_lines.append(
            f"• **{row['name']}** — "
            f"{float(row['drop_rate'] or 0):.2f}%"
        )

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
        value="\n".join(collection_lines) if collection_lines else "No collections assigned.",
        inline=False,
    )

    embed.add_field(
        name="✨ Drop Allocation",
        value=(
            f"**This event:** {total_rate:.2f}%\n"
            f"**All active events:** {get_active_rate():.2f}% / 5%"
        ),
        inline=False,
    )

    embed.set_footer(
        text="Collection rates are temporary event allocations."
    )
    return embed


def create_event_record(
    name,
    mode,
    start_at,
    duration_days,
):
    event_id = make_event_id(name)
    now = to_db_time(utc_now())

    start_value = (
        to_db_time(start_at)
        if start_at is not None
        else None
    )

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
            (
                status,
                to_db_time(utc_now()),
                to_db_time(utc_now()),
                event_id,
            ),
        )


def activate_event(event_id):
    event = get_event(event_id)
    if event is None:
        raise ValueError("Event not found.")

    if not event["approved"]:
        raise ValueError("Approve this event before activating it.")

    if event["manual_disabled"]:
        raise ValueError(
            "This event has a manual-disable override. "
            "Use Enable Event to clear it first."
        )

    event_rate = get_event_rate(event_id)
    other_active_rate = get_active_rate(event_id)

    if other_active_rate + event_rate > MAX_EVENT_RATE + 0.000001:
        raise ValueError(
            f"Activating this event would make the combined event "
            f"rate {other_active_rate + event_rate:.2f}%. "
            "The maximum is 5%."
        )

    now = to_db_time(utc_now())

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
            (now, now, event_id),
        )


def disable_event(event_id):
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
    start = parse_db_time(event["start_at"])

    # A manually disabled scheduled event stays disabled until
    # the owner explicitly enables it.
    if event["activation_mode"] == "scheduled":
        if start is None:
            raise ValueError("This event has no scheduled start.")
        if now < start:
            status = "scheduled"
        elif event_is_expired(event):
            raise ValueError("This event's scheduled duration has ended.")
        else:
            status = "active"
    else:
        status = "approved"

    if status == "active":
        event_rate = get_event_rate(event_id)
        other_active_rate = get_active_rate(event_id)
        if other_active_rate + event_rate > MAX_EVENT_RATE + 0.000001:
            raise ValueError(
                "Enabling this event would exceed the combined 5% limit."
            )

    with get_connection() as db:
        db.execute(
            """
            UPDATE events
            SET status = ?,
                manual_disabled = 0,
                updated_at = ?
            WHERE event_id = ?
            """,
            (status, to_db_time(now), event_id),
        )


def add_event_collections(event_id, collection_ids):
    event = get_event(event_id)
    if event is None:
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
                INSERT OR IGNORE INTO event_collections
                    (event_id, collection_id)
                VALUES (?, ?)
                """,
                (event_id, collection_id),
            )

            db.execute(
                """
                INSERT OR IGNORE INTO event_collection_rates
                    (event_id, collection_id, drop_rate)
                VALUES (?, ?, 0)
                """,
                (event_id, collection_id),
            )


def set_collection_rate(event_id, collection_id, new_rate):
    if new_rate < 0 or new_rate > MAX_EVENT_RATE:
        raise ValueError("A collection rate must be between 0% and 5%.")

    event = get_event(event_id)
    if event is None:
        raise ValueError("Event not found.")

    with get_connection() as db:
        association = db.execute(
            """
            SELECT 1 FROM event_collections
            WHERE event_id = ? AND collection_id = ?
            """,
            (event_id, collection_id),
        ).fetchone()

        if association is None:
            raise ValueError("That collection is not assigned to this event.")

        old = db.execute(
            """
            SELECT drop_rate FROM event_collection_rates
            WHERE event_id = ? AND collection_id = ?
            """,
            (event_id, collection_id),
        ).fetchone()

        old_rate = float(old["drop_rate"] or 0) if old else 0

        if event["status"] == "active":
            current_total = get_active_rate()
            if current_total - old_rate + new_rate > MAX_EVENT_RATE + 0.000001:
                raise ValueError(
                    "This change would exceed the combined active event "
                    "rate limit of 5%."
                )

        db.execute(
            """
            INSERT INTO event_collection_rates (
                event_id, collection_id, drop_rate
            )
            VALUES (?, ?, ?)
            ON CONFLICT(event_id, collection_id)
            DO UPDATE SET drop_rate = excluded.drop_rate
            """,
            (event_id, collection_id, new_rate),
        )


def scheduler_tick():
    """Activate approved scheduled events and expire ended events."""
    now = utc_now()

    with get_connection() as db:
        events = db.execute(
            """
            SELECT * FROM events
            WHERE status IN ('scheduled', 'active')
              AND approved = 1
            """
        ).fetchall()

    for event in events:
        event_id = event["event_id"]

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


# ── Discord interface ──────────────────────────────────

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
        placeholder="2026-12-20 00:00 (blank for manual)",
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
                "Only the Cabinet owner can manage events.",
                ephemeral=True,
            )
            return

        mode = self.mode.value.strip().lower()
        if mode not in {"scheduled", "manual"}:
            await interaction.response.send_message(
                "Mode must be `scheduled` or `manual`.",
                ephemeral=True,
            )
            return

        try:
            days = int(self.duration.value)
            if days <= 0 or days > 365:
                raise ValueError

            start_at = None
            if self.start.value.strip():
                start_at = datetime.strptime(
                    self.start.value.strip(),
                    "%Y-%m-%d %H:%M",
                ).replace(tzinfo=timezone.utc)

            if mode == "scheduled" and start_at is None:
                raise ValueError(
                    "Scheduled events need a start date and time."
                )

            if start_at is not None and start_at <= utc_now():
                raise ValueError(
                    "The scheduled start must be in the future. "
                    "Use manual mode for an immediate event."
                )

            if mode == "manual" and start_at is not None:
                raise ValueError(
                    "For manual mode, leave the start date blank."
                )

            event_id = create_event_record(
                self.name.value.strip(),
                mode,
                start_at,
                days,
            )

        except ValueError as error:
            message = str(error) or (
                "Check the date format and duration. "
                "Use YYYY-MM-DD HH:MM and a duration from 1 to 365 days."
            )
            await interaction.response.send_message(
                f"⚠️ {message}",
                ephemeral=True,
            )
            return
        except Exception:
            await interaction.response.send_message(
                "The event could not be saved. Check the bot logs.",
                ephemeral=True,
            )
            raise

        await interaction.response.send_message(
            embed=event_embed(event_id),
            view=EventSettingsView(event_id),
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
        try:
            value = float(self.rate.value.strip())
            set_collection_rate(
                self.event_id,
                self.collection_id,
                value,
            )
        except ValueError as error:
            await interaction.response.send_message(
                f"⚠️ {error}",
                ephemeral=True,
            )
            return

        await interaction.response.send_message(
            embed=event_embed(self.event_id),
            view=EventSettingsView(self.event_id),
            ephemeral=True,
        )


class EventPicker(discord.ui.Select):
    def __init__(self):
        events = get_events()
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
                    default=True,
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
            await interaction.response.defer()
            return

        await interaction.response.edit_message(
            embed=event_embed(self.values[0]),
            view=EventSettingsView(self.values[0]),
        )


class EventCollectionPicker(discord.ui.Select):
    def __init__(self, event_id):
        self.event_id = event_id
        collections = get_available_collections()
        assigned = {
            row["collection_id"]
            for row in get_event_collections(event_id)
        }

        options = [
            discord.SelectOption(
                label=row["name"][:100],
                value=row["collection_id"],
                description=row["collection_id"][:100],
                default=row["collection_id"] in assigned,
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
            placeholder="Select EVENT collections...",
            min_values=1,
            max_values=len(options),
            options=options,
        )

    async def callback(self, interaction: discord.Interaction):
        selected = [
            value for value in self.values
            if value != "none"
        ]

        add_event_collections(self.event_id, selected)

        await interaction.response.edit_message(
            content="🌸 Event collections saved.",
            embed=event_embed(self.event_id),
            view=EventSettingsView(self.event_id),
        )


class RateCollectionPicker(discord.ui.Select):
    def __init__(self, event_id):
        self.event_id = event_id
        collections = get_event_collections(event_id)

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

        rows = get_event_collections(self.event_id)
        selected = next(
            row for row in rows
            if row["collection_id"] == collection_id
        )

        await interaction.response.send_modal(
            RateModal(
                self.event_id,
                collection_id,
                selected["name"],
            )
        )


class EventSettingsView(discord.ui.View):
    def __init__(self, selected_event_id=None):
        super().__init__(timeout=300)
        self.selected_event_id = selected_event_id

        self.add_item(EventPicker())

        if selected_event_id:
            self.add_item(
                EventCollectionPicker(selected_event_id)
            )

    async def interaction_check(self, interaction):
        if interaction.user.id != OWNER_ID:
            await interaction.response.send_message(
                "🔒 Only the Cabinet owner can use these controls.",
                ephemeral=True,
            )
            return False
        return True

    @discord.ui.button(
        label="Create Event",
        emoji="✨",
        style=discord.ButtonStyle.primary,
        row=1,
    )
    async def create_event(self, interaction, button):
        await interaction.response.send_modal(CreateEventModal())

    @discord.ui.button(
        label="Approve",
        emoji="✅",
        style=discord.ButtonStyle.success,
        row=1,
    )
    async def approve(self, interaction, button):
        if not self.selected_event_id:
            await interaction.response.send_message(
                "Choose an event first.",
                ephemeral=True,
            )
            return

        try:
            approve_event(self.selected_event_id)
        except ValueError as error:
            await interaction.response.send_message(
                f"⚠️ {error}",
                ephemeral=True,
            )
            return

        await interaction.response.edit_message(
            embed=event_embed(self.selected_event_id),
            view=EventSettingsView(self.selected_event_id),
        )

    @discord.ui.button(
        label="Activate Now",
        emoji="▶️",
        style=discord.ButtonStyle.success,
        row=1,
    )
    async def activate(self, interaction, button):
        if not self.selected_event_id:
            await interaction.response.send_message(
                "Choose an event first.",
                ephemeral=True,
            )
            return

        try:
            activate_event(self.selected_event_id)
        except ValueError as error:
            await interaction.response.send_message(
                f"⚠️ {error}",
                ephemeral=True,
            )
            return

        await interaction.response.edit_message(
            embed=event_embed(self.selected_event_id),
            view=EventSettingsView(self.selected_event_id),
        )

    @discord.ui.button(
        label="Set Drop Rates",
        emoji="％",
        style=discord.ButtonStyle.primary,
        row=2,
    )
    async def rates(self, interaction, button):
        if not self.selected_event_id:
            await interaction.response.send_message(
                "Choose an event first.",
                ephemeral=True,
            )
            return

        await interaction.response.send_message(
            "Choose an assigned collection to edit its individual rate.",
            view=RatePickerView(self.selected_event_id),
            ephemeral=True,
        )

    @discord.ui.button(
        label="Enable Event",
        emoji="🔓",
        style=discord.ButtonStyle.success,
        row=2,
    )
    async def enable(self, interaction, button):
        if not self.selected_event_id:
            await interaction.response.send_message(
                "Choose an event first.",
                ephemeral=True,
            )
            return

        try:
            enable_event(self.selected_event_id)
        except ValueError as error:
            await interaction.response.send_message(
                f"⚠️ {error}",
                ephemeral=True,
            )
            return

        await interaction.response.edit_message(
            embed=event_embed(self.selected_event_id),
            view=EventSettingsView(self.selected_event_id),
        )

    @discord.ui.button(
        label="Disable",
        emoji="⛔",
        style=discord.ButtonStyle.danger,
        row=2,
    )
    async def disable(self, interaction, button):
        if not self.selected_event_id:
            await interaction.response.send_message(
                "Choose an event first.",
                ephemeral=True,
            )
            return

        disable_event(self.selected_event_id)

        await interaction.response.edit_message(
            embed=event_embed(self.selected_event_id),
            view=EventSettingsView(self.selected_event_id),
        )

    @discord.ui.button(
        label="Refresh",
        emoji="🔄",
        style=discord.ButtonStyle.secondary,
        row=2,
    )
    async def refresh(self, interaction, button):
        await interaction.response.edit_message(
            embed=event_embed(self.selected_event_id),
            view=EventSettingsView(self.selected_event_id),
        )


class RatePickerView(discord.ui.View):
    def __init__(self, event_id):
        super().__init__(timeout=180)
        self.add_item(RateCollectionPicker(event_id))


class Event(commands.Cog):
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
            import logging
            logging.getLogger(__name__).exception(
                "Event scheduler failed."
            )

    @event_scheduler.before_loop
    async def before_event_scheduler(self):
        await self.bot.wait_until_ready()

    event_group = app_commands.Group(
        name="event",
        description="Manage Magic Cabinet events.",
    )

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

        await interaction.response.send_message(
            embed=event_embed(),
            view=EventSettingsView(),
            ephemeral=True,
        )


async def setup(bot):
    await bot.add_cog(Event(bot))
