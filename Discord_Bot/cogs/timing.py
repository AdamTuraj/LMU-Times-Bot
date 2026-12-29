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
import ast
import json
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from utils.database import DatabaseError
from utils.image_handler import class_key, format_data as format_data_image, gen_image
from utils.types import Classes, Tracks, WeatherConditions
from utils.track_groups import global_tracks

if TYPE_CHECKING:
    from bot import DiscordBot

logger = logging.getLogger(__name__)

CLASS_CHOICES = [app_commands.Choice(name=c.name.replace("_", " "), value="GT3" if c is Classes.LMGT3 else c.name)
                 for c in Classes]
VALID_CLASSES = {choice.value for choice in CLASS_CHOICES}


def configured_weather_label(raw) -> str:
    """Format the configured weather snapshot for a lap."""
    try:
        if isinstance(raw, str):
            try:
                value = json.loads(raw)
            except json.JSONDecodeError:
                value = ast.literal_eval(raw)
        else:
            value = raw
        if isinstance(value, list):
            value = value[0] if value else None
        if not isinstance(value, dict):
            return "—"
        condition = value.get("condition", value.get("Sky"))
        parts = []
        if condition is not None:
            try:
                parts.append(WeatherConditions(int(condition)).name.replace("_", " ").title())
            except (ValueError, TypeError):
                parts.append(str(condition).replace("_", " ").title())
        temperature = value.get("temperature", value.get("Temperature"))
        rain = value.get("rain", value.get("RainChance"))
        if temperature is not None:
            parts.append(f"{temperature:g}°C" if isinstance(temperature, (int, float)) else f"{temperature}°C")
        if rain is not None:
            parts.append(f"{rain:g}% rain" if isinstance(rain, (int, float)) else f"{rain}% rain")
        return " · ".join(parts) or "—"
    except (ValueError, TypeError, SyntaxError):
        return "—"


def best_times_image(rows):
    """Render configured weather alongside each best lap."""
    rows = sorted(rows, key=lambda row: row["lap_time"])
    data = format_data_image([dict(row) for row in rows], True)
    weather = [configured_weather_label(row.get("configured_weather")) for row in rows]
    return gen_image(data, True, extra_columns=[("Weather", weather)])


async def autocomplete_track(interaction: discord.Interaction, current: str):
    query = current.casefold()
    return [
        app_commands.Choice(name=track.name.replace("_", " ").title(), value=track.value)
        for track in global_tracks()
        if query in track.name.replace("_", " ").casefold() or query in track.value.casefold()
    ][:25]


def _track_name(track: str) -> str:
    match = next((item for item in Tracks if item.value == track), None)
    return match.name.replace("_", " ").title() if match else track


class Timing(commands.Cog):
    """Cog for timing-related commands."""

    def __init__(self, bot: "DiscordBot") -> None:
        self.bot = bot
        logger.info("Timing cog initialized")

    @app_commands.command(name="my_times", description="Show your all-time best laps by track and class")
    @app_commands.autocomplete(track=autocomplete_track)
    @app_commands.rename(car_class="class")
    @app_commands.choices(car_class=CLASS_CHOICES)
    async def my_times(self, interaction: discord.Interaction, track: str, car_class: str) -> None:
        await interaction.response.defer()
        if car_class not in VALID_CLASSES:
            await interaction.followup.send("Select a valid class.", ephemeral=True)
            return
        if track not in {item.value for item in Tracks}:
            await interaction.followup.send("Select a track from the suggestions.", ephemeral=True)
            return
        try:
            laps = await self.bot.database.get_all_time_laps(track, str(interaction.user.id), car_class)
            if not laps:
                await interaction.followup.send("No personal bests found for that class.")
                return
            image = best_times_image(laps)
            title = f"Your best times · {_track_name(track)} · {car_class}"
            await interaction.followup.send(title, file=discord.File(image, filename="my-times.png"),
                                            allowed_mentions=discord.AllowedMentions.none())
        except DatabaseError:
            await interaction.followup.send("Could not load all-time laps.", ephemeral=True)

    @app_commands.command(name="all_time", description="Show all-time best laps on a track")
    @app_commands.autocomplete(track=autocomplete_track)
    @app_commands.rename(car_class="class")
    @app_commands.choices(car_class=CLASS_CHOICES)
    async def all_time(self, interaction: discord.Interaction, track: str, car_class: str) -> None:
        await interaction.response.defer()
        if car_class not in VALID_CLASSES:
            await interaction.followup.send("Select a valid class.", ephemeral=True)
            return
        if track not in {item.value for item in Tracks}:
            await interaction.followup.send("Select a track from the suggestions.", ephemeral=True)
            return
        try:
            laps = await self.bot.database.get_all_time_laps(track, car_class=car_class)
            if not laps:
                await interaction.followup.send("No all-time laps found for this track and class.")
                return
            image = best_times_image(laps[:10])
            await interaction.followup.send(f"All-time top 10 · {_track_name(track)} · {car_class}",
                                            file=discord.File(image, filename="all-time.png"),
                                            allowed_mentions=discord.AllowedMentions.none())
        except DatabaseError:
            await interaction.followup.send("Could not load all-time laps.", ephemeral=True)

    @app_commands.command()
    async def times(self, interaction: discord.Interaction) -> None:
        """Get the best lap times for this channel's configured track."""
        await interaction.response.defer()
        
        logger.debug(
            "User %s requested times in channel %s",
            interaction.user.id,
            interaction.channel.id,
        )

        try:
            event_data = await self.bot.database.get_simgrid_channel_laps(interaction.channel.id)
            if event_data is not None:
                event_name, event_track, laps = event_data
                if not laps:
                    await interaction.followup.send("No lap times recorded for this round yet.", ephemeral=True)
                    return
                laps.sort(key=lambda row: row["lap_time"])
                best = {}
                for lap in laps:
                    key = class_key(lap, championship_classes=True)
                    best[key] = min(best.get(key, lap["lap_time"]), lap["lap_time"])
                image = gen_image(format_data_image(laps, True, championship_classes=True), True,
                                  class_colors=[row.get("class_color") for row in laps],
                                  sector_groups=[class_key(row, True) for row in laps],
                                  fastest_laps=[row["lap_time"] == best[class_key(row, True)] for row in laps])
                await interaction.followup.send(
                    f"Best times for **{event_name}** — **{_track_name(event_track)}**",
                    file=discord.File(filename="leaderboard.png", fp=image),
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                return
            track, show_technical = await self.bot.database.get_active_track_by_channel(
                interaction.channel.id
            )

            if not track:
                await interaction.followup.send(
                    "No leaderboard is configured for this channel.",
                    ephemeral=True,
                )
                return
            
            track_enum = next((t for t in Tracks if t.value == track), None) # Track is the value of enum
            track_name = track_enum.name.replace("_", " ").title() if track_enum else track

            lap_times = await self.bot.database.get_lap_times(track)

            if not lap_times:
                await interaction.followup.send(
                    f"No lap times recorded for **{track_name}** yet.",
                    ephemeral=True,
                )
                return
    
            data = format_data_image(lap_times, show_technical)
            image = gen_image(data, show_technical)

            logger.info(
                "Displayed %d lap times for track %s to user %s",
                len(lap_times),
                track_name,
                interaction.user.id,
            )

            await interaction.followup.send(
                f"Here are the best times for **{track_name}**!",
                file=discord.File(filename=f"{track_name}.png", fp=image),
            )

        except DatabaseError as e:
            logger.error("Database error fetching times: %s", e)
            await interaction.followup.send(
                "An error occurred while fetching lap times. Please try again later.",
                ephemeral=True,
            )
        except Exception as e:
            logger.exception("Unexpected error in times command: %s", e)
            await interaction.followup.send(
                "An unexpected error occurred.",
                ephemeral=True,
            )


async def setup(bot: commands.Bot) -> None:
    """Load the Timing cog."""
    await bot.add_cog(Timing(bot))
