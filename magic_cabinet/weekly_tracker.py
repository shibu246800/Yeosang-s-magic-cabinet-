
"""Magic Cabinet weekly challenge tracking and rewards."""

import asyncio
from datetime import datetime, timezone

from magic_cabinet.database import get_connection


# ============================================================
# DATABASE INITIALIZATION
# ============================================================

def initialize_tracker_database():
    """Create weekly tracking, notification and reward tables."""

    with get_connection() as connection:

        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS weekly_notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                task_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                sent INTEGER DEFAULT 0
            )
            """
        )

        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS weekly_delivery (
                user_id INTEGER PRIMARY KEY,
                guild_id INTEGER,
                channel_id INTEGER
            )
            """
        )

        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS weekly_pending_rewards (
                reward_id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                reward_type TEXT NOT NULL,
                amount INTEGER DEFAULT 0,
                task_id TEXT,
                claimed INTEGER DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """
        )


# ============================================================
# CHANNEL STORAGE
# ============================================================

def save_weekly_channel(
    user_id: int,
    guild_id: int,
    channel_id: int,
):
    """Save the channel where weekly notifications should be sent."""

    initialize_tracker_database()

    with get_connection() as connection:

        connection.execute(
            """
            INSERT INTO weekly_delivery (
                user_id,
                guild_id,
                channel_id
            )
            VALUES (?, ?, ?)

            ON CONFLICT(user_id)
            DO UPDATE SET
                guild_id = excluded.guild_id,
                channel_id = excluded.channel_id
            """,
            (
                user_id,
                guild_id,
                channel_id,
            ),
        )


# ============================================================
# WEEKLY CHALLENGE INITIALIZATION
# ============================================================

def ensure_weekly_challenge(user_id: int):
    """
    Ensure the player has an active weekly challenge.

    Uses the same initialization function as /weekly.
    The import is intentionally local to avoid circular imports.
    """

    from magic_cabinet.cogs.weekly import (
        get_or_create_weekly_challenge,
    )

    return get_or_create_weekly_challenge(user_id)


# ============================================================
# PROGRESS TRACKING
# ============================================================

def record_weekly_progress(
    user_id: int,
    task_id: str,
    amount: int = 1,
):
    """
    Record progress for a weekly challenge.

    Valid task IDs:
        drops
        daily
        earn

    Progress is capped at the challenge target.

    Completing a challenge creates:
        - A notification
        - A pending Glimmer reward

    Completing all three challenges creates:
        - One grand reward entry
    """

    if amount <= 0:
        return

    initialize_tracker_database()

    # --------------------------------------------------------
    # ENSURE WEEKLY CHALLENGE EXISTS
    # --------------------------------------------------------

    try:

        challenge = ensure_weekly_challenge(user_id)

    except Exception as error:

        print(
            f"[WEEKLY TRACKER] Challenge initialization error: {error}"
        )
        return

    if not challenge:
        return

    # --------------------------------------------------------
    # VALIDATE TASK
    # --------------------------------------------------------

    import json

    task_data = challenge["task_data"]

    if isinstance(task_data, str):
        task_data = json.loads(task_data)

    if task_id not in task_data:
        return

    task = task_data[task_id]

    target = int(task["target"])
    reward = int(task["reward"])

    # --------------------------------------------------------
    # UPDATE PROGRESS
    # --------------------------------------------------------

    with get_connection() as connection:

        row = connection.execute(
            """
            SELECT
                progress,
                completed
            FROM weekly_progress
            WHERE user_id = ?
            AND task_id = ?
            """,
            (
                user_id,
                task_id,
            ),
        ).fetchone()

        old_progress = (
            int(row["progress"])
            if row else 0
        )

        already_completed = (
            bool(row["completed"])
            if row else False
        )

        # Do not update completed challenges.
        if already_completed:
            return

        new_progress = min(
            old_progress + amount,
            target,
        )

        completed = int(
            new_progress >= target
        )

        # ----------------------------------------------------
        # SAVE PROGRESS
        # ----------------------------------------------------

        connection.execute(
            """
            INSERT INTO weekly_progress (
                user_id,
                task_id,
                progress,
                completed
            )
            VALUES (?, ?, ?, ?)

            ON CONFLICT(user_id, task_id)
            DO UPDATE SET
                progress = excluded.progress,
                completed = excluded.completed
            """,
            (
                user_id,
                task_id,
                new_progress,
                completed,
            ),
        )

        # ----------------------------------------------------
        # CHALLENGE COMPLETION
        # ----------------------------------------------------

        if completed:

            now = datetime.now(
                timezone.utc
            ).isoformat()

            # Notification.
            connection.execute(
                """
                INSERT INTO weekly_notifications (
                    user_id,
                    task_id,
                    created_at,
                    sent
                )
                VALUES (?, ?, ?, 0)
                """,
                (
                    user_id,
                    task_id,
                    now,
                ),
            )

            # Individual challenge reward.
            connection.execute(
                """
                INSERT INTO weekly_pending_rewards (
                    user_id,
                    reward_type,
                    amount,
                    task_id,
                    claimed,
                    created_at
                )
                VALUES (?, 'task_glimmers', ?, ?, 0, ?)
                """,
                (
                    user_id,
                    reward,
                    task_id,
                    now,
                ),
            )

            print(
                f"[WEEKLY] User {user_id} completed {task_id}."
            )

        # ----------------------------------------------------
        # CHECK GRAND REWARD
        # ----------------------------------------------------

        completed_rows = connection.execute(
            """
            SELECT COUNT(*) AS total
            FROM weekly_progress
            WHERE user_id = ?
            AND completed = 1
            """,
            (user_id,),
        ).fetchone()

        completed_count = int(
            completed_rows["total"]
        )

        if completed_count >= len(task_data):

            # Check whether the grand reward was already created.
            existing_reward = connection.execute(
                """
                SELECT reward_id
                FROM weekly_pending_rewards
                WHERE user_id = ?
                AND reward_type = 'grand_reward'
                LIMIT 1
                """,
                (user_id,),
            ).fetchone()

            # Also check the weekly challenge flag.
            challenge_status = connection.execute(
                """
                SELECT reward_claimed
                FROM weekly_challenges
                WHERE user_id = ?
                """,
                (user_id,),
            ).fetchone()

            if (
                existing_reward is None
                and challenge_status is not None
                and not challenge_status["reward_claimed"]
            ):

                now = datetime.now(
                    timezone.utc
                ).isoformat()

                connection.execute(
                    """
                    INSERT INTO weekly_pending_rewards (
                        user_id,
                        reward_type,
                        amount,
                        task_id,
                        claimed,
                        created_at
                    )
                    VALUES (?, 'grand_reward', 25000, NULL, 0, ?)
                    """,
                    (
                        user_id,
                        now,
                    ),
                )

                connection.execute(
                    """
                    UPDATE weekly_challenges
                    SET reward_claimed = 1
                    WHERE user_id = ?
                    """,
                    (user_id,),
                )

                print(
                    f"[WEEKLY] User {user_id} unlocked the grand reward."
                )


# ============================================================
# NOTIFICATION RETRIEVAL
# ============================================================

def get_pending_notifications():
    """Get unsent weekly notifications with their delivery channels."""

    initialize_tracker_database()

    with get_connection() as connection:

        rows = connection.execute(
            """
            SELECT
                n.id,
                n.user_id,
                n.task_id,
                n.created_at,
                d.guild_id,
                d.channel_id

            FROM weekly_notifications AS n

            LEFT JOIN weekly_delivery AS d
                ON n.user_id = d.user_id

            WHERE n.sent = 0
            AND d.channel_id IS NOT NULL

            ORDER BY n.id ASC
            """
        ).fetchall()

    return [dict(row) for row in rows]


# ============================================================
# MARK NOTIFICATION SENT
# ============================================================

def mark_notification_sent(
    notification_id: int,
):
    """Mark a notification as delivered."""

    initialize_tracker_database()

    with get_connection() as connection:

        connection.execute(
            """
            UPDATE weekly_notifications
            SET sent = 1
            WHERE id = ?
            """,
            (notification_id,),
        )


# ============================================================
# PENDING REWARD RETRIEVAL
# ============================================================

def get_pending_rewards(user_id: int):
    """Get all unclaimed weekly rewards for a player."""

    initialize_tracker_database()

    with get_connection() as connection:

        rows = connection.execute(
            """
            SELECT
                reward_id,
                user_id,
                reward_type,
                amount,
                task_id,
                claimed,
                created_at

            FROM weekly_pending_rewards

            WHERE user_id = ?
            AND claimed = 0

            ORDER BY reward_id ASC
            """,
            (user_id,),
        ).fetchall()

    return [dict(row) for row in rows]


# ============================================================
# MARK REWARDS CLAIMED
# ============================================================

def mark_rewards_claimed(
    user_id: int,
    reward_ids: list[int],
):
    """Mark only the specified rewards as claimed."""

    if not reward_ids:
        return

    initialize_tracker_database()

    placeholders = ",".join(
        "?" for _ in reward_ids
    )

    with get_connection() as connection:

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
                *reward_ids,
            ),
        )


# ============================================================
# SETUP HELPER
# ============================================================

def initialize_weekly_tracker():
    """Initialize the weekly tracker database."""

    initialize_tracker_database()
