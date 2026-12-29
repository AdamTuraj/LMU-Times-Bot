# MIT License
#
# Copyright (c) 2026 Adam Turaj
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

import logging
from pathlib import Path
from typing import Any, Optional

import aiosqlite

logger = logging.getLogger(__name__)


class DatabaseError(Exception):
    """Custom exception for database-related errors."""
    pass


class Database:
    """Async SQLite database handler for the Discord bot."""

    def __init__(self, db_path: str) -> None:
        self._conn: Optional[aiosqlite.Connection] = None
        self._db_path = db_path

    @property
    def is_connected(self) -> bool:
        return self._conn is not None

    async def init(self) -> None:
        """Initialize database connection and create tables if needed."""
        try:
            logger.info("Initializing database connection to '%s'", self._db_path)
            self._conn = await aiosqlite.connect(self._db_path)
            await self._create_tables()
            logger.info("Database initialized successfully")
        except aiosqlite.Error as e:
            logger.error("Failed to initialize database: %s", e)
            raise DatabaseError(f"Failed to initialize database: {e}") from e

    async def _create_tables(self) -> None:
        """Create database tables if they don't exist."""
        if not self._conn:
            raise DatabaseError("Database connection not established")

        try:
            await self._conn.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    user_name TEXT NOT NULL,
                    token TEXT NOT NULL UNIQUE
                )
            """)

            await self._conn.execute("""
                CREATE TABLE IF NOT EXISTS leaderboards (
                    track TEXT PRIMARY KEY NOT NULL,
                    discord_channel INTEGER NOT NULL,
                    weather TEXT NOT NULL,
                    classes INTEGER DEFAULT 1,
                    show_technical BOOLEAN DEFAULT 0,
                    tod INTEGER DEFAULT 0,
                    fixed_setup BOOLEAN DEFAULT 0
                )
            """)

            await self._conn.execute("""
                CREATE TABLE IF NOT EXISTS lap_times (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    track TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    driver_name TEXT NOT NULL,
                    car TEXT NOT NULL,
                    class TEXT NOT NULL,
                    lap_time REAL,
                    sector1 REAL,
                    sector2 REAL,
                    FOREIGN KEY (track) REFERENCES leaderboards(track)
                )
            """)

            await self._conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_lap_times_track_user_class_lookup
                ON lap_times(track, user_id, class)
            """)
            try:
                await self._conn.execute("""
                    CREATE UNIQUE INDEX IF NOT EXISTS uq_lap_times_track_user_class
                    ON lap_times(track, user_id, class)
                """)
            except aiosqlite.IntegrityError:
                logger.warning(
                    "Could not create unique lap_times(track, user_id, class) index. "
                    "Run scripts/migrate_lap_times_per_class.py to merge duplicate rows."
                )

            await self._conn.execute("""
                CREATE TABLE IF NOT EXISTS blacklist (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL UNIQUE,
                    reason TEXT,
                    blacklisted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            await self._conn.execute("""
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY NOT NULL,
                    value TEXT NOT NULL
                )
            """)

            for table in ("lap_times", "all_time_laps"):
                async with self._conn.execute(f"PRAGMA table_info({table})") as cursor:
                    columns = {row[1] for row in await cursor.fetchall()}
                if columns:
                    for name in ("weather_wetness", "air_temperature"):
                        if name not in columns:
                            try:
                                await self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} REAL")
                            except aiosqlite.OperationalError as e:
                                if "duplicate column name" not in str(e).lower():
                                    raise
                    if table == "all_time_laps" and "configured_weather" not in columns:
                        try:
                            await self._conn.execute("ALTER TABLE all_time_laps ADD COLUMN configured_weather TEXT")
                        except aiosqlite.OperationalError as e:
                            if "duplicate column name" not in str(e).lower():
                                raise
            sql_dir = Path(__file__).resolve().parents[2] / "sql"
            history_sql = (sql_dir / "lap_history.sql").read_text(encoding="utf-8")
            await self._conn.executescript(history_sql)
            simgrid_sql = (sql_dir / "simgrid_schema.sql").read_text(encoding="utf-8")
            await self._conn.executescript(simgrid_sql)
            async with self._conn.execute("PRAGMA table_info(simgrid_entrants)") as cursor:
                entrant_columns = {row[1] for row in await cursor.fetchall()}
            for name, definition in (("championship_class_id", "INTEGER"), ("championship_class_name", "TEXT")):
                if name not in entrant_columns:
                    try:
                        await self._conn.execute(f"ALTER TABLE simgrid_entrants ADD COLUMN {name} {definition}")
                    except aiosqlite.OperationalError as error:
                        if "duplicate column name" not in str(error).lower():
                            raise
            async with self._conn.execute("PRAGMA table_info(manual_event_settings)") as cursor:
                manual_columns = {row[1] for row in await cursor.fetchall()}
            if "timezone_name" not in manual_columns:
                await self._conn.execute("ALTER TABLE manual_event_settings ADD COLUMN timezone_name TEXT NOT NULL DEFAULT 'UTC'")
            async with self._conn.execute("PRAGMA table_info(simgrid_events)") as cursor:
                event_columns = {row[1] for row in await cursor.fetchall()}
            if "weather_ready" not in event_columns:
                try:
                    await self._conn.execute("ALTER TABLE simgrid_events ADD COLUMN weather_ready INTEGER NOT NULL DEFAULT 0")
                except aiosqlite.OperationalError as e:
                    if "duplicate column name" not in str(e).lower():
                        raise
            for name, definition in (("enabled", "INTEGER NOT NULL DEFAULT 0"), ("announcement_race_id", "INTEGER")):
                if name not in event_columns:
                    try:
                        await self._conn.execute(f"ALTER TABLE simgrid_events ADD COLUMN {name} {definition}")
                        if name == "enabled":
                            await self._conn.execute("UPDATE simgrid_events SET enabled=weather_ready")
                        else:
                            await self._conn.execute("UPDATE simgrid_events SET announcement_race_id=active_race_id WHERE announcement_message IS NOT NULL")
                    except aiosqlite.OperationalError as e:
                        if "duplicate column name" not in str(e).lower():
                            raise
            await self._conn.commit()
            async with self._conn.execute("PRAGMA index_list(simgrid_events)") as cursor:
                indexes = await cursor.fetchall()
            legacy_unique = False
            for index in indexes:
                if index[2]:
                    async with self._conn.execute('PRAGMA index_info("' + index[1].replace('"', '""') + '")') as cursor:
                        columns = [row[2] for row in await cursor.fetchall()]
                    legacy_unique |= columns == ["command_channel"]
            if legacy_unique:
                await self._conn.executescript((sql_dir / "event_channel_migration.sql").read_text(encoding="utf-8"))
            await self._conn.executescript((sql_dir / "event_channel_rules.sql").read_text(encoding="utf-8"))
            logger.debug("Database schema initialized")
        except aiosqlite.Error as e:
            logger.error("Failed to create database tables: %s", e)
            raise DatabaseError(f"Failed to create database tables: {e}") from e

    # ==================== Admin Controls ====================

    async def add_leaderboard(
        self,
        track: str,
        discord_channel: int,
        weather: dict[str, Any],
        classes: list[int],
        show_technical: bool = False,
        tod: int = 0,
        fixed_setup: bool = False
    ) -> None:
        """Add or update a leaderboard entry."""
        if not self._conn:
            raise DatabaseError("Database connection not established")

        try:
            logger.info("Adding leaderboard for track '%s'", track)
            await self._conn.execute(
                """
                INSERT INTO leaderboards (track, discord_channel, weather, classes, show_technical, tod, fixed_setup) 
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(track) DO UPDATE SET 
                    discord_channel = excluded.discord_channel,
                    weather = excluded.weather,
                    classes = excluded.classes,
                    show_technical = excluded.show_technical,
                    tod = excluded.tod,
                    fixed_setup = excluded.fixed_setup
                """,
                (track, discord_channel, str(weather), str(classes), show_technical, tod, fixed_setup)
            )
            await self._conn.commit()
            logger.info("Leaderboard for track '%s' saved successfully", track)
        except aiosqlite.Error as e:
            logger.error("Error saving leaderboard for track '%s': %s", track, e)
            raise DatabaseError(f"Error saving leaderboard: {e}") from e

    async def remove_leaderboard(self, track: str) -> bool:
        """Remove a leaderboard and all associated lap times."""
        if not self._conn:
            raise DatabaseError("Database connection not established")

        try:
            logger.info("Removing leaderboard for track '%s'", track)

            await self._conn.execute(
                "DELETE FROM lap_times WHERE track = ?", (track,)
            )
            cursor = await self._conn.execute(
                "DELETE FROM leaderboards WHERE track = ?", (track,)
            )
            await self._conn.commit()

            if cursor.rowcount > 0:
                logger.info("Leaderboard for track '%s' removed successfully", track)
                return True
            else:
                logger.warning("No leaderboard found to remove for track '%s'", track)
                return False
        except aiosqlite.Error as e:
            logger.error("Error removing leaderboard for track '%s': %s", track, e)
            raise DatabaseError(f"Error removing leaderboard: {e}") from e

    async def get_all_leaderboards(self) -> list[tuple[Any, ...]]:
        """Retrieve all leaderboard entries."""
        if not self._conn:
            raise DatabaseError("Database connection not established")

        try:
            logger.debug("Fetching all leaderboards")
            async with self._conn.execute("SELECT * FROM leaderboards") as cursor:
                results = await cursor.fetchall()
                logger.debug("Found %d leaderboards", len(results))
                return results
        except aiosqlite.Error as e:
            logger.error("Error fetching all leaderboards: %s", e)
            raise DatabaseError(f"Error fetching leaderboards: {e}") from e

    async def blacklist_user(self, user_id: str, reason: Optional[str] = None) -> bool:
        """Add a user to the blacklist."""
        if not self._conn:
            raise DatabaseError("Database connection not established")

        try:
            logger.info("Blacklisting user '%s' with reason: %s", user_id, reason)
            await self._conn.execute(
                """
                INSERT INTO blacklist (user_id, reason) VALUES (?, ?)
                ON CONFLICT(user_id) DO UPDATE SET reason = excluded.reason
                """,
                (user_id, reason)
            )
            await self._conn.commit()
            logger.info("User '%s' blacklisted successfully", user_id)
            return True
        except aiosqlite.Error as e:
            logger.error("Error blacklisting user '%s': %s", user_id, e)
            raise DatabaseError(f"Error blacklisting user: {e}") from e

    async def unblacklist_user(self, user_id: str) -> bool:
        """Remove a user from the blacklist."""
        if not self._conn:
            raise DatabaseError("Database connection not established")

        try:
            logger.info("Removing user '%s' from blacklist", user_id)
            cursor = await self._conn.execute(
                "DELETE FROM blacklist WHERE user_id = ?", (user_id,)
            )
            await self._conn.commit()

            if cursor.rowcount > 0:
                logger.info("User '%s' removed from blacklist", user_id)
                return True
            else:
                logger.warning("User '%s' was not in the blacklist", user_id)
                return False
        except aiosqlite.Error as e:
            logger.error("Error removing user '%s' from blacklist: %s", user_id, e)
            raise DatabaseError(f"Error removing from blacklist: {e}") from e

    async def is_blacklisted(self, user_id: str) -> bool:
        """Check if a user is blacklisted."""
        if not self._conn:
            raise DatabaseError("Database connection not established")

        try:
            async with self._conn.execute(
                "SELECT 1 FROM blacklist WHERE user_id = ?", (user_id,)
            ) as cursor:
                result = await cursor.fetchone()
                return result is not None
        except aiosqlite.Error as e:
            logger.error("Error checking blacklist status: %s", e)
            raise DatabaseError(f"Error checking blacklist: {e}") from e

    async def clear_lap_times(self, track: str) -> int:
        """Clear all lap times for a specific track."""
        if not self._conn:
            raise DatabaseError("Database connection not established")

        try:
            logger.info("Clearing lap times for track '%s'", track)
            cursor = await self._conn.execute(
                "DELETE FROM lap_times WHERE track = ?", (track,)
            )
            await self._conn.commit()
            logger.info("Cleared %d lap times for track '%s'", cursor.rowcount, track)
            return cursor.rowcount
        except aiosqlite.Error as e:
            logger.error("Error clearing lap times for track '%s': %s", track, e)
            raise DatabaseError(f"Error clearing lap times: {e}") from e
        
    # ==================== Settings ====================
    async def get_event_admin_roles(self) -> list[int]:
        """Retrieve the event administrator role ID."""
        if not self._conn:
            raise DatabaseError("Database connection not established")

        try:
            logger.debug("Fetching event administrator role ID")
            async with self._conn.execute(
                "SELECT value FROM settings WHERE key = 'event_admin_roles'"
            ) as cursor:
                result = await cursor.fetchall()
                if result:
                    role_ids = [int(row[0]) for row in result]
                    logger.debug("Found event administrator role IDs: %s", role_ids)
                    return role_ids
                else:
                    logger.debug("No event administrator role ID set")
                    return []
        except aiosqlite.Error as e:
            logger.error("Error fetching event administrator role ID: %s", e)
            raise DatabaseError(f"Error fetching settings: {e}") from e

    async def add_event_admin_role(self, role_id: int) -> None:
        """Add an event administrator role ID."""
        if not self._conn:
            raise DatabaseError("Database connection not established")

        try:
            logger.debug("Adding event administrator role ID %s", role_id)
            await self._conn.execute(
                "INSERT INTO settings (key, value) VALUES ('event_admin_roles', ?)",
                (str(role_id),)
            )
            await self._conn.commit()
            logger.debug("Event administrator role ID set to %s", role_id)
        except aiosqlite.Error as e:
            logger.error("Error setting event administrator role ID: %s", e)
            raise DatabaseError(f"Error setting settings: {e}") from e
        
    async def remove_event_admin_role(self, role_id: int) -> bool:
        """Remove an event administrator role ID."""
        if not self._conn:
            raise DatabaseError("Database connection not established")

        try:
            logger.debug("Removing event administrator role ID %s", role_id)
            cursor = await self._conn.execute(
                "DELETE FROM settings WHERE key = 'event_admin_roles' AND value = ?",
                (str(role_id),)
            )
            await self._conn.commit()

            if cursor.rowcount > 0:
                logger.debug("Event administrator role ID %s removed", role_id)
                return True
            else:
                logger.debug("Event administrator role ID %s not found", role_id)
                return False
        except aiosqlite.Error as e:
            logger.error("Error removing event administrator role ID: %s", e)
            raise DatabaseError(f"Error removing settings: {e}") from e

    # ==================== Leaderboard Data ====================
    async def get_lap_times(self, track: str) -> list[dict[str, Any]]:
        """Retrieve all lap times for a track, sorted by fastest."""
        if not self._conn:
            raise DatabaseError("Database connection not established")

        try:
            logger.debug("Fetching lap times for track '%s'", track)
            async with self._conn.execute(
                """
                SELECT driver_name, car, class, lap_time, sector1, sector2, weather_wetness, air_temperature
                FROM lap_times 
                WHERE track = ? AND lap_time IS NOT NULL
                ORDER BY lap_time ASC
                """,
                (track,)
            ) as cursor:
                rows = await cursor.fetchall()
                return [
                    {
                        "driver_name": row[0],
                        "car": row[1],
                        "car_class": row[2],
                        "lap_time": row[3],
                        "sector1": row[4],
                        "sector2": row[5],
                        "weather_wetness": row[6],
                        "air_temperature": row[7],
                    }
                    for row in rows
                ]
        except aiosqlite.Error as e:
            logger.error("Error fetching lap times for track '%s': %s", track, e)
            raise DatabaseError(f"Error fetching lap times: {e}") from e

    async def get_all_time_laps(self, track: Optional[str] = None, user_id: Optional[str] = None,
                                car_class: Optional[str] = None) -> list[dict[str, Any]]:
        """Return stored personal records, optionally limited to a track or driver."""
        if not self._conn:
            raise DatabaseError("Database connection not established")
        conditions, args = [], []
        if track is not None:
            from utils.track_groups import track_group
            group = track_group(track)
            conditions.append("a.track IN (" + ",".join("?" for _ in group) + ")")
            args.extend(group)
        if user_id is not None:
            conditions.append("a.user_id = ?")
            args.append(str(user_id))
        if car_class is not None:
            conditions.append("a.class = ?")
            args.append(car_class)
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        try:
            async with self._conn.execute(
                "SELECT a.track, a.user_id, a.class, COALESCE(n.driver_name,a.driver_name), a.car, a.lap_time, "
                "a.sector1, a.sector2, a.weather_wetness, a.air_temperature, "
                "COALESCE(a.configured_weather, (SELECT w.weather_json FROM simgrid_laps s "
                "JOIN simgrid_round_weather w ON w.event_id=s.event_id AND w.race_id=s.race_id "
                "WHERE s.track=a.track AND s.user_id=a.user_id AND s.lap_time=a.lap_time "
                "AND (CASE UPPER(REPLACE(TRIM(s.class),' ','_')) WHEN 'LMGT3' THEN 'GT3' "
                "WHEN 'HYPER' THEN 'HYPERCAR' WHEN 'LMP2_UNRESTRICTED' THEN 'LMP2_ELMS' "
                "ELSE UPPER(REPLACE(TRIM(s.class),' ','_')) END)=a.class LIMIT 1), "
                "(SELECT weather FROM leaderboards WHERE track=a.track)) "
                "FROM all_time_laps a LEFT JOIN all_time_names n ON n.user_id=a.user_id" + where +
                " ORDER BY a.track, a.class, a.lap_time, a.user_id", args
            ) as cursor:
                rows = await cursor.fetchall()
            keys = ("track", "user_id", "car_class", "driver_name", "car", "lap_time", "sector1", "sector2", "weather_wetness", "air_temperature", "configured_weather")
            records = [dict(zip(keys, row)) for row in rows]
            if track is not None:
                # A driver can have a personal best on several equivalent layouts.
                # Rank their fastest lap once per class across the whole group.
                best = {}
                for row in records:
                    key = (row["user_id"], row["car_class"])
                    if key not in best or row["lap_time"] < best[key]["lap_time"]:
                        best[key] = row
                records = sorted(best.values(), key=lambda row: (row["lap_time"], row["user_id"]))
            return records
        except aiosqlite.Error as e:
            logger.error("Error fetching all-time laps: %s", e)
            raise DatabaseError("Error fetching all-time laps") from e

    async def get_simgrid_channel_laps(self, channel_id: int):
        if not self._conn:
            raise DatabaseError("Database connection not established")
        try:
            async with self._conn.execute(
                "SELECT event_id,event_name,active_race_id,active_track FROM simgrid_events WHERE command_channel=? AND enabled=1",
                (channel_id,)
            ) as cursor:
                event = await cursor.fetchone()
            if not event:
                return None
            async with self._conn.execute(
                "SELECT l.driver_name,l.car,l.class,l.lap_time,l.sector1,l.sector2,l.weather_wetness,l.air_temperature, "
                "p.championship_class_id,p.championship_class_name,COALESCE(i.color,mc.color) "
                "FROM simgrid_laps l LEFT JOIN simgrid_entrants p "
                "ON p.event_id=l.event_id AND p.discord_id=l.user_id "
                "LEFT JOIN simgrid_class_colors i ON i.event_id=l.event_id "
                "AND i.championship_class_id=p.championship_class_id "
                "LEFT JOIN simgrid_car_class_colors mc ON mc.event_id=l.event_id AND mc.car_class= "
                "CASE UPPER(REPLACE(TRIM(l.class),' ','_')) WHEN 'GT3' THEN 'LMGT3' WHEN 'HYPER' THEN 'HYPERCAR' "
                "WHEN 'LMP2_UNRESTRICTED' THEN 'LMP2_ELMS' ELSE UPPER(REPLACE(TRIM(l.class),' ','_')) END "
                "WHERE l.event_id=? AND l.race_id=? ORDER BY l.lap_time",
                (event[0],event[2])
            ) as cursor:
                rows = await cursor.fetchall()
            keys = ("driver_name","car","car_class","lap_time","sector1","sector2","weather_wetness","air_temperature",
                    "championship_class_id", "championship_class_name", "class_color")
            return event[1], event[3], [dict(zip(keys,row)) for row in rows]
        except aiosqlite.Error as e:
            raise DatabaseError("Error fetching championship laps") from e
        
    async def get_active_track_by_channel(self, channel_id: int) -> tuple[str]:
        """Get the active track for a given Discord channel."""
        if not self._conn:
            raise DatabaseError("Database connection not established")

        try:
            logger.debug("Fetching active track for channel ID '%d'", channel_id)
            async with self._conn.execute(
                "SELECT track, show_technical FROM leaderboards WHERE discord_channel = ?", (channel_id,)
            ) as cursor:
                result = await cursor.fetchone()
                if result:
                    logger.debug("Found active track '%s' for channel ID '%d'", result[0], channel_id)
                    return result
                else:
                    logger.debug("No active track found for channel ID '%d'", channel_id)
                    return ("", "")
        except aiosqlite.Error as e:
            logger.error("Error fetching active track for channel ID '%d': %s", channel_id, e)
            raise DatabaseError(f"Error fetching active track: {e}") from e
        
    async def remove_permanent_times(self, *, track=None, car_class=None, user_id=None, confirm=False) -> int:
        """Count or remove matching permanent records without changing event results."""
        filters, args = [], []
        for column, value in (("track", track), ("class", car_class), ("user_id", user_id)):
            if value is not None:
                filters.append(f"{column}=?")
                args.append(str(value))
        where = " WHERE " + " AND ".join(filters) if filters else ""
        async with self._conn.execute("SELECT COUNT(*) FROM all_time_laps" + where, args) as cursor:
            count = (await cursor.fetchone())[0]
        if confirm and count:
            await self._conn.execute(
                "INSERT OR IGNORE INTO all_time_removals(track,user_id,class) "
                "SELECT track,user_id,class FROM all_time_laps" + where, args)
            await self._conn.execute("DELETE FROM all_time_laps" + where, args)
            await self._conn.commit()
        return count

    async def rename_permanent_user(self, user_id: str, new_name: str) -> int:
        """Set a permanent display name without altering event results."""
        if not new_name.strip():
            raise ValueError("The new name cannot be empty.")
        async with self._conn.execute(
            "SELECT DISTINCT user_id FROM all_time_laps WHERE user_id=?", (str(user_id),)
        ) as cursor:
            users = [row[0] for row in await cursor.fetchall()]
        await self._conn.executemany(
            "INSERT INTO all_time_names(user_id,driver_name) VALUES(?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET driver_name=excluded.driver_name",
            [(user, new_name.strip()) for user in users])
        await self._conn.commit()
        return len(users)



    async def close(self) -> None:
        """Close the database connection."""
        if self._conn:
            logger.info("Closing database connection")
            try:
                await self._conn.close()
                self._conn = None
                logger.info("Database connection closed")
            except aiosqlite.Error as e:
                logger.error("Error closing database connection: %s", e)
                raise DatabaseError(f"Error closing database: {e}") from e
