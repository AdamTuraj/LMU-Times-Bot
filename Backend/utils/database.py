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
import json
import math
from pathlib import Path
import aiosqlite

logger = logging.getLogger(__name__)

# Reject stale scheduled rounds while the bot is waiting for its next refresh.
MANUAL_ROUND_VALID = """
NOT EXISTS (
    SELECT 1 FROM manual_event_settings m WHERE m.event_id=e.event_id AND (
        m.finished=1 OR (m.scheduled=1 AND (
            m.end_time <= CAST(strftime('%s','now') AS INTEGER) OR
            e.active_race_id IS NOT CASE
                WHEN m.override_race_id IS NOT NULL AND
                    (m.override_until IS NULL OR m.override_until > CAST(strftime('%s','now') AS INTEGER))
                THEN MAX(m.last_started,m.override_race_id)
                ELSE MAX(m.last_started,COALESCE((
                    SELECT MAX(r.race_id) FROM manual_event_rounds r WHERE r.event_id=e.event_id
                    AND r.starts_at <= CAST(strftime('%s','now') AS INTEGER)
                ),0)) END
        ))
    )
)
"""


def _single_simgrid_weather(raw, fallback_tod=720):
    """Read the first valid legacy weather entry without rewriting saved data."""
    try:
        phases = json.loads(raw)
        if not isinstance(phases, list) or not phases or not isinstance(phases[0], dict):
            return None
        weather = phases[0]
        temperature, rain = weather.get("temperature"), weather.get("rain")
        condition, grip = weather.get("condition"), weather.get("grip_level")
        tod = weather.get("tod", fallback_tod)
        realroad_wet = weather.get("realroad_wet", weather.get("water_depth", 0))
        if (any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
                for value in (temperature, rain))
                or not -20 <= temperature <= 60 or not 0 <= rain <= 100
                or type(condition) is not int or condition not in range(11)
                or type(grip) is not int or grip not in range(6)
                or type(tod) is not int or not 0 <= tod < 24 * 60
                or type(realroad_wet) is not int or realroad_wet not in range(6)):
            return None
        normalized = {**weather, "tod": tod, "realroad_wet": realroad_wet}
        normalized.pop("water_depth", None)
        return normalized
    except (TypeError, ValueError):
        return None


class DatabaseError(Exception):
    pass


class Database:
    def __init__(self):
        self.conn = None
        self.db_path = None

    async def init(self, db_path):
        logger.info("Connecting to database: %s", db_path)
        self.db_path = db_path
        self.conn = await aiosqlite.connect(db_path)
        await self.create_tables()
        logger.info("Database ready")

    async def create_tables(self):
        await self.conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                user_name TEXT NOT NULL,
                token TEXT NOT NULL UNIQUE
            )
        """)

        await self.conn.execute("""
            CREATE TABLE IF NOT EXISTS leaderboards (
                track TEXT PRIMARY KEY NOT NULL,
                discord_channel INTEGER NOT NULL,
                weather TEXT NOT NULL,
                classes INTEGER DEFAULT 1,
                show_technical BOOLEAN DEFAULT 1,
                tod INTEGER DEFAULT 0,
                fixed_setup BOOLEAN DEFAULT 0
            )
        """)

        await self.conn.execute("""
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

        await self.conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_lap_times_track_user_class_lookup
            ON lap_times(track, user_id, class)
        """)
        try:
            await self.conn.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS uq_lap_times_track_user_class
                ON lap_times(track, user_id, class)
            """)
        except aiosqlite.IntegrityError:
            logger.warning(
                "Could not create unique lap_times(track, user_id, class) index. "
                "Run scripts/migrate_lap_times_per_class.py to merge duplicate rows."
            )

        await self.conn.execute("""
            CREATE TABLE IF NOT EXISTS blacklist (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL UNIQUE,
                reason TEXT,
                blacklisted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        await self.conn.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY NOT NULL,
                value TEXT NOT NULL
            )
        """)

        for table in ("lap_times", "all_time_laps"):
            async with self.conn.execute(f"PRAGMA table_info({table})") as cursor:
                columns = {row[1] for row in await cursor.fetchall()}
            if columns:
                for name in ("weather_wetness", "air_temperature"):
                    if name not in columns:
                        try:
                            await self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} REAL")
                        except aiosqlite.OperationalError as e:
                            if "duplicate column name" not in str(e).lower():
                                raise
                if table == "all_time_laps" and "configured_weather" not in columns:
                    try:
                        await self.conn.execute("ALTER TABLE all_time_laps ADD COLUMN configured_weather TEXT")
                    except aiosqlite.OperationalError as e:
                        if "duplicate column name" not in str(e).lower():
                            raise
        sql_dir = Path(__file__).resolve().parents[2] / "sql"
        history_sql = (sql_dir / "lap_history.sql").read_text(encoding="utf-8")
        await self.conn.executescript(history_sql)
        simgrid_sql = (sql_dir / "simgrid_schema.sql").read_text(encoding="utf-8")
        await self.conn.executescript(simgrid_sql)
        async with self.conn.execute("PRAGMA table_info(simgrid_events)") as cursor:
            event_columns = {row[1] for row in await cursor.fetchall()}
        if "weather_ready" not in event_columns:
            try:
                await self.conn.execute("ALTER TABLE simgrid_events ADD COLUMN weather_ready INTEGER NOT NULL DEFAULT 0")
            except aiosqlite.OperationalError as e:
                if "duplicate column name" not in str(e).lower():
                    raise
        for name, definition in (("enabled", "INTEGER NOT NULL DEFAULT 0"), ("announcement_race_id", "INTEGER")):
            if name not in event_columns:
                try:
                    await self.conn.execute(f"ALTER TABLE simgrid_events ADD COLUMN {name} {definition}")
                    if name == "enabled":
                        await self.conn.execute("UPDATE simgrid_events SET enabled=weather_ready")
                    else:
                        await self.conn.execute("UPDATE simgrid_events SET announcement_race_id=active_race_id WHERE announcement_message IS NOT NULL")
                except aiosqlite.OperationalError as e:
                    if "duplicate column name" not in str(e).lower():
                        raise
        await self.conn.commit()
        async with self.conn.execute("PRAGMA index_list(simgrid_events)") as cursor:
            indexes = await cursor.fetchall()
        legacy_unique = False
        for index in indexes:
            if index[2]:
                async with self.conn.execute('PRAGMA index_info("' + index[1].replace('"', '""') + '")') as cursor:
                    columns = [row[2] for row in await cursor.fetchall()]
                legacy_unique |= columns == ["command_channel"]
        if legacy_unique:
            await self.conn.executescript((sql_dir / "event_channel_migration.sql").read_text(encoding="utf-8"))
        await self.conn.executescript((sql_dir / "event_channel_rules.sql").read_text(encoding="utf-8"))

    async def get_user_by_token(self, token):
        try:
            async with self.conn.execute(
                "SELECT * FROM users WHERE token = ?", (token,)
            ) as cursor:
                return await cursor.fetchone()
        except aiosqlite.Error as e:
            logger.error("Error fetching user: %s", e)
            raise DatabaseError(f"Error fetching user: {e}")

    async def add_user(self, user_id, user_name, token):
        try:
            await self.conn.execute(
                "INSERT INTO users (user_id, user_name, token) VALUES (?, ?, ?)",
                (user_id, user_name, token)
            )
            await self.conn.commit()
            logger.info("Added user: %s", user_name)
        except aiosqlite.Error as e:
            logger.error("Error adding user: %s", e)
            raise DatabaseError(f"Error adding user: {e}")

    async def remove_user_by_token(self, token):
        try:
            cursor = await self.conn.execute(
                "DELETE FROM users WHERE token = ?", (token,)
            )
            await self.conn.commit()
            return cursor.rowcount > 0
        except aiosqlite.Error as e:
            logger.error("Error removing user: %s", e)
            raise DatabaseError(f"Error removing user: {e}")

    async def add_leaderboard(self, track, discord_channel, weather, classes, show_technical, tod, fixed_setup):
        try:
            await self.conn.execute(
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
            await self.conn.commit()
            logger.info("Saved leaderboard for track: %s", track)
        except aiosqlite.Error as e:
            logger.error("Error saving leaderboard: %s", e)
            raise DatabaseError(f"Error saving leaderboard: {e}")

    async def get_leaderboard(self, track):
        try:
            async with self.conn.execute(
                "SELECT * FROM leaderboards WHERE track = ?", (track,)
            ) as cursor:
                return await cursor.fetchone()
        except aiosqlite.Error as e:
            logger.error("Error fetching leaderboard: %s", e)
            raise DatabaseError(f"Error fetching leaderboard: {e}")

    async def get_all_leaderboards(self):
        try:
            async with self.conn.execute("SELECT * FROM leaderboards ORDER BY track") as cursor:
                return await cursor.fetchall()
        except aiosqlite.Error as e:
            logger.error("Error fetching leaderboards: %s", e)
            raise DatabaseError(f"Error fetching leaderboards: {e}")

    async def submit_lap_time(
        self,
        track,
        user_id,
        driver_name,
        car,
        car_class,
        time_data,
        request_id=None,
    ):
        log_id = request_id or "no-request-id"
        try:
            new_lap = time_data.get("lap")
            new_sector1 = time_data.get("sector1")
            new_sector2 = time_data.get("sector2")
            weather_wetness = time_data.get("weather_wetness")
            air_temperature = time_data.get("air_temperature")

            logger.info(
                "[%s] Evaluating lap submit: track='%s' user_id='%s' driver_name='%s' "
                "car='%s' class='%s' lap=%.3f sector1=%.3f sector2=%.3f",
                log_id,
                track,
                user_id,
                driver_name,
                car,
                car_class,
                new_lap,
                new_sector1,
                new_sector2,
            )

            async with self.conn.execute(
                """
                SELECT COUNT(*)
                FROM lap_times
                WHERE track = ? AND user_id = ? AND class = ?
                """,
                (track, user_id, car_class)
            ) as cursor:
                matching_rows = (await cursor.fetchone())[0]

            if matching_rows > 1:
                logger.warning(
                    "[%s] Found %d existing lap rows for same track/user/class. "
                    "Only the oldest row will be considered for update: track='%s' user_id='%s' class='%s'",
                    log_id,
                    matching_rows,
                    track,
                    user_id,
                    car_class,
                )

            async with self.conn.execute(
                """
                SELECT id, driver_name, car, class, lap_time, sector1, sector2
                FROM lap_times
                WHERE track = ? AND user_id = ? AND class = ?
                ORDER BY id ASC
                LIMIT 1
                """,
                (track, user_id, car_class)
            ) as cursor:
                existing = await cursor.fetchone()

            if existing:
                (
                    existing_id,
                    existing_driver_name,
                    existing_car,
                    existing_class,
                    existing_lap,
                    existing_sector1,
                    existing_sector2,
                ) = existing
                logger.info(
                    "[%s] Existing lap row found: row_id=%s track='%s' user_id='%s' "
                    "driver_name='%s' car='%s' class='%s' lap=%s sector1=%s sector2=%s",
                    log_id,
                    existing_id,
                    track,
                    user_id,
                    existing_driver_name,
                    existing_car,
                    existing_class,
                    existing_lap,
                    existing_sector1,
                    existing_sector2,
                )

                if new_lap is not None and (existing_lap is None or new_lap < existing_lap):
                    if existing_driver_name != driver_name:
                        logger.warning(
                            "[%s] Replacing displayed driver name for same track/user/class: "
                            "track='%s' user_id='%s' class='%s' old_driver='%s' new_driver='%s'",
                            log_id,
                            track,
                            user_id,
                            car_class,
                            existing_driver_name,
                            driver_name,
                        )
                    if existing_car != car:
                        logger.warning(
                            "[%s] Replacing car for same track/user/class: track='%s' user_id='%s' class='%s' "
                            "old_car='%s' new_car='%s'",
                            log_id,
                            track,
                            user_id,
                            car_class,
                            existing_car,
                            car,
                        )

                    await self.conn.execute(
                        """
                        UPDATE lap_times 
                        SET driver_name = ?, car = ?, class = ?, lap_time = ?, sector1 = ?, sector2 = ?,
                            weather_wetness = ?, air_temperature = ?
                        WHERE id = ?
                        """,
                        (driver_name, car, car_class, new_lap, new_sector1, new_sector2, weather_wetness, air_temperature, existing_id)
                    )
                    await self.conn.commit()
                    logger.info(
                        "[%s] Updated lap row: row_id=%s track='%s' user_id='%s' "
                        "old_lap=%s new_lap=%.3f delta=%s",
                        log_id,
                        existing_id,
                        track,
                        user_id,
                        existing_lap,
                        new_lap,
                        None if existing_lap is None else round(existing_lap - new_lap, 3),
                    )
                    return {
                        "saved": True,
                        "action": "updated",
                        "row_id": existing_id,
                        "previous_lap": existing_lap,
                        "new_lap": new_lap,
                    }

                logger.info(
                    "[%s] Ignored lap because it did not improve existing best: "
                    "track='%s' user_id='%s' driver_name='%s' incoming_lap=%.3f existing_lap=%s",
                    log_id,
                    track,
                    user_id,
                    driver_name,
                    new_lap,
                    existing_lap,
                )
                return {
                    "saved": False,
                    "action": "ignored_not_faster",
                    "row_id": existing_id,
                    "previous_lap": existing_lap,
                    "new_lap": new_lap,
                }
            else:
                cursor = await self.conn.execute(
                    """
                    INSERT INTO lap_times (track, user_id, driver_name, car, class, lap_time, sector1, sector2, weather_wetness, air_temperature)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (track, user_id, driver_name, car, car_class, new_lap, new_sector1, new_sector2, weather_wetness, air_temperature)
                )
                await self.conn.commit()
                logger.info(
                    "[%s] Inserted lap row: row_id=%s track='%s' user_id='%s' "
                    "driver_name='%s' car='%s' class='%s' lap=%.3f",
                    log_id,
                    cursor.lastrowid,
                    track,
                    user_id,
                    driver_name,
                    car,
                    car_class,
                    new_lap,
                )
                return {
                    "saved": True,
                    "action": "inserted",
                    "row_id": cursor.lastrowid,
                    "previous_lap": None,
                    "new_lap": new_lap,
                }
        except aiosqlite.Error as e:
            logger.exception("[%s] Error submitting lap time: %s", log_id, e)
            raise DatabaseError(f"Error submitting lap time: {e}")

    async def get_simgrid_events(self, user_id):
        try:
            async with self.conn.execute(
                "SELECT e.event_id,e.event_name,e.active_race_id,e.active_track,e.classes_json,"
                "e.weather_json,e.start_time,e.fixed_setup,p.car_model "
                "FROM simgrid_events e LEFT JOIN simgrid_entrants p "
                "ON p.event_id=e.event_id AND p.discord_id=? "
                "WHERE e.enabled=1 AND e.active_race_id IS NOT NULL AND e.weather_json IS NOT NULL AND e.weather_ready=1 "
                f"AND {MANUAL_ROUND_VALID}", (str(user_id),)
            ) as cursor:
                rows = await cursor.fetchall()
            events = []
            for row in rows:
                try:
                    weather = _single_simgrid_weather(row[5], row[6])
                    if weather is None:
                        continue
                    events.append({"event_id": row[0], "event_name": row[1], "race_id": row[2], "track": row[3],
                                   "classes": json.loads(row[4]), "weather": weather,
                                   "weather_phases": [weather], "tod": weather["tod"],
                                   "fixed_setup": bool(row[7]), "preferred_car": row[8]})
                except (TypeError, ValueError):
                    logger.warning("Skipping SimGrid event %s with invalid settings", row[0])
            return events
        except (aiosqlite.Error, ValueError) as e:
            raise DatabaseError("Error fetching SimGrid events") from e

    async def get_simgrid_event(self, event_id):
        try:
            async with self.conn.execute(
                "SELECT event_id,active_race_id,active_track,classes_json,weather_json,weather_ready,enabled, "
                f"({MANUAL_ROUND_VALID}) FROM simgrid_events e WHERE event_id=?", (event_id,)
            ) as cursor:
                row = await cursor.fetchone()
            if row is None:
                return None
            return {"event_id": row[0], "race_id": row[1], "track": row[2],
                    "classes": json.loads(row[3]), "configured": bool(row[7]) and bool(row[6]) and bool(row[5]) and _single_simgrid_weather(row[4]) is not None}
        except (aiosqlite.Error, ValueError) as e:
            raise DatabaseError("Error fetching SimGrid event") from e

    async def submit_simgrid_lap(self, event, user_id, driver_name, car, car_class, time_data):
        try:
            cursor = await self.conn.execute(
                """INSERT INTO simgrid_laps
                (event_id,race_id,track,user_id,class,driver_name,car,lap_time,sector1,sector2,weather_wetness,air_temperature)
                SELECT event_id,active_race_id,active_track,?,?,?,?,?,?,?,?,?
                FROM simgrid_events e WHERE event_id=? AND active_race_id=? AND enabled=1 AND weather_json IS NOT NULL AND weather_ready=1
                AND """ + MANUAL_ROUND_VALID + """
                ON CONFLICT(event_id,race_id,user_id,class) DO UPDATE SET
                driver_name=excluded.driver_name,car=excluded.car,lap_time=excluded.lap_time,
                sector1=excluded.sector1,sector2=excluded.sector2,
                weather_wetness=excluded.weather_wetness,air_temperature=excluded.air_temperature
                WHERE excluded.lap_time < simgrid_laps.lap_time""",
                (str(user_id),car_class,driver_name,car,time_data['lap'],time_data['sector1'],time_data['sector2'],
                 time_data.get('weather_wetness'),time_data.get('air_temperature'),event['event_id'],event['race_id'])
            )
            await self.conn.commit()
            return {"saved": cursor.rowcount > 0, "action": "saved" if cursor.rowcount > 0 else "ignored_not_faster"}
        except aiosqlite.Error as e:
            raise DatabaseError("Error submitting SimGrid lap") from e

    async def is_blacklisted(self, user_id):
        try:
            async with self.conn.execute(
                "SELECT 1 FROM blacklist WHERE user_id = ?", (user_id,)
            ) as cursor:
                return await cursor.fetchone() is not None
        except aiosqlite.Error as e:
            logger.error("Error checking blacklist: %s", e)
            raise DatabaseError(f"Error checking blacklist: {e}")

    async def close(self):
        if self.conn:
            await self.conn.close()
            self.conn = None
            logger.info("Database connection closed")
