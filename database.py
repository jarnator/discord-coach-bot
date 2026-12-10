"""SQLite-opslaglaag voor profielen, calorielogs en de dagelijkse 23:59 check."""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from calculations import (
    CALORIE_MARGIN,
    DAILY_XP_REWARD,
    calculate_level,
    is_within_goal_margin,
)


def get_default_db_path() -> Path:
    """Leest DB_PATH uit de omgeving met standaardwaarde 'coach_bot.db'."""
    raw = os.getenv("DB_PATH", "").strip()
    return Path(raw) if raw else Path("coach_bot.db")


DEFAULT_DB_PATH = get_default_db_path()


class Database:
    """Beheert alle SQLite-operaties voor de Discord Calorie Coach Bot."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else get_default_db_path()
        self._ensure_parent_dir()

    def _ensure_parent_dir(self) -> None:
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self._ensure_parent_dir()
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_db(self) -> None:
        """Maakt de benodigde tabellen en indexen aan als ze nog niet bestaan."""
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    gender TEXT NOT NULL,
                    age INTEGER NOT NULL,
                    height_cm REAL NOT NULL,
                    weight_kg REAL NOT NULL,
                    activity_level TEXT NOT NULL,
                    goal TEXT NOT NULL,
                    calorie_goal INTEGER NOT NULL,
                    xp INTEGER NOT NULL DEFAULT 0,
                    level INTEGER NOT NULL DEFAULT 1,
                    streak INTEGER NOT NULL DEFAULT 0,
                    last_checked_date TEXT,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS calorie_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    log_date TEXT NOT NULL,
                    kcal INTEGER NOT NULL,
                    description TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_calorie_logs_user_date
                ON calorie_logs (user_id, log_date)
                """
            )

    def upsert_user_profile(
        self,
        user_id: int,
        gender: str,
        age: int,
        height_cm: float,
        weight_kg: float,
        activity_level: str,
        goal: str,
        calorie_goal: int,
    ) -> None:
        """Slaat een nieuw profiel op of werkt het bij zonder XP, level of streak te wissen."""
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO users (
                    user_id,
                    gender,
                    age,
                    height_cm,
                    weight_kg,
                    activity_level,
                    goal,
                    calorie_goal,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    gender = excluded.gender,
                    age = excluded.age,
                    height_cm = excluded.height_cm,
                    weight_kg = excluded.weight_kg,
                    activity_level = excluded.activity_level,
                    goal = excluded.goal,
                    calorie_goal = excluded.calorie_goal,
                    updated_at = excluded.updated_at
                """,
                (
                    user_id,
                    gender,
                    age,
                    height_cm,
                    weight_kg,
                    activity_level,
                    goal,
                    calorie_goal,
                    now_iso,
                ),
            )

    def get_user(self, user_id: int) -> dict[str, Any] | None:
        """Haalt de profiel- en voortgangsgegevens van een gebruiker op."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        return dict(row) if row is not None else None

    def add_calorie_log(
        self,
        user_id: int,
        log_date: str,
        kcal: int,
        description: str,
    ) -> int:
        """Voegt een maaltijdlog toe en geeft het bijgewerkte dagtotaal terug."""
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO calorie_logs (user_id, log_date, kcal, description, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (user_id, log_date, kcal, description, now_iso),
            )
            row = conn.execute(
                """
                SELECT COALESCE(SUM(kcal), 0) AS total_kcal
                FROM calorie_logs
                WHERE user_id = ? AND log_date = ?
                """,
                (user_id, log_date),
            ).fetchone()
        return int(row["total_kcal"]) if row is not None else 0

    def get_daily_summary(self, user_id: int, log_date: str) -> tuple[int, int]:
        """Geeft (dagtotaal_kcal, aantal_logs) terug voor de opgegeven datum."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(kcal), 0) AS total_kcal, COUNT(*) AS entry_count
                FROM calorie_logs
                WHERE user_id = ? AND log_date = ?
                """,
                (user_id, log_date),
            ).fetchone()
        if row is None:
            return (0, 0)
        return (int(row["total_kcal"]), int(row["entry_count"]))

    def get_recent_logs(
        self,
        user_id: int,
        log_date: str,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        """Haalt de meest recente calorielogs van de gebruiker op voor een datum."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, kcal, description, created_at
                FROM calorie_logs
                WHERE user_id = ? AND log_date = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (user_id, log_date, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def evaluate_daily_check(self, target_date: str) -> list[dict[str, Any]]:
        """Voert de dagelijkse 23:59 check uit voor alle nog niet gecontroleerde gebruikers."""
        results: list[dict[str, Any]] = []
        with self._connect() as conn:
            users = conn.execute(
                """
                SELECT user_id, calorie_goal, xp, level, streak
                FROM users
                WHERE last_checked_date IS NULL OR last_checked_date != ?
                """,
                (target_date,),
            ).fetchall()

            for user in users:
                user_id = int(user["user_id"])
                calorie_goal = int(user["calorie_goal"])
                current_xp = int(user["xp"])
                current_level = int(user["level"])
                current_streak = int(user["streak"])

                summary = conn.execute(
                    """
                    SELECT COALESCE(SUM(kcal), 0) AS total_kcal, COUNT(*) AS entry_count
                    FROM calorie_logs
                    WHERE user_id = ? AND log_date = ?
                    """,
                    (user_id, target_date),
                ).fetchone()
                total_kcal = int(summary["total_kcal"]) if summary is not None else 0
                entry_count = int(summary["entry_count"]) if summary is not None else 0

                if entry_count > 0 and is_within_goal_margin(
                    total_kcal, calorie_goal, CALORIE_MARGIN
                ):
                    new_xp = current_xp + DAILY_XP_REWARD
                    new_streak = current_streak + 1
                    new_level = calculate_level(new_xp)
                    leveled_up = new_level > current_level

                    conn.execute(
                        """
                        UPDATE users
                        SET xp = ?, level = ?, streak = ?, last_checked_date = ?
                        WHERE user_id = ?
                        """,
                        (new_xp, new_level, new_streak, target_date, user_id),
                    )
                    results.append(
                        {
                            "user_id": user_id,
                            "status": "success",
                            "total_kcal": total_kcal,
                            "calorie_goal": calorie_goal,
                            "xp_gained": DAILY_XP_REWARD,
                            "new_xp": new_xp,
                            "old_level": current_level,
                            "new_level": new_level,
                            "leveled_up": leveled_up,
                            "new_streak": new_streak,
                        }
                    )
                else:
                    conn.execute(
                        """
                        UPDATE users
                        SET streak = 0, last_checked_date = ?
                        WHERE user_id = ?
                        """,
                        (target_date, user_id),
                    )
                    results.append(
                        {
                            "user_id": user_id,
                            "status": "missed",
                            "total_kcal": total_kcal,
                            "calorie_goal": calorie_goal,
                            "xp_gained": 0,
                            "new_xp": current_xp,
                            "old_level": current_level,
                            "new_level": current_level,
                            "leveled_up": False,
                            "new_streak": 0,
                        }
                    )

        return results
