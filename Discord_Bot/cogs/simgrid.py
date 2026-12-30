"""Discord commands for configuring the GridOS integration."""

import asyncio
import json
import logging
import os
import sqlite3
import time
from typing import Literal

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils.simgrid import SimGridClient, SimGridError
from utils import simgrid_credentials
from utils.event_editor import RoundBuilder, TrackPicker
from utils.event_management_menu import EditMenu, RoundMenu, StatusMenu
from utils.manual_events import get_manual, get_timezone, parse_utc, select_round, validate_schedule
from utils.weather_menu import ClassColorGate, DEFAULT_TOD, EventWizard, REALROAD_WET_OPTIONS, WeatherMenu, format_tod
from utils.types import CLASS_DESCRIPTION, Classes, WeatherConditions


logger = logging.getLogger(__name__)
DEFAULT_PRACTICE_MINUTE = 12 * 60


class EnableEventView(discord.ui.View):
    def __init__(self, cog, event_id):
        super().__init__(timeout=600)
        self.cog, self.event_id = cog, event_id

    @discord.ui.button(label="Enable event", style=discord.ButtonStyle.success)
    async def enable(self, interaction, button):
        if not await self.cog._can_manage_event(interaction, self.event_id):
            await interaction.response.send_message("You cannot enable this event.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        await self.cog._enable_and_report(interaction, self.event_id)

    @discord.ui.button(label="Leave disabled", style=discord.ButtonStyle.secondary)
    async def leave_disabled(self, interaction, button):
        await interaction.response.edit_message(content="Event remains disabled. Use `/event status` when ready.", view=None)


class DeleteEventView(discord.ui.View):
    def __init__(self, cog, event_id, requester_id):
        super().__init__(timeout=60)
        self.cog, self.event_id, self.requester_id = cog, event_id, requester_id

    async def interaction_check(self, interaction):
        if interaction.user.id == self.requester_id and await self.cog._can_manage_event(interaction, self.event_id):
            return True
        await interaction.response.send_message("You cannot delete this event.", ephemeral=True)
        return False

    @discord.ui.button(label="Delete event", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        await interaction.response.edit_message(content="Removing event from the Times Bot…", view=None)
        self.stop()
        try:
            await self.cog._delete_local_event(self.event_id)
        except (SimGridError, discord.HTTPException, sqlite3.Error) as error:
            logger.exception("Could not delete local event %s", self.event_id)
            await interaction.followup.send(
                f"Deletion failed. The event may be disabled; check the announcement channel and retry. {error}",
                ephemeral=True)
            return
        await interaction.followup.send("Event removed from the Times Bot.", ephemeral=True)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(content="Deletion cancelled.", view=None)


class TokenModal(discord.ui.Modal, title="Set SimGrid access token"):
    token = discord.ui.TextInput(label="Access token", max_length=512)

    def __init__(self, cog):
        super().__init__()
        self.cog = cog

    async def on_submit(self, interaction: discord.Interaction):
        if str(interaction.user.id) != os.getenv("OWNER_ID"):
            await interaction.response.send_message("Only the bot owner can set the token.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        token = str(self.token.value).strip()
        if not token:
            await interaction.followup.send("The token cannot be empty.", ephemeral=True)
            return
        candidate = SimGridClient(self.cog.session, token)
        try:
            await candidate.list_communities()
            await asyncio.to_thread(simgrid_credentials.set_token, token)
        except SimGridError as error:
            await interaction.followup.send(
                f"SimGrid could not validate the token (HTTP {error.status or 'unavailable'}).",
                ephemeral=True,
            )
            return
        except Exception:
            await interaction.followup.send(
                "The token could not be saved to the credential store or protected token file.", ephemeral=True
            )
            return
        self.cog.set_client(candidate)
        await interaction.followup.send("SimGrid token saved securely.", ephemeral=True)


class SimGrid(commands.Cog):
    group = app_commands.Group(name="event", description="Manage events and championships")

    def __init__(self, bot):
        self.bot = bot
        self.session = None
        self.client = None
        self._events_cache = []
        self._cache_at = None
        self._entrants_updated = {}
        self._event_games = {}
        self._event_completion = {}
        self._event_races = {}
        self._sync_locks = {}
        self._events_lock = asyncio.Lock()
        self._refresh_task = None

    def set_client(self, client):
        if self._refresh_task and not self._refresh_task.done():
            self._refresh_task.cancel()
        self.client = client
        self._events_cache = []
        self._cache_at = None
        self._event_games.clear()
        self._event_completion.clear()
        self._event_races.clear()
        self._schedule_event_refresh()

    def _schedule_event_refresh(self):
        if not self._refresh_task or self._refresh_task.done():
            self._refresh_task = asyncio.create_task(self._warm_events())
        return self._refresh_task

    async def _warm_events(self):
        try:
            await self._fetch_events()
        except SimGridError as error:
            logger.warning("Could not refresh SimGrid event suggestions (HTTP %s)", error.status or "unavailable")

    async def cog_load(self):
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))
        try:
            token = await asyncio.to_thread(simgrid_credentials.get_token)
        except Exception:
            token = None
        if token:
            self.set_client(SimGridClient(self.session, token))
        self.monitor.start()

    async def cog_unload(self):
        self.monitor.cancel()
        if self._refresh_task:
            self._refresh_task.cancel()
        if self.session:
            await self.session.close()

    async def _is_manager(self, interaction):
        if getattr(interaction, "guild_id", 1) is None:
            return False
        if str(interaction.user.id) == os.getenv("OWNER_ID"):
            return True
        if interaction.user.guild_permissions.administrator:
            return True
        allowed = await self.bot.database.get_event_admin_roles()
        return any(role.id in allowed for role in interaction.user.roles)

    @staticmethod
    def _class_ids(text):
        names = ["_".join(part.strip().upper().split()) for part in text.split(",")]
        names = ["LMP2_ELMS" if name == "LMP2_UNRESTRICTED" else name for name in names]
        if not names or any(name not in Classes.__members__ for name in names):
            raise ValueError("Use comma-separated class names such as LMGT3, LMP2 ELMS, HYPERCAR.")
        return list(dict.fromkeys(Classes[name].value for name in names))

    @staticmethod
    def _is_completed(detail):
        races = detail.get("races")
        if not isinstance(races, list):
            raise SimGridError("Championship race status is unavailable")
        status = str(detail.get("status") or "").strip().lower()
        return status in {"completed", "finished", "ended"} or (
            bool(races) and all(isinstance(race, dict) and race.get("ended") is True for race in races)
        )

    async def _fetch_events(self):
        if not self.client:
            return []
        async with self._events_lock:
            now = time.monotonic()
            if self._cache_at is not None and now - self._cache_at < 60:
                return self._events_cache
            communities = await self.client.list_communities()
            found = []
            for community in communities:
                found.extend(await self.client.list_championships(community_id=community["id"]))
            events = {row["id"]: row for row in found}
            semaphore = asyncio.Semaphore(4)

            async def resolve(event_id):
                async with semaphore:
                    detail = await self.client.get_championship(event_id)
                    completed = self._is_completed(detail)
                    self._event_games[event_id] = detail.get("game_name")
                    self._event_completion[event_id] = (completed, time.monotonic())
                    self._event_races[event_id] = self._upcoming_races(detail)

            refresh = []
            for event_id, row in events.items():
                game = row.get("game_name") or self._event_games.get(event_id)
                if game and game != "Le Mans Ultimate":
                    continue
                completion = self._event_completion.get(event_id)
                ttl = 900 if completion and completion[0] else 300
                if not completion or now - completion[1] >= ttl or not game:
                    self._event_completion.pop(event_id, None)
                    refresh.append(event_id)
            results = await asyncio.gather(*(resolve(event_id) for event_id in refresh), return_exceptions=True)
            failed = any(isinstance(result, Exception) for result in results)
            # GridOS list responses may contain only id and name.
            self._events_cache = [row for event_id, row in events.items()
                                  if (row.get("game_name") or self._event_games.get(event_id)) == "Le Mans Ultimate"
                                  and event_id in self._event_completion
                                  and not self._event_completion[event_id][0]]
            self._cache_at = now - 45 if failed else now
        return self._events_cache

    async def _event_autocomplete(self, interaction: discord.Interaction, current: str):
        if not await self._is_manager(interaction):
            return []
        try:
            if not self.client:
                return []
            if self._cache_at is None or time.monotonic() - self._cache_at >= 60:
                task = self._schedule_event_refresh()
                if self._cache_at is None:
                    try:
                        await asyncio.wait_for(asyncio.shield(task), timeout=2)
                    except asyncio.TimeoutError:
                        return []
            events = self._events_cache
            async with self.bot.database._conn.execute("SELECT event_id FROM simgrid_events") as cursor:
                imported = {row[0] for row in await cursor.fetchall()}
            query = current.casefold()
            return [app_commands.Choice(name=str(event["name"])[:100], value=str(event["id"]))
                    for event in events if event["id"] not in imported
                    and (query in str(event["name"]).casefold() or query in str(event["id"]))][:25]
        except (SimGridError, KeyError, TypeError):
            return []

    async def _event_for_channel(self, channel_id):
        async with self.bot.database._conn.execute(
            "SELECT event_id, event_name, command_channel, announcement_channel, announcement_message, "
            "active_race_id, active_track, classes_json, start_time, fixed_setup, weather_json, weather_ready "
            "FROM simgrid_events WHERE command_channel = ? AND enabled=1", (channel_id,)
        ) as cursor:
            return await cursor.fetchone()

    async def _weather_event(self, event_id):
        async with self.bot.database._conn.execute(
            "SELECT event_id,event_name,active_race_id,active_track,weather_json,weather_ready,command_channel "
            "FROM simgrid_events WHERE event_id=? AND active_race_id IS NOT NULL", (event_id,)
        ) as cursor:
            return await cursor.fetchone()

    async def _save_weather(self, event_id, race_id, old_json, old_ready, weather):
        manual = await get_manual(self.bot.database._conn, event_id)
        if manual:
            active, _, finished = select_round(manual["rounds"], manual, int(time.time()))
            if finished or active != race_id:
                return False
        cursor = await self.bot.database._conn.execute(
            "UPDATE simgrid_events SET weather_json=?,weather_ready=CASE WHEN enabled=1 THEN 1 ELSE 0 END "
            "WHERE event_id=? AND active_race_id=? AND weather_json IS ? AND weather_ready=?",
            (json.dumps([weather]), event_id, race_id, old_json, old_ready)
        )
        await self.bot.database._conn.commit()
        return cursor.rowcount == 1

    @staticmethod
    def _upcoming_races(detail):
        running = (detail.get("in_progress_race") or {}).get("id")
        ordered = sorted((race for race in detail.get("races", [])
                          if isinstance(race, dict) and race.get("id") is not None),
                         key=lambda race: race.get("starts_at") or "9999")
        return [dict(race, _round_number=index) for index, race in enumerate(ordered, 1)
                if race.get("ended") is False and race["id"] != running]

    def _weather_menu(self, interaction, race, save, previous=None):
        track = race.get("track") or {}
        name = track.get("name") or track.get("in_game_name") or "Unknown track"
        label = f"Round {race['_round_number']}" if race.get("_round_number") else "Round"
        return WeatherMenu(self, interaction.user.id, label, name, save, previous)

    async def _can_manage_event(self, interaction, event_id):
        if not await self._is_manager(interaction) or not getattr(interaction, "guild", None):
            return False
        async with self.bot.database._conn.execute(
            "SELECT command_channel FROM simgrid_events WHERE event_id=?", (event_id,)
        ) as cursor:
            row = await cursor.fetchone()
        return bool(row and interaction.guild.get_channel(row[0]))

    async def _store_round_weather(self, event_id, race_id, weather):
        await self.bot.database._conn.execute(
            "INSERT INTO simgrid_round_weather(event_id,race_id,weather_json) VALUES(?,?,?) "
            "ON CONFLICT(event_id,race_id) DO UPDATE SET weather_json=excluded.weather_json",
            (event_id, int(race_id), json.dumps(weather))
        )
        await self.bot.database._conn.commit()


    async def _enable_and_report(self, interaction, event_id):
        if not await self._can_manage_event(interaction, event_id):
            await interaction.followup.send("You cannot enable this event.", ephemeral=True)
            return
        enabled = False
        try:
            async with self.bot.database._conn.execute(
                "SELECT 1 FROM simgrid_events e JOIN simgrid_events other ON other.event_id<>e.event_id "
                "WHERE e.event_id=? AND other.enabled=1 AND "
                "(other.command_channel IN (e.command_channel,e.announcement_channel) OR "
                "other.announcement_channel IN (e.command_channel,e.announcement_channel))", (event_id,)
            ) as cursor:
                if await cursor.fetchone():
                    raise ValueError("Another enabled event already uses one of these channels. Disable it first.")
            manual = await get_manual(self.bot.database._conn, event_id)
            if manual:
                if manual["finished"]:
                    raise ValueError("This event has finished.")
                if manual["scheduled"] and manual["end_time"] is not None and manual["end_time"] <= time.time():
                    raise ValueError("The scheduled end time has passed.")
                validate_schedule(manual["rounds"], manual["scheduled"], manual["end_time"])
                if any(not r["weather_json"] for r in manual["rounds"]):
                    raise ValueError("Set weather for every round first.")
                await self.bot.database._conn.execute("UPDATE simgrid_events SET enabled=1 WHERE event_id=?", (event_id,))
                await self.bot.database._conn.commit()
                enabled = True
                await self._sync_event(event_id)
                await interaction.followup.send("Event enabled. The bot will monitor round changes.", ephemeral=True)
                return
            if not self.client:
                raise ValueError("SimGrid is not connected.")
            detail = await self.client.get_championship(event_id)
            if self._is_completed(detail):
                raise ValueError("This championship has ended.")
            races = self._upcoming_races(detail)
            async with self.bot.database._conn.execute(
                "SELECT active_race_id FROM simgrid_events WHERE event_id=?", (event_id,)
            ) as cursor:
                active_id = (await cursor.fetchone())[0]
            active = next((r for r in detail.get("races", [])
                           if r.get("id") == active_id and r.get("ended") is False), None)
            if active and all(r["id"] != active_id for r in races):
                races.insert(0, active)
            async with self.bot.database._conn.execute(
                "SELECT race_id FROM simgrid_round_weather WHERE event_id=?", (event_id,)
            ) as cursor:
                configured = {row[0] for row in await cursor.fetchall()}
            if not races or any(int(race["id"]) not in configured for race in races):
                raise ValueError("Configure weather for every upcoming round before enabling. Use `/event edit`.")
            await self.bot.database._conn.execute("UPDATE simgrid_events SET enabled=1 WHERE event_id=?", (event_id,))
            await self.bot.database._conn.commit()
            enabled = True
            await self._sync_event(event_id)
            await interaction.followup.send("Event enabled. The bot will monitor round changes.", ephemeral=True)
        except (SimGridError, discord.HTTPException, ValueError, TypeError, KeyError, sqlite3.IntegrityError) as error:
            message = (f"Event enabled, but the first sync failed: {error}. The monitor will retry."
                       if enabled else f"Could not enable the event: {error}")
            await interaction.followup.send(message, ephemeral=True)

    async def _delete_announcement(self, event_id):
        async with self.bot.database._conn.execute(
            "SELECT announcement_channel,announcement_message FROM simgrid_events WHERE event_id=?", (event_id,)
        ) as cursor:
            row = await cursor.fetchone()
        if not row or not row[1]:
            return
        channel = self.bot.get_channel(row[0])
        if channel is None:
            raise SimGridError("Announcement channel is unavailable")
        try:
            message = await channel.fetch_message(row[1])
            await message.delete()
        except discord.NotFound:
            pass
        await self.bot.database._conn.execute(
            "UPDATE simgrid_events SET announcement_message=NULL,announcement_race_id=NULL WHERE event_id=? AND announcement_message=?",
            (event_id, row[1])
        )
        await self.bot.database._conn.commit()

    async def _delete_local_event(self, event_id):
        conn = self.bot.database._conn
        async with self._sync_locks.setdefault(event_id, asyncio.Lock()):
            # Stop submissions before removing the announcement and local data.
            await conn.execute("UPDATE simgrid_events SET enabled=0,weather_ready=0 WHERE event_id=?", (event_id,))
            await conn.commit()
            await self._delete_announcement(event_id)
            try:
                # Preserve older event laps that predate the permanent-history triggers.
                await conn.execute("""
                    INSERT INTO all_time_laps
                        (track,user_id,class,driver_name,car,lap_time,sector1,sector2,weather_wetness,air_temperature,configured_weather)
                    SELECT track,user_id,normalized_class,driver_name,car,lap_time,sector1,sector2,
                           weather_wetness,air_temperature,(SELECT weather_json FROM simgrid_round_weather w
                               WHERE w.event_id=source.event_id AND w.race_id=source.race_id)
                    FROM (
                        SELECT event_id,race_id,track,user_id,driver_name,car,lap_time,sector1,sector2,weather_wetness,air_temperature,
                            CASE UPPER(REPLACE(TRIM(class),' ','_'))
                                WHEN 'LMGT3' THEN 'GT3' WHEN 'HYPER' THEN 'HYPERCAR'
                                WHEN 'LMP2_UNRESTRICTED' THEN 'LMP2_ELMS'
                                ELSE UPPER(REPLACE(TRIM(class),' ','_')) END AS normalized_class
                        FROM simgrid_laps WHERE event_id=? AND lap_time>0
                    ) AS source
                    WHERE NOT EXISTS (
                        SELECT 1 FROM all_time_removals r WHERE r.track=source.track
                        AND r.user_id=source.user_id AND r.class=source.normalized_class
                    )
                    ON CONFLICT(track,user_id,class) DO UPDATE SET
                        driver_name=excluded.driver_name,car=excluded.car,lap_time=excluded.lap_time,
                        sector1=excluded.sector1,sector2=excluded.sector2,
                        weather_wetness=excluded.weather_wetness,air_temperature=excluded.air_temperature,
                        configured_weather=excluded.configured_weather
                    WHERE excluded.lap_time < all_time_laps.lap_time
                       OR (excluded.lap_time = all_time_laps.lap_time AND all_time_laps.configured_weather IS NULL
                           AND excluded.configured_weather IS NOT NULL)
                """, (event_id,))
                for table in ("simgrid_laps", "simgrid_round_weather", "simgrid_entrants", "simgrid_class_colors", "simgrid_car_class_colors",
                              "manual_event_rounds", "manual_event_settings", "simgrid_events"):
                    await conn.execute(f"DELETE FROM {table} WHERE event_id=?", (event_id,))
                await conn.commit()
            except sqlite3.Error:
                await conn.rollback()
                raise
            self._entrants_updated.pop(event_id, None)

    async def _sync_event(self, event_id):
        lock = self._sync_locks.setdefault(event_id, asyncio.Lock())
        async with lock:
            await self._sync_event_locked(event_id)

    async def _sync_event_locked(self, event_id):
        async with self.bot.database._conn.execute(
            "SELECT active_race_id,enabled,weather_json,weather_ready FROM simgrid_events WHERE event_id=?", (event_id,)
        ) as cursor:
            row = await cursor.fetchone()
        if not row:
            return
        previous_id, enabled, previous_weather, previous_ready = row
        if not enabled:
            await self._delete_announcement(event_id)
            return
        manual = await get_manual(self.bot.database._conn, event_id)
        if manual:
            await self._sync_manual(event_id, manual)
            return
        if not self.client:
            raise SimGridError("SimGrid is not connected.")
        detail = await self.client.get_championship(event_id)
        if self._is_completed(detail):
            await self.bot.database._conn.execute(
                "UPDATE simgrid_events SET enabled=0,weather_ready=0,active_race_id=NULL,active_track=NULL,weather_json=NULL WHERE event_id=?",
                (event_id,)
            )
            await self.bot.database._conn.commit()
            await self._delete_announcement(event_id)
            return
        races = sorted(detail.get("races") or [], key=lambda race: race.get("starts_at") or "9999")
        previous = next((race for race in races if race.get("id") == previous_id), None)
        if previous_id and previous is None:
            raise SimGridError("The active race is missing from the event response")
        if previous and previous.get("ended") is False:
            active = previous
        else:
            if previous and previous.get("ended") is not True:
                raise SimGridError("The active race has no reliable end status")
            candidates = self._upcoming_races(detail) if previous_id is None else [
                race for race in races if race.get("ended") is False]
            active = candidates[0] if candidates else None
        if not active:
            await self.bot.database._conn.execute(
                "UPDATE simgrid_events SET active_race_id=NULL,active_track=NULL,weather_json=NULL,weather_ready=0 WHERE event_id=?",
                (event_id,)
            )
            await self.bot.database._conn.commit()
            await self._delete_announcement(event_id)
            return
        race_id = int(active["id"])
        track = str((active.get("track") or {}).get("in_game_name") or "").upper()
        if not track:
            raise SimGridError("The active race has no LMU track identifier")
        async with self.bot.database._conn.execute(
            "SELECT weather_json FROM simgrid_round_weather WHERE event_id=? AND race_id=?", (event_id, race_id)
        ) as cursor:
            weather_row = await cursor.fetchone()
        weather_json = weather_row[0] if weather_row else (
            previous_weather if previous_id == race_id and previous_ready else None)
        await self.bot.database._conn.execute(
            "UPDATE simgrid_events SET active_race_id=?,active_track=?,weather_json=?,weather_ready=? WHERE event_id=?",
            (race_id, track, json.dumps([json.loads(weather_json)]) if weather_row else weather_json,
             int(weather_json is not None), event_id)
        )
        await self.bot.database._conn.commit()
        async with self.bot.database._conn.execute(
            "SELECT announcement_race_id FROM simgrid_events WHERE event_id=? AND announcement_message IS NOT NULL",
            (event_id,)
        ) as cursor:
            announcement = await cursor.fetchone()
        if announcement and announcement[0] != race_id:
            await self._delete_announcement(event_id)
        if event_id not in self._entrants_updated or time.monotonic() - self._entrants_updated[event_id] >= 600:
            try:
                await self._sync_entrants(event_id, detail.get("game_id"))
            except SimGridError:
                logger.exception("Could not refresh entrants for SimGrid event %s", event_id)
        if weather_json is not None:
            await self._publish(event_id, detail, active)
    async def _sync_entrants(self, event_id, game_id):
        if not game_id:
            return
        participants = await self.client.list_participants(event_id)
        registrations = await self.client.list_registrations(event_id)
        cars = await self.client.list_cars(game_id)
        users = {row.get("user_id"): row.get("discord_uid") for row in participants if row.get("discord_uid")}
        models = {row.get("id"): row.get("in_game_name") or row.get("name") for row in cars}
        entries = []
        for row in registrations:
            if row.get("user_id") not in users:
                continue
            event_class = row.get("championship_car_class") or {}
            if not isinstance(event_class, dict):
                event_class = {}
            entries.append((event_id, str(users[row["user_id"]]), models.get(row.get("car_id")),
                            event_class.get("id"), event_class.get("display_name")))
        # Replace only after every upstream request succeeds.
        await self.bot.database._conn.execute("DELETE FROM simgrid_entrants WHERE event_id=?", (event_id,))
        await self.bot.database._conn.executemany(
            "INSERT OR REPLACE INTO simgrid_entrants(event_id,discord_id,car_model,championship_class_id,championship_class_name) VALUES (?,?,?,?,?)", entries
        )
        await self.bot.database._conn.commit()
        self._entrants_updated[event_id] = time.monotonic()

    async def _sync_manual(self, event_id, settings):
        conn = self.bot.database._conn
        active, last, finished = select_round(settings["rounds"], settings, int(time.time()))
        if finished:
            await conn.execute("UPDATE manual_event_settings SET finished=1,last_started=? WHERE event_id=?", (last, event_id))
            await conn.execute("UPDATE simgrid_events SET enabled=0,weather_ready=0,active_race_id=NULL,"
                               "active_track=NULL,weather_json=NULL WHERE event_id=?", (event_id,))
            await conn.commit()
            await self._delete_announcement(event_id)
            return
        race = next((r for r in settings["rounds"] if r["race_id"] == active), None)
        if not race:
            return
        async with conn.execute("SELECT announcement_race_id,event_name FROM simgrid_events WHERE event_id=?", (event_id,)) as cursor:
            announcement_race, name = await cursor.fetchone()
        weather = json.dumps([json.loads(race["weather_json"])]) if race["weather_json"] else None
        await conn.execute("UPDATE manual_event_settings SET last_started=? WHERE event_id=?", (last, event_id))
        await conn.execute("UPDATE simgrid_events SET active_race_id=?,active_track=?,weather_json=?,weather_ready=? WHERE event_id=?",
                           (active, race["track"], weather, int(weather is not None), event_id))
        await conn.commit()
        if announcement_race is not None and announcement_race != active:
            await self._delete_announcement(event_id)
        if weather:
            await self._publish(event_id, {"name": name}, {"id": active, "track": {"name": race["track"]}})

    async def _manual_editor(self, interaction, event_id):
        settings = await get_manual(self.bot.database._conn, event_id)
        lines = [f"Round {r['race_id']} · {r['track']}" for r in settings["rounds"]]
        await interaction.followup.send(
            "**Manual event**\n" + ("\n".join(lines) or "No rounds added yet.") +
            "\nAdd rounds, or use `/event status` when ready. Use `/event edit` to change a round.",
            view=RoundBuilder(self, event_id), ephemeral=True)

    async def _validate_manual_round(self, event_id, race_id, start):
        settings = await get_manual(self.bot.database._conn, event_id)
        if not settings or settings["finished"]:
            raise ValueError("This event is finished or unavailable.")
        rounds = settings["rounds"]
        if race_id is not None and (race_id <= settings["last_started"] or
                                    not any(r["race_id"] == race_id for r in rounds)):
                raise ValueError("Started rounds cannot be edited here. Use /event edit for active weather.")
        if settings["scheduled"]:
            old = next((r for r in rounds if r["race_id"] == race_id), None)
            if ((settings["end_time"] is not None and time.time() >= settings["end_time"])
                    or (old and old["starts_at"] <= time.time())):
                raise ValueError("Started or finished rounds cannot be edited here.")
            if start is None or (settings["end_time"] is not None and start >= settings["end_time"]):
                raise ValueError("Enter a start before the series end.")
            if settings["last_started"] and start <= time.time():
                raise ValueError("New or future round starts must be in the future.")
            index = race_id - 1 if race_id else len(rounds)
            if index and rounds[index - 1]["starts_at"] >= start:
                raise ValueError("Start times must increase with each round.")
            if index + 1 < len(rounds) and start >= rounds[index + 1]["starts_at"]:
                raise ValueError("Start must be before the following round.")

    async def _save_manual_round(self, event_id, race_id, track, start, weather):
        async with self._sync_locks.setdefault(event_id, asyncio.Lock()):
            await self._validate_manual_round(event_id, race_id, start)
            conn = self.bot.database._conn
            if race_id is None:
                settings = await get_manual(conn, event_id)
                race_id = max((r["race_id"] for r in settings["rounds"]), default=0) + 1
            await conn.execute("INSERT INTO manual_event_rounds(event_id,race_id,track,starts_at) VALUES(?,?,?,?) "
                               "ON CONFLICT(event_id,race_id) DO UPDATE SET track=excluded.track,starts_at=excluded.starts_at",
                               (event_id, race_id, track, start))
            await self._store_round_weather(event_id, race_id, weather)
            await self._sync_event_locked(event_id)

    async def _publish(self, event_id, detail, race, preview_weather=None):
        async with self.bot.database._conn.execute(
            "SELECT command_channel, announcement_channel, announcement_message, classes_json, weather_json, "
            "start_time, fixed_setup, weather_ready,event_name FROM simgrid_events WHERE event_id=?", (event_id,)
        ) as cursor:
            row = await cursor.fetchone()
        if not row:
            return
        command_channel, channel_id, message_id, classes_json, weather_json, start_time, fixed_setup, weather_ready, event_name = row
        if preview_weather is not None:
            weather_json, weather_ready = json.dumps([preview_weather]), True
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            raise SimGridError("Announcement channel is unavailable")
        classes = json.loads(classes_json)
        embed = discord.Embed(title=str(event_name or detail.get("name") or "Event")[:256],
                              description="Session information and current best times.", color=0x3498db)
        embed.add_field(name="Track", value=str((race.get("track") or {}).get("name") or "Unknown"), inline=False)
        embed.add_field(name="Classes", value="\n".join(f"• {item.name.replace('_', ' ')}" for item in Classes if item.value in classes) or "Not configured", inline=False)
        weather_text = "Not configured. A manager can use `/event edit` for this event."
        if weather_json:
            try:
                saved = json.loads(weather_json)
                first = saved[0] if isinstance(saved, list) and saved else None
                if isinstance(first, dict):
                    condition = WeatherConditions(first['condition']).name.replace('_', ' ').title()
                    time_of_day = first.get("tod", start_time)
                    realroad_wet = REALROAD_WET_OPTIONS.get(
                        first.get("realroad_wet", first.get("water_depth", 0)), REALROAD_WET_OPTIONS[0]
                    )[0]
                    weather_text = (f"{format_tod(time_of_day)}, {first['temperature']}°C, "
                                    f"{first['rain']}% rain, {condition}, {realroad_wet}")
            except (ValueError, KeyError, TypeError):
                pass
        if weather_json and not weather_ready:
            weather_text += "\nWaiting for a manager to mark the weather ready."
        embed.add_field(name="Weather", value=weather_text[:1024], inline=False)
        embed.add_field(name="Session", value=f"Start: {start_time // 60:02d}:{start_time % 60:02d}\nFixed setup: {'Yes' if fixed_setup else 'No'}", inline=False)
        async with self.bot.database._conn.execute(
            "SELECT class, driver_name, lap_time FROM simgrid_laps WHERE event_id=? AND race_id=? ORDER BY class,lap_time",
            (event_id, race["id"])
        ) as cursor:
            laps = await cursor.fetchall()
        best = {}
        for car_class, driver, lap in laps:
            best.setdefault(car_class, (driver, lap))
        best_text = "\n".join(f"• {key}: {name} — {int(lap // 60)}:{lap % 60:06.3f}"
                              for key, (name, lap) in best.items())
        embed.add_field(name="Best times", value=best_text[:1024] or "No laps recorded yet.", inline=False)
        try:
            if message_id:
                try:
                    message = await channel.fetch_message(message_id)
                    await message.edit(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                    return
                except discord.NotFound:
                    pass
            message = await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
            await self.bot.database._conn.execute(
                "UPDATE simgrid_events SET announcement_message=?,announcement_race_id=? WHERE event_id=?",
                (message.id, race["id"], event_id)
            )
            await self.bot.database._conn.commit()
        except discord.HTTPException:
            raise

    @tasks.loop(seconds=15)
    async def monitor(self):
        async with self.bot.database._conn.execute(
            "SELECT event_id FROM simgrid_events WHERE enabled=1"
        ) as cursor:
            events = await cursor.fetchall()
        for (event_id,) in events:
            try:
                await self._sync_event(event_id)
            except Exception:
                logger.exception("Could not refresh SimGrid event %s", event_id)
                continue

    @monitor.before_loop
    async def _wait_ready(self):
        await self.bot.wait_until_ready()

    @group.command(name="import", description="Import an LMU championship")
    @app_commands.guild_only()
    @app_commands.autocomplete(event=_event_autocomplete)
    @app_commands.describe(
        event="An unfinished LMU championship to import",
        event_channel="Channel for championship commands and current-round times",
        announcement_channel="Channel for the session information and best times",
        classes=CLASS_DESCRIPTION,
        fixed_setup="Require the default LMU setup when recording laps",
    )
    async def import_event(self, interaction: discord.Interaction, event: str, event_channel: discord.TextChannel,
                           announcement_channel: discord.TextChannel, classes: str, fixed_setup: bool):
        if not await self._is_manager(interaction):
            await interaction.response.send_message("Only event managers can import championships.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            self._class_ids(classes)
            if not event.isdecimal():
                raise ValueError("Choose a championship from autocomplete.")
            if event_channel.id == announcement_channel.id:
                raise ValueError("Choose separate event and announcement channels.")
            guild = getattr(interaction, "guild", None)
            if not guild or not guild.get_channel(event_channel.id) or not guild.get_channel(announcement_channel.id):
                raise ValueError("Choose channels in this server.")
            if not self.client:
                raise ValueError("SimGrid is not connected.")
            races = self._event_races.get(int(event))
            if races is None:
                detail = await asyncio.wait_for(self.client.get_championship(int(event)), timeout=1.5)
                races = self._upcoming_races(detail)
            if not races:
                raise ValueError("There are no upcoming rounds to configure.")
            first_race = races[0]
            event_classes = await self.client.list_event_classes(int(event))
        except ValueError as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return
        except (SimGridError, asyncio.TimeoutError, TypeError, KeyError):
            await interaction.followup.send(
                "Could not load the first round. Select the championship from autocomplete and try again.", ephemeral=True)
            return

        async def save(interaction, round_drafts):
            if not await self._is_manager(interaction):
                await interaction.followup.send("Only event managers can import championships.", ephemeral=True)
                return
            guild = getattr(interaction, "guild", None)
            if not guild or not guild.get_channel(event_channel.id) or not guild.get_channel(announcement_channel.id):
                await interaction.followup.send("The selected channels are no longer available in this server.", ephemeral=True)
                return
            try:
                await self._create_import(interaction, int(event), event_channel.id, announcement_channel.id,
                                          self._class_ids(classes), fixed_setup, round_drafts, first_race["id"], draft["class_colors"])
                return True
            except (SimGridError, ValueError, TypeError, KeyError) as error:
                await interaction.followup.send(f"Import could not be completed: {error}", ephemeral=True)
                return False
        label = next((str(item.get("name")) for item in self._events_cache if item.get("id") == int(event)),
                     f"LMU event {event}")
        drafts = []
        for race in races:
            track = race.get("track") or {}
            drafts.append({"id": int(race["id"]), "race_id": int(race["id"]),
                           "track": track.get("name") or track.get("in_game_name") or "Unknown track",
                           "starts_at": None, "weather": None, "configured": False})
        draft = {"kind": "import", "name": label, "class_colors": {},
                 "color_classes": [{"id": str(row["id"]), "name": row.get("display_name") or row.get("name") or str(row["id"])}
                                   for row in event_classes if isinstance(row, dict) and row.get("id") is not None]}
        wizard = EventWizard(self, interaction.user.id, drafts, draft, save)
        if len(draft["color_classes"]) > 1:
            await interaction.followup.send(
                "This event has multiple classes. Would you like to change their colors before setting weather?",
                view=ClassColorGate(wizard), ephemeral=True)
        else:
            await interaction.followup.send(embed=wizard.embed(), view=wizard, ephemeral=True)

    async def _create_import(self, interaction, event_id, event_channel_id, announcement_channel_id,
                             class_ids, fixed_setup, round_drafts, first_race_id, class_colors=None):
        if not self.client:
            raise ValueError("SimGrid is not connected.")
        selected = next((row for row in await self._fetch_events() if row["id"] == event_id), None)
        if selected is None:
            raise ValueError("Choose an unfinished championship from autocomplete.")
        detail = await self.client.get_championship(event_id)
        if self._is_completed(detail):
            raise ValueError("This championship has already finished.")
        races = self._upcoming_races(detail)
        if not races:
            raise ValueError("There are no upcoming rounds to configure.")
        if races[0]["id"] != first_race_id:
            raise ValueError("The first upcoming round changed. Run import again to configure the correct round.")
        if (len(round_drafts) != len(races)
                or {int(r["race_id"]) for r in round_drafts} != {int(r["id"]) for r in races}
                or any(not r["configured"] or r["weather"] is None for r in round_drafts)):
            raise ValueError("Upcoming rounds changed or weather is incomplete. Run import again.")
        if event_channel_id == announcement_channel_id:
            raise ValueError("Choose separate event and announcement channels.")
        try:
            await self.bot.database._conn.execute(
                "INSERT INTO simgrid_events (event_id,event_name,command_channel,announcement_channel,classes_json,start_time,fixed_setup) VALUES (?,?,?,?,?,?,?)",
                (event_id, selected["name"], event_channel_id, announcement_channel_id, json.dumps(class_ids),
                 DEFAULT_PRACTICE_MINUTE, int(fixed_setup))
            )
            for round_data in round_drafts:
                await self.bot.database._conn.execute(
                    "INSERT INTO simgrid_round_weather(event_id,race_id,weather_json) VALUES(?,?,?)",
                    (event_id, round_data["race_id"], json.dumps(round_data["weather"])))
            for class_id, color in (class_colors or {}).items():
                await self.bot.database._conn.execute(
                    "INSERT INTO simgrid_class_colors(event_id,championship_class_id,color) VALUES(?,?,?)",
                    (event_id, int(class_id), color))
            await self.bot.database._conn.commit()
        except sqlite3.Error:
            await self.bot.database._conn.rollback()
            raise
        await interaction.followup.send(
            "All round weather is saved. Enable the event to publish announcements, accept submissions and monitor round changes?",
            view=EnableEventView(self, event_id), ephemeral=True)

    async def _imported_event_autocomplete(self, interaction: discord.Interaction, current: str):
        if not await self._is_manager(interaction):
            return []
        async with self.bot.database._conn.execute(
            "SELECT event_id,event_name,command_channel FROM simgrid_events ORDER BY event_name"
        ) as cursor:
            rows = await cursor.fetchall()
        guild = getattr(interaction, "guild", None)
        return [app_commands.Choice(name=str(name)[:100], value=str(event_id))
                for event_id, name, channel_id in rows
                if guild and guild.get_channel(channel_id) and current.casefold() in str(name).casefold()][:25]

    async def _timezone_autocomplete(self, interaction: discord.Interaction, current: str):
        from zoneinfo import available_timezones
        zones = sorted(available_timezones(), key=lambda name: (name != "UTC", name))
        return [app_commands.Choice(name=name, value=name) for name in zones
                if current.casefold() in name.casefold()][:25]

    @group.command(name="create", description="Create a manual event or series")
    @app_commands.guild_only()
    @app_commands.autocomplete(timezone_name=_timezone_autocomplete)
    @app_commands.describe(mode="How rounds switch", timezone_name="Timezone for all scheduled dates and times",
                           classes=CLASS_DESCRIPTION)
    async def create(self, interaction: discord.Interaction, name: str, event_channel: discord.TextChannel,
                     announcement_channel: discord.TextChannel, classes: str, fixed_setup: bool,
                     mode: Literal["manual", "scheduled"], timezone_name: str = "UTC"):
        if not await self._is_manager(interaction):
            await interaction.response.send_message("Only event managers can create events.", ephemeral=True)
            return
        try:
            ids = self._class_ids(classes)
            if not name.strip() or len(name) > 100:
                raise ValueError("Enter an event name of up to 100 characters.")
            timezone_name = get_timezone(timezone_name or "UTC").key
            await self._check_channels(interaction, event_channel, announcement_channel)
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        draft = {"kind": "manual", "name": name.strip(), "classes": ids, "fixed_setup": fixed_setup,
                 "scheduled": mode == "scheduled", "end_time": None, "timezone_name": timezone_name,
                 "event_channel": event_channel, "announcement_channel": announcement_channel,
                 "class_colors": {}, "color_classes": [{"id": Classes(value).name, "name": Classes(value).name.replace('_', ' ')} for value in ids]}
        async def create_complete(interaction, rounds):
            try:
                await self._create_manual_from_draft(interaction, draft, rounds)
                return True
            except (sqlite3.Error, ValueError) as error:
                await interaction.followup.send(f"Event was not created: {error}", ephemeral=True)
                return False
        wizard = EventWizard(self, interaction.user.id, [], draft, create_complete)
        if len(draft["color_classes"]) > 1:
            await interaction.response.send_message(
                "This event has multiple classes. Would you like to change their colors before setting weather?",
                view=ClassColorGate(wizard), ephemeral=True)
        else:
            await interaction.response.send_message(embed=wizard.embed(), view=wizard, ephemeral=True)

    async def _create_manual_from_draft(self, interaction, draft, rounds):
        validate_schedule([{"starts_at": r["starts_at"]} for r in rounds],
                          draft["scheduled"], draft["end_time"])
        if any(not r["configured"] or r["weather"] is None for r in rounds):
            raise ValueError("Save the weather for every round first.")
        await self._check_channels(interaction, draft["event_channel"], draft["announcement_channel"])
        conn = self.bot.database._conn
        try:
            async with conn.execute(
                "UPDATE manual_event_id_sequence SET next_id=next_id-1 WHERE id=1 RETURNING next_id"
            ) as cursor:
                event_id = (await cursor.fetchone())[0]
            await conn.execute("INSERT INTO simgrid_events(event_id,event_name,command_channel,announcement_channel,"
                               "classes_json,start_time,fixed_setup) VALUES(?,?,?,?,?,?,?)",
                               (event_id, draft["name"], draft["event_channel"].id, draft["announcement_channel"].id,
                                json.dumps(draft["classes"]), DEFAULT_PRACTICE_MINUTE, int(draft["fixed_setup"])))
            await conn.execute("INSERT INTO manual_event_settings(event_id,scheduled,end_time,timezone_name) VALUES(?,?,?,?)",
                               (event_id, int(draft["scheduled"]), draft["end_time"], draft.get("timezone_name", "UTC")))
            for car_class, color in draft.get("class_colors", {}).items():
                await conn.execute("INSERT INTO simgrid_car_class_colors(event_id,car_class,color) VALUES(?,?,?)",
                                   (event_id, car_class, color))
            for round_data in rounds:
                await conn.execute("INSERT INTO manual_event_rounds(event_id,race_id,track,starts_at) VALUES(?,?,?,?)",
                                   (event_id, round_data["id"], round_data["track"], round_data["starts_at"]))
                await conn.execute("INSERT INTO simgrid_round_weather(event_id,race_id,weather_json) VALUES(?,?,?)",
                                   (event_id, round_data["id"], json.dumps(round_data["weather"])))
            await conn.commit()
        except sqlite3.Error:
            await conn.rollback()
            raise
        await self._manual_editor(interaction, event_id)
        return True

    async def _check_channels(self, interaction, event_channel, announcement_channel, exclude=None):
        if event_channel.id == announcement_channel.id:
            raise ValueError("Choose separate event and announcement channels.")
        guild = interaction.guild
        if not guild or not guild.get_channel(event_channel.id) or not guild.get_channel(announcement_channel.id):
            raise ValueError("Choose channels in this server.")
        if exclude is None:
            return
        async with self.bot.database._conn.execute(
            "SELECT 1 FROM simgrid_events WHERE enabled=1 AND event_id<>? AND "
            "EXISTS (SELECT 1 FROM simgrid_events WHERE event_id=? AND enabled=1) AND "
            "(command_channel IN (?,?) OR announcement_channel IN (?,?))",
            (exclude, exclude, event_channel.id, announcement_channel.id, event_channel.id, announcement_channel.id)
        ) as cursor:
            if await cursor.fetchone():
                raise ValueError("Another enabled event uses one of those channels.")

    @group.command(name="edit", description="Open the event editing menu")
    @app_commands.guild_only()
    @app_commands.autocomplete(event=_imported_event_autocomplete)
    async def edit(self, interaction: discord.Interaction, event: str):
        if not event.lstrip("-").isdecimal() or not await self._can_manage_event(interaction, int(event)):
            await interaction.response.send_message("You cannot edit this event.", ephemeral=True)
            return
        data = await self._event_menu_settings(int(event))
        await interaction.response.send_message(
            f"**{discord.utils.escape_markdown(data['name'])}**\n"
            f"Classes: {data['classes']} · Fixed setup: {'Yes' if data['fixed_setup'] else 'No'}",
            view=EditMenu(self, int(event), interaction.user.id), ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())

    @group.command(name="info", description="Show all saved configuration for an event")
    @app_commands.guild_only()
    @app_commands.autocomplete(event=_imported_event_autocomplete)
    async def info(self, interaction: discord.Interaction, event: str):
        if not event.lstrip("-").isdecimal() or not await self._can_manage_event(interaction, int(event)):
            await interaction.response.send_message("You cannot view this event.", ephemeral=True)
            return

        event_id = int(event)
        conn = self.bot.database._conn
        async with conn.execute(
            "SELECT event_name,command_channel,announcement_channel,announcement_message,active_race_id,active_track,"
            "classes_json,eligible_cars_json,fixed_setup,start_time,weather_json,weather_ready,enabled,last_error "
            "FROM simgrid_events WHERE event_id=?", (event_id,)
        ) as cursor:
            row = await cursor.fetchone()
        if not row:
            await interaction.response.send_message("That event no longer exists.", ephemeral=True)
            return

        (name, command_channel, announcement_channel, announcement_message, active_race, active_track,
         classes_json, eligible_cars_json, fixed_setup, start_time, weather_json, weather_ready, enabled, last_error) = row
        manual = await get_manual(conn, event_id)
        channel = lambda channel_id: f"<#{channel_id}>" if channel_id else "Not set"
        classes = json.loads(classes_json or "[]")
        if manual:
            class_names = [Classes(value).name.replace("_", " ") for value in classes]
        else:
            class_names = [str(value) for value in classes]

        embed = discord.Embed(title=f"Event configuration · {name}", color=discord.Color.blurple())
        embed.add_field(name="Event", value=f"ID: `{event_id}`\nType: {'Manual' if manual else 'SimGrid'}\nStatus: {'Enabled' if enabled else 'Disabled'}\nAnnouncement message: `{announcement_message or 'None'}`", inline=True)
        embed.add_field(name="Channels", value=f"Event: {channel(command_channel)}\nAnnouncements: {channel(announcement_channel)}", inline=True)
        embed.add_field(name="Session", value=f"Start time: {f'{start_time // 60:02d}:{start_time % 60:02d}' if start_time is not None else 'Not set'}\nFixed setup: {'Yes' if fixed_setup else 'No'}\nActive round: {active_race or 'None'} · {active_track or 'No track'}\nWeather ready: {'Yes' if weather_ready else 'No'}", inline=False)
        embed.add_field(name="Allowed classes", value=", ".join(class_names) or "None configured", inline=False)
        if eligible_cars_json:
            try:
                eligible_cars = json.loads(eligible_cars_json)
            except (TypeError, json.JSONDecodeError):
                eligible_cars = eligible_cars_json
            cars_text = ", ".join(map(str, eligible_cars)) if isinstance(eligible_cars, list) else str(eligible_cars)
            embed.add_field(name="Eligible cars", value=cars_text[:1024] or "None configured", inline=False)

        if manual:
            zone = manual["timezone_name"] or "UTC"
            end = f"<t:{manual['end_time']}:F> ({zone})" if manual["end_time"] is not None else "No end date"
            override = f"Round {manual['override_race_id']}" if manual["override_race_id"] is not None else "None"
            embed.add_field(name="Manual series", value=(
                f"Scheduled: {'Yes' if manual['scheduled'] else 'No'}\nTimezone: {zone}\nEnd: {end}\n"
                f"Finished: {'Yes' if manual['finished'] else 'No'}\nRound override: {override}"
            ), inline=False)
            round_lines = []
            for round_info in manual["rounds"]:
                starts = f"<t:{round_info['starts_at']}:F> ({zone})" if round_info["starts_at"] is not None else "No start time"
                weather = round_info["weather_json"] or "Not configured"
                if len(weather) > 220:
                    weather = weather[:217] + "..."
                round_lines.append(f"**Round {round_info['race_id']} · {round_info['track']}**\nStarts: {starts}\nWeather: `{weather}`")
            round_groups = []
            current_group = ""
            for line in round_lines or ["No rounds configured"]:
                addition = ("\n\n" if current_group else "") + line
                if len(current_group) + len(addition) > 950:
                    round_groups.append(current_group)
                    current_group = line
                else:
                    current_group += addition
            if current_group:
                round_groups.append(current_group)
            for index, group_text in enumerate(round_groups[:12]):
                embed.add_field(name="Rounds and weather" if index == 0 else "Rounds and weather (continued)",
                                value=group_text, inline=False)
            if len(round_groups) > 12:
                embed.add_field(name="Rounds and weather", value=f"Additional rounds omitted from this summary: {len(round_lines) - sum(group.count('**Round ') for group in round_groups[:12])}", inline=False)
        else:
            async with conn.execute(
                "SELECT race_id,weather_json FROM simgrid_round_weather WHERE event_id=? ORDER BY race_id", (event_id,)
            ) as cursor:
                configured_weather = await cursor.fetchall()
            if configured_weather:
                weather_lines = []
                for race_id, saved_weather in configured_weather:
                    summary = saved_weather if len(saved_weather) <= 180 else saved_weather[:177] + "..."
                    weather_lines.append(f"Round `{race_id}`: `{summary}`")
                embed.add_field(name="Saved round weather", value="\n".join(weather_lines)[:1024], inline=False)
            elif weather_json:
                summary = weather_json if len(weather_json) <= 900 else weather_json[:897] + "..."
                embed.add_field(name="Session weather", value=f"```json\n{summary}\n```", inline=False)

        async with conn.execute(
            "SELECT championship_class_id,color FROM simgrid_class_colors WHERE event_id=? ORDER BY championship_class_id", (event_id,)
        ) as cursor:
            class_colors = await cursor.fetchall()
        async with conn.execute(
            "SELECT car_class,color FROM simgrid_car_class_colors WHERE event_id=? ORDER BY car_class", (event_id,)
        ) as cursor:
            car_colors = await cursor.fetchall()
        color_lines = [f"Class `{class_id}`: `{color}`" for class_id, color in class_colors]
        color_lines.extend(f"{car_class}: `{color}`" for car_class, color in car_colors)
        if color_lines:
            embed.add_field(name="Custom class colors", value="\n".join(color_lines)[:1024], inline=False)
        if last_error:
            embed.add_field(name="Last error", value=str(last_error)[:1024], inline=False)

        await interaction.response.send_message(embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @group.command(name="status", description="Enable or disable an event")
    @app_commands.guild_only()
    @app_commands.autocomplete(event=_imported_event_autocomplete)
    async def status(self, interaction: discord.Interaction, event: str):
        if not event.lstrip("-").isdecimal() or not await self._can_manage_event(interaction, int(event)):
            await interaction.response.send_message("You cannot manage this event.", ephemeral=True)
            return
        data = await self._event_menu_settings(int(event))
        await interaction.response.send_message(
            f"**{discord.utils.escape_markdown(data['name'])}** is {'enabled' if data['enabled'] else 'disabled'}.",
            view=StatusMenu(self, int(event), interaction.user.id, data["enabled"]), ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())

    async def _event_menu_settings(self, event_id):
        async with self.bot.database._conn.execute(
            "SELECT event_name,classes_json,fixed_setup,enabled FROM simgrid_events WHERE event_id=?", (event_id,)
        ) as cursor:
            row = await cursor.fetchone()
        if not row:
            raise ValueError("Event no longer exists.")
        manual = await get_manual(self.bot.database._conn, event_id)
        return {"name": row[0], "classes": ", ".join(Classes(v).name for v in json.loads(row[1])),
                "fixed_setup": bool(row[2]), "enabled": bool(row[3]),
                "scheduled": bool(manual and manual["scheduled"] and not manual["finished"]),
                "end_time": manual["end_time"] if manual else None}

    async def _show_round_menu(self, interaction, event_id, requester_id):
        try:
            manual = await get_manual(self.bot.database._conn, event_id)
            async with self.bot.database._conn.execute(
                "SELECT active_race_id,enabled FROM simgrid_events WHERE event_id=?", (event_id,)
            ) as cursor:
                active, enabled = await cursor.fetchone()
            rounds = []
            if manual:
                if not manual["finished"]:
                    for r in manual["rounds"]:
                        current = r["race_id"] == active
                        if r["race_id"] > manual["last_started"] or current:
                            rounds.append({"id": r["race_id"], "track": r["track"],
                                           "label": f"Round {r['race_id']} · {r['track']}" + (" (current)" if current else ""),
                                           "editable_details": not current and r["race_id"] > manual["last_started"]})
            else:
                if not self.client:
                    raise ValueError("SimGrid is not connected.")
                detail = await self.client.get_championship(event_id)
                upcoming = self._upcoming_races(detail)
                if active:
                    ordered = sorted((r for r in detail.get("races", []) if isinstance(r, dict) and r.get("id") is not None),
                                     key=lambda r: r.get("starts_at") or "9999")
                    current = next((dict(r, _round_number=i) for i, r in enumerate(ordered, 1)
                                    if r["id"] == active and r.get("ended") is False), None)
                    if current and not any(r["id"] == active for r in upcoming):
                        upcoming.insert(0, current)
                for r in upcoming:
                    track = (r.get("track") or {}).get("name") or (r.get("track") or {}).get("in_game_name") or "Unknown track"
                    rounds.append({"id": int(r["id"]), "track": track,
                                   "label": f"Round {r['_round_number']} · {track}" + (" (current)" if r["id"] == active else ""),
                                   "editable_details": False})
            await interaction.followup.send("Choose a round to edit." if rounds else "No editable rounds are available.",
                view=RoundMenu(self, event_id, requester_id, rounds, bool(manual and not manual["finished"])), ephemeral=True)
        except (SimGridError, ValueError, TypeError, KeyError) as error:
            await interaction.followup.send(f"Could not load rounds: {error}", ephemeral=True)

    async def _show_round_weather(self, interaction, event_id, race_id):
        try:
            conn = self.bot.database._conn
            manual = await get_manual(conn, event_id)
            async with conn.execute("SELECT active_race_id,enabled FROM simgrid_events WHERE event_id=?", (event_id,)) as cursor:
                active, enabled = await cursor.fetchone()
            current = active == race_id
            if manual:
                row = next((r for r in manual["rounds"] if r["race_id"] == race_id), None)
                if not row or manual["finished"] or (race_id <= manual["last_started"] and not current):
                    raise ValueError("That round is historical or unavailable.")
                track, number = row["track"], race_id
            else:
                if not self.client:
                    raise ValueError("SimGrid is not connected.")
                detail = await self.client.get_championship(event_id)
                row = next((r for r in self._upcoming_races(detail) if r["id"] == race_id), None)
                if row:
                    number = row["_round_number"]
                elif current:
                    ordered = sorted((r for r in detail.get("races", []) if isinstance(r, dict) and r.get("id") is not None),
                                     key=lambda r: r.get("starts_at") or "9999")
                    number, row = next(((i, r) for i, r in enumerate(ordered, 1)
                                        if r["id"] == race_id and r.get("ended") is False), (None, None))
                else:
                    number = None
                if not row:
                    raise ValueError("That round is historical or unavailable.")
                track = (row.get("track") or {}).get("name") or (row.get("track") or {}).get("in_game_name") or "Unknown track"
            async with conn.execute("SELECT weather_json FROM simgrid_round_weather WHERE event_id=? AND race_id=?",
                                    (event_id, race_id)) as cursor:
                saved = await cursor.fetchone()
            previous = json.loads(saved[0]) if saved else None
            async with conn.execute("SELECT start_time FROM simgrid_events WHERE event_id=?", (event_id,)) as cursor:
                time_row = await cursor.fetchone()
            fallback_tod = time_row[0] if time_row else DEFAULT_TOD
            active_row = await self._weather_event(event_id) if current else None
            if current and not previous and active_row and active_row[4]:
                previous = json.loads(active_row[4])[0]

            async def save(click, weather):
                if not await self._can_manage_event(click, event_id):
                    await click.followup.send("You cannot edit this event.", ephemeral=True)
                    return False
                try:
                    if current:
                        if not manual:
                            latest = await self.client.get_championship(event_id)
                            if not any(isinstance(r, dict) and r.get("id") == race_id and r.get("ended") is False
                                       for r in latest.get("races", [])):
                                raise ValueError("The active round has ended.")
                        if not await self._save_weather(event_id, race_id, active_row[4], active_row[5], weather):
                            raise ValueError("The active round changed. Open the editor again.")
                        await self._store_round_weather(event_id, race_id, weather)
                    elif manual:
                        latest = await get_manual(conn, event_id)
                        latest_row = next((r for r in latest["rounds"] if r["race_id"] == race_id), None) if latest else None
                        if not latest_row or (latest_row["track"], latest_row["starts_at"]) != (row["track"], row["starts_at"]):
                            raise ValueError("Round details changed. Open the editor again.")
                        await self._save_manual_round(event_id, race_id, row["track"], row["starts_at"], weather)
                    else:
                        latest = await self.client.get_championship(event_id)
                        if not any(r["id"] == race_id for r in self._upcoming_races(latest)):
                            raise ValueError("That round is no longer upcoming.")
                        await self._store_round_weather(event_id, race_id, weather)
                    await click.followup.send("Round weather saved.", ephemeral=True)
                    return True
                except (SimGridError, ValueError, sqlite3.Error) as error:
                    await click.followup.send(str(error), ephemeral=True)
                    return False
            menu = WeatherMenu(self, interaction.user.id, f"Round {number}", track, save, previous,
                               fallback_tod)
            await interaction.followup.send(embed=menu.embed(), view=menu, ephemeral=True)
        except (SimGridError, ValueError, TypeError, KeyError) as error:
            await interaction.followup.send(f"Could not load weather: {error}", ephemeral=True)

    async def _edit_settings(self, interaction: discord.Interaction, event: str, name: str | None = None,
                   event_channel: discord.TextChannel | None = None,
                   announcement_channel: discord.TextChannel | None = None,
                   classes: str | None = None, fixed_setup: bool | None = None, end_utc: str | None = None):
        if not event.lstrip("-").isdecimal() or not await self._can_manage_event(interaction, int(event)):
            await interaction.response.send_message("You cannot edit this event.", ephemeral=True)
            return
        conn, event_id = self.bot.database._conn, int(event)
        async with conn.execute("SELECT event_name,command_channel,announcement_channel,classes_json,fixed_setup "
                                "FROM simgrid_events WHERE event_id=?", (event_id,)) as cursor:
            row = await cursor.fetchone()
        try:
            if name is not None and (not name.strip() or len(name) > 100):
                raise ValueError("Enter an event name of up to 100 characters.")
            ec = event_channel or interaction.guild.get_channel(row[1])
            ac = announcement_channel or interaction.guild.get_channel(row[2])
            if not ec or not ac:
                raise ValueError("Select replacement channels.")
            await self._check_channels(interaction, ec, ac, event_id)
            ids = json.dumps(self._class_ids(classes)) if classes is not None else row[3]
            end = None
            if end_utc is not None:
                settings = await get_manual(conn, event_id)
                if (not settings or not settings["scheduled"] or settings["finished"]
                        or (settings["end_time"] is not None and settings["end_time"] <= time.time())):
                    raise ValueError("Only unfinished scheduled manual events have an editable end time.")
                end = parse_utc(end_utc)
                starts = [r["starts_at"] for r in settings["rounds"] if r["starts_at"] is not None]
                if end <= time.time() or (starts and end <= max(starts)):
                    raise ValueError("The end must be in the future and after the last round starts.")
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        if ac.id != row[2]:
            await self._delete_announcement(event_id)
        await conn.execute("UPDATE simgrid_events SET event_name=?,command_channel=?,announcement_channel=?,"
                           "classes_json=?,fixed_setup=? WHERE event_id=?",
                           (name.strip() if name else row[0], ec.id, ac.id, ids,
                            int(fixed_setup) if fixed_setup is not None else row[4], event_id))
        if end is not None:
            await conn.execute("UPDATE manual_event_settings SET end_time=? WHERE event_id=?", (end, event_id))
        await conn.commit()
        message = (f"Fixed setup is now {'enabled' if fixed_setup else 'disabled'}."
                   if fixed_setup is not None else "Event settings updated.")
        await interaction.response.send_message(message, ephemeral=True)

    async def _edit_manual_round(self, interaction: discord.Interaction, event: str, round_number: int):
        if not event.lstrip("-").isdecimal() or not await self._can_manage_event(interaction, int(event)):
            await interaction.response.send_message("You cannot edit this event.", ephemeral=True)
            return
        settings = await get_manual(self.bot.database._conn, int(event))
        if not settings:
            await interaction.response.send_message("Use the rounds menu to edit imported weather.", ephemeral=True)
            return
        row = next((r for r in settings["rounds"] if r["race_id"] == round_number), None)
        if not row or settings["finished"] or round_number <= settings["last_started"]:
            await interaction.response.send_message("This round is unavailable or historical.", ephemeral=True)
            return
        await interaction.response.send_message("Select the track for this round.", ephemeral=True,
                                                view=TrackPicker(self, int(event), round_number))

    async def _set_event_disabled(self, event_id):
        async with self._sync_locks.setdefault(event_id, asyncio.Lock()):
            await self.bot.database._conn.execute(
                "UPDATE simgrid_events SET enabled=0,weather_ready=0 WHERE event_id=?", (event_id,))
            await self.bot.database._conn.commit()
            await self._delete_announcement(event_id)

    @group.command(name="delete", description="Delete a local imported or manual event and its event laps")
    @app_commands.guild_only()
    @app_commands.autocomplete(event=_imported_event_autocomplete)
    async def delete(self, interaction: discord.Interaction, event: str):
        if not event.lstrip("-").isdecimal() or not await self._can_manage_event(interaction, int(event)):
            await interaction.response.send_message("You cannot delete this event.", ephemeral=True)
            return
        async with self.bot.database._conn.execute(
            "SELECT event_name FROM simgrid_events WHERE event_id=?", (int(event),)
        ) as cursor:
            row = await cursor.fetchone()
        if not row:
            await interaction.response.send_message("This event no longer exists.", ephemeral=True)
            return
        await interaction.response.send_message(
            f"Remove **{discord.utils.escape_markdown(row[0])}** from the Times Bot?",
            view=DeleteEventView(self, int(event), interaction.user.id), ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())

    @group.command(name="advance", description="Advance a manually controlled series to its next round")
    @app_commands.guild_only()
    @app_commands.autocomplete(event=_imported_event_autocomplete)
    async def advance(self, interaction: discord.Interaction, event: str):
        if not event.lstrip("-").isdecimal() or not await self._can_manage_event(interaction, int(event)):
            await interaction.response.send_message("You cannot advance this event.", ephemeral=True)
            return
        event_id = int(event)
        await interaction.response.defer(ephemeral=True)
        async with self._sync_locks.setdefault(event_id, asyncio.Lock()):
            settings = await get_manual(self.bot.database._conn, event_id)
            async with self.bot.database._conn.execute(
                "SELECT enabled FROM simgrid_events WHERE event_id=?", (event_id,)) as cursor:
                enabled = (await cursor.fetchone())[0]
            if not settings or settings["scheduled"] or not enabled or settings["finished"]:
                await interaction.followup.send("Only enabled, manually controlled series can be advanced.", ephemeral=True)
                return
            next_round = next((r for r in settings["rounds"] if r["race_id"] > settings["last_started"]), None)
            if not next_round:
                await interaction.followup.send("There are no remaining rounds to advance to.", ephemeral=True)
                return
            await self.bot.database._conn.execute(
                "UPDATE manual_event_settings SET last_started=?,override_race_id=NULL,override_until=NULL WHERE event_id=?",
                (next_round["race_id"], event_id))
            await self.bot.database._conn.commit()
            await self._sync_manual(event_id, await get_manual(self.bot.database._conn, event_id))
        await interaction.followup.send(f"Advanced to round {next_round['race_id']}.", ephemeral=True)

    @group.command(name="finish", description="Finish a manual event and remove its announcement")
    @app_commands.guild_only()
    @app_commands.autocomplete(event=_imported_event_autocomplete)
    async def finish(self, interaction: discord.Interaction, event: str):
        if not event.lstrip("-").isdecimal() or not await self._can_manage_event(interaction, int(event)):
            await interaction.response.send_message("You cannot finish this event.", ephemeral=True)
            return
        event_id = int(event)
        if not await get_manual(self.bot.database._conn, event_id):
            await interaction.response.send_message("Imported events finish through SimGrid.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        async with self._sync_locks.setdefault(event_id, asyncio.Lock()):
            await self.bot.database._conn.execute("UPDATE manual_event_settings SET finished=1 WHERE event_id=?", (event_id,))
            await self.bot.database._conn.execute("UPDATE simgrid_events SET enabled=0,weather_ready=0,"
                                                  "active_race_id=NULL,active_track=NULL,weather_json=NULL WHERE event_id=?", (event_id,))
            await self.bot.database._conn.commit()
            await self._delete_announcement(event_id)
        await interaction.followup.send("Event finished. Its recorded results were kept.", ephemeral=True)

    @group.command(name="publish", description="Publish generated event information to its announcement channel")
    @app_commands.guild_only()
    @app_commands.autocomplete(event=_imported_event_autocomplete)
    async def publish(self, interaction: discord.Interaction, event: str):
        if not event.lstrip("-").isdecimal() or not await self._can_manage_event(interaction, int(event)):
            await interaction.response.send_message("You cannot publish this event.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        event_id = int(event)
        try:
            async with self.bot.database._conn.execute(
                "SELECT event_name,active_race_id FROM simgrid_events WHERE event_id=?", (event_id,)) as cursor:
                name, active = await cursor.fetchone()
            settings = await get_manual(self.bot.database._conn, event_id)
            if settings:
                if settings["finished"] or not settings["rounds"]:
                    raise ValueError("This event has no available rounds.")
                race = next((r for r in settings["rounds"] if r["race_id"] == active), settings["rounds"][0])
                weather = json.loads(race["weather_json"]) if race["weather_json"] else None
                await self._publish(event_id, {"name": name}, {"id": race["race_id"], "track": {"name": race["track"]}}, weather)
            else:
                if not self.client:
                    raise ValueError("SimGrid is not connected.")
                detail = await self.client.get_championship(event_id)
                if self._is_completed(detail):
                    raise ValueError("This event has finished.")
                race = next((r for r in detail.get("races", []) if r["id"] == active), None)
                race = race or next(iter(self._upcoming_races(detail)), None)
                if not race:
                    raise ValueError("No available round to publish.")
                async with self.bot.database._conn.execute(
                    "SELECT weather_json FROM simgrid_round_weather WHERE event_id=? AND race_id=?",
                    (event_id, race["id"])) as cursor:
                    saved = await cursor.fetchone()
                await self._publish(event_id, detail, race, json.loads(saved[0]) if saved else None)
            await interaction.followup.send("Event information published.", ephemeral=True)
        except (ValueError, SimGridError, discord.HTTPException) as error:
            await interaction.followup.send(f"Could not publish: {error}", ephemeral=True)


    async def _configure_event(self, interaction: discord.Interaction, event: str):
        if not event.lstrip("-").isdecimal() or not await self._can_manage_event(interaction, int(event)):
            await interaction.response.send_message("You cannot edit this event.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            if await get_manual(self.bot.database._conn, int(event)):
                await self._manual_editor(interaction, int(event))
                return
            if not self.client:
                raise ValueError("SimGrid is not connected.")
            detail = await self.client.get_championship(int(event))
            races = self._upcoming_races(detail)
            if not races:
                raise ValueError("There are no upcoming rounds to configure.")
            async with self.bot.database._conn.execute(
                "SELECT race_id,weather_json FROM simgrid_round_weather WHERE event_id=?", (int(event),)
            ) as cursor:
                saved = {row[0]: json.loads(row[1]) for row in await cursor.fetchall()}
            drafts = []
            for race in races:
                track = race.get("track") or {}
                weather = saved.get(race["id"])
                drafts.append({"id": int(race["id"]), "race_id": int(race["id"]),
                               "track": track.get("name") or track.get("in_game_name") or "Unknown track",
                               "starts_at": None, "weather": weather, "configured": weather is not None})
            async with self.bot.database._conn.execute(
                "SELECT event_name,start_time FROM simgrid_events WHERE event_id=?", (int(event),)
            ) as cursor:
                row = await cursor.fetchone()
            async def complete(click, configured_rounds):
                try:
                    latest = self._upcoming_races(await self.client.get_championship(int(event)))
                    if {r["race_id"] for r in configured_rounds} != {r["id"] for r in latest}:
                        raise ValueError("The upcoming rounds changed. Reopen /event edit.")
                    for round_data in configured_rounds:
                        await self.bot.database._conn.execute(
                            "INSERT INTO simgrid_round_weather(event_id,race_id,weather_json) VALUES(?,?,?) "
                            "ON CONFLICT(event_id,race_id) DO UPDATE SET weather_json=excluded.weather_json",
                            (int(event), round_data["race_id"], json.dumps(round_data["weather"])))
                    await self.bot.database._conn.commit()
                    await click.followup.send(
                        "Round weather saved. Enable the event to publish announcements and accept submissions?",
                        view=EnableEventView(self, int(event)), ephemeral=True)
                except (SimGridError, ValueError, sqlite3.Error) as error:
                    await self.bot.database._conn.rollback()
                    await click.followup.send(f"Could not save round weather: {error}", ephemeral=True)
            wizard = EventWizard(self, interaction.user.id, drafts,
                                 {"kind": "import", "name": row[0] if row else f"Event {event}",
                                  "start_time": row[1] if row else DEFAULT_TOD}, complete)
            await interaction.followup.send(embed=wizard.embed(), view=wizard, ephemeral=True)
        except (SimGridError, ValueError, TypeError, KeyError, AttributeError) as error:
            await interaction.followup.send(f"Could not load the rounds: {error}", ephemeral=True)



    @group.command(name="set_token", description="Set the community API token (owner only)")
    async def set_token(self, interaction: discord.Interaction):
        if str(interaction.user.id) != os.getenv("OWNER_ID"):
            await interaction.response.send_message("Only the bot owner can set the token.", ephemeral=True)
            return
        await interaction.response.send_modal(TokenModal(self))


async def setup(bot):
    await bot.add_cog(SimGrid(bot))
