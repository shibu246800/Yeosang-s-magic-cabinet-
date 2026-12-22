
import json
import random
from datetime import datetime, timezone, timedelta

from magic_cabinet.database import get_connection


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


def get_week_start():
    now = datetime.now(timezone.utc)
    monday = (now - timedelta(days=now.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return monday.isoformat()


def initialize_tracker_database():
    statements = [
        """
        CREATE TABLE IF NOT EXISTS weekly_notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            task_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            sent INTEGER NOT NULL DEFAULT 0
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS weekly_delivery (
            user_id INTEGER PRIMARY KEY,
            guild_id INTEGER NOT NULL,
            channel_id INTEGER NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS weekly_pending_rewards (
            reward_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            reward_type TEXT NOT NULL,
            amount INTEGER NOT NULL DEFAULT 0,
            task_id TEXT,
            claimed INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        )
        """,
    ]

    with get_connection() as conn:
        for statement in statements:
            conn.execute(statement)


def get_or_create_weekly_challenge(user_id):
    """Create this week's challenge once, including its 10,000 Glimmers."""

    week_start = get_week_start()

    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT week_started, task_data,
                   guaranteed_claimed, reward_claimed
            FROM weekly_challenges
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()

        if row and row["week_started"] == week_start:
            return {
                "week_started": row["week_started"],
                "task_data": row["task_data"],
                "guaranteed_claimed": row["guaranteed_claimed"],
                "reward_claimed": row["reward_claimed"],
            }

        task_json = json.dumps(WEEKLY_TASKS)

        conn.execute(
            """
            INSERT INTO weekly_challenges
                (user_id, week_started, task_data,
                 guaranteed_claimed, reward_claimed)
            VALUES (?, ?, ?, 0, 0)
            ON CONFLICT(user_id)
            DO UPDATE SET
                week_started = excluded.week_started,
                task_data = excluded.task_data,
                guaranteed_claimed = 0,
                reward_claimed = 0
            """,
            (user_id, week_start, task_json),
        )

        conn.execute(
            "DELETE FROM weekly_progress WHERE user_id = ?",
            (user_id,),
        )

        conn.execute(
            """
            INSERT INTO balances (user_id, glimmers)
            VALUES (?, 10000)
            ON CONFLICT(user_id)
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


def save_weekly_channel(user_id, guild_id, channel_id):
    initialize_tracker_database()

    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO weekly_delivery (user_id, guild_id, channel_id)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id)
            DO UPDATE SET
                guild_id = excluded.guild_id,
                channel_id = excluded.channel_id
            """,
            (user_id, guild_id, channel_id),
        )


def record_weekly_progress(user_id, task_id, amount=1):
    """Record one successful action toward a weekly challenge."""

    if task_id not in WEEKLY_TASKS or amount <= 0:
        return

    initialize_tracker_database()

    # Challenges are created even if /weekly has never been opened.
    challenge = get_or_create_weekly_challenge(user_id)

    task_data = challenge["task_data"]
    if isinstance(task_data, str):
        task_data = json.loads(task_data)

    if task_id not in task_data:
        return

    task = task_data[task_id]
    target = int(task.get("target", 1))
    now = datetime.now(timezone.utc).isoformat()

    with get_connection() as conn:
        progress_row = conn.execute(
            """
            SELECT progress, completed
            FROM weekly_progress
            WHERE user_id = ? AND task_id = ?
            """,
            (user_id, task_id),
        ).fetchone()

        if progress_row and progress_row["completed"]:
            return

        old_progress = (
            int(progress_row["progress"])
            if progress_row else 0
        )

        new_progress = min(old_progress + int(amount), target)
        completed = int(new_progress >= target)

        conn.execute(
            """
            INSERT INTO weekly_progress
                (user_id, task_id, progress, completed)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id, task_id)
            DO UPDATE SET
                progress = excluded.progress,
                completed = excluded.completed
            """,
            (user_id, task_id, new_progress, completed),
        )

        if completed and not (
            progress_row and progress_row["completed"]
        ):
            conn.execute(
                """
                INSERT INTO weekly_notifications
                    (user_id, task_id, created_at, sent)
                VALUES (?, ?, ?, 0)
                """,
                (user_id, task_id, now),
            )

            reward_amount = int(task.get("reward", 0))
            if reward_amount > 0:
                conn.execute(
                    """
                    INSERT INTO weekly_pending_rewards
                        (user_id, reward_type, amount,
                         task_id, claimed, created_at)
                    VALUES (?, 'task_glimmers', ?, ?, 0, ?)
                    """,
                    (user_id, reward_amount, task_id, now),
                )

        completed_count = conn.execute(
            """
            SELECT COUNT(*) AS total
            FROM weekly_progress
            WHERE user_id = ?
              AND completed = 1
              AND task_id IN ('drops', 'daily', 'earn')
            """,
            (user_id,),
        ).fetchone()["total"]

        if completed_count >= 3:
            already_exists = conn.execute(
                """
                SELECT reward_id
                FROM weekly_pending_rewards
                WHERE user_id = ?
                  AND reward_type IN ('grand_reward', 'weekly_grand')
                LIMIT 1
                """,
                (user_id,),
            ).fetchone()

            challenge_row = conn.execute(
                """
                SELECT reward_claimed
                FROM weekly_challenges
                WHERE user_id = ?
                """,
                (user_id,),
            ).fetchone()

            if not already_exists and challenge_row:
                if not challenge_row["reward_claimed"]:
                    conn.execute(
                        """
                        INSERT INTO weekly_pending_rewards
                            (user_id, reward_type, amount,
                             task_id, claimed, created_at)
                        VALUES (?, 'grand_reward', 25000, NULL, 0, ?)
                        """,
                        (user_id, now),
                    )

                    conn.execute(
                        """
                        UPDATE weekly_challenges
                        SET reward_claimed = 1
                        WHERE user_id = ?
                        """,
                        (user_id,),
                    )


def get_pending_notifications():
    initialize_tracker_database()

    with get_connection() as conn:
        return conn.execute(
            """
            SELECT
                n.id, n.user_id, n.task_id, n.created_at,
                d.guild_id, d.channel_id
            FROM weekly_notifications AS n
            JOIN weekly_delivery AS d
                ON d.user_id = n.user_id
            WHERE n.sent = 0
            ORDER BY n.id
            """
        ).fetchall()


def mark_notification_sent(notification_id):
    initialize_tracker_database()

    with get_connection() as conn:
        conn.execute(
            """
            UPDATE weekly_notifications
            SET sent = 1
            WHERE id = ?
            """,
            (notification_id,),
        )


def get_pending_rewards(user_id):
    initialize_tracker_database()

    with get_connection() as conn:
        return conn.execute(
            """
            SELECT reward_id, reward_type, amount, task_id
            FROM weekly_pending_rewards
            WHERE user_id = ? AND claimed = 0
            ORDER BY reward_id
            """,
            (user_id,),
        ).fetchall()
