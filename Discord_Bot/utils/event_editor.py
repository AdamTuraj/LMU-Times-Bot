"""Discord controls for building manual events one round at a time."""

import json

import discord

from utils.manual_events import format_local_time, get_manual, parse_local_time
from utils.types import Tracks
from utils.track_groups import manual_tracks


class EditorView(discord.ui.View):
    def __init__(self, cog, event_id, race_id=None):
        super().__init__(timeout=600)
        self.cog, self.event_id, self.race_id = cog, event_id, race_id

    async def interaction_check(self, interaction):
        if await self.cog._can_manage_event(interaction, self.event_id):
            return True
        await interaction.response.send_message("You cannot edit this event.", ephemeral=True)
        return False


class TrackSelect(discord.ui.Select):
    def __init__(self, view, page):
        tracks = manual_tracks()[page * 25:(page + 1) * 25]
        super().__init__(placeholder="Select the track", options=[
            discord.SelectOption(label=t.name.replace("_", " ").title()[:100], value=t.value) for t in tracks])
        self.editor = view

    async def callback(self, interaction):
        settings = await get_manual(self.editor.cog.bot.database._conn, self.editor.event_id)
        if not settings or settings["finished"]:
            await interaction.response.send_message("This event is finished.", ephemeral=True)
            return
        if not settings["scheduled"]:
            await interaction.response.send_message("Set the fixed weather for this round.", ephemeral=True,
                view=WeatherButton(self.editor.cog, self.editor.event_id, self.editor.race_id, self.values[0], None))
            return
        await interaction.response.send_modal(RoundTimeModal(self.editor, self.values[0], settings))


class TrackPicker(EditorView):
    def __init__(self, cog, event_id, race_id=None, page=0):
        super().__init__(cog, event_id, race_id)
        self.page = page
        self.add_item(TrackSelect(self, page))
        self.previous.disabled = page == 0
        self.next_page.disabled = (page + 1) * 25 >= len(manual_tracks())

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary)
    async def previous(self, interaction, button):
        await interaction.response.edit_message(view=TrackPicker(self.cog, self.event_id, self.race_id, self.page - 1))

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary)
    async def next_page(self, interaction, button):
        await interaction.response.edit_message(view=TrackPicker(self.cog, self.event_id, self.race_id, self.page + 1))


class RoundTimeModal(discord.ui.Modal, title="Round details"):
    def __init__(self, editor, track, settings):
        super().__init__()
        self.editor, self.track, self.settings = editor, track, settings
        zone = settings.get("timezone_name", "UTC")
        self.start = discord.ui.TextInput(label=f"Start in {zone}"[:45], required=True,
                                          max_length=16, placeholder="YYYY-MM-DD HH:MM")
        if editor.race_id:
            old = next((r for r in settings["rounds"] if r["race_id"] == editor.race_id), None)
            if old and old["starts_at"] is not None:
                self.start.default = format_local_time(old["starts_at"], zone)
        elif settings["rounds"] and settings["rounds"][-1]["starts_at"] is not None:
            self.start.default = format_local_time(settings["rounds"][-1]["starts_at"] + 604800, zone)
        self.add_item(self.start)

    async def on_submit(self, interaction):
        try:
            start = parse_local_time(self.start.value, self.settings.get("timezone_name", "UTC"))
            await self.editor.cog._validate_manual_round(self.editor.event_id, self.editor.race_id, start)
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await interaction.response.send_message("Set the fixed weather for this round.", ephemeral=True,
            view=WeatherButton(self.editor.cog, self.editor.event_id, self.editor.race_id, self.track, start))


class WeatherButton(EditorView):
    def __init__(self, cog, event_id, race_id, track, start):
        super().__init__(cog, event_id, race_id)
        self.track, self.start = track, start

    @discord.ui.button(label="Set weather", style=discord.ButtonStyle.primary)
    async def weather(self, interaction, button):
        from utils.weather_menu import WeatherMenu

        settings = await get_manual(self.cog.bot.database._conn, self.event_id)
        if not settings or settings["finished"]:
            await interaction.response.send_message("This event is finished.", ephemeral=True)
            return
        previous = None
        if self.race_id:
            row = next((r for r in settings["rounds"] if r["race_id"] == self.race_id), None)
        else:
            row = settings["rounds"][-1] if settings["rounds"] else None
        if row and row["weather_json"]:
            previous = json.loads(row["weather_json"])

        async def save(click, weather):
            if not await self.cog._can_manage_event(click, self.event_id):
                await click.followup.send("You cannot edit this event.", ephemeral=True)
                return False
            try:
                await self.cog._save_manual_round(self.event_id, self.race_id, self.track, self.start, weather)
            except ValueError as error:
                await click.followup.send(str(error), ephemeral=True)
                return False
            await self.cog._manual_editor(click, self.event_id)
            return True

        menu = WeatherMenu(self.cog, interaction.user.id, "Round weather", self.track, save, previous)
        await interaction.response.send_message(embed=menu.embed(), view=menu, ephemeral=True)


class RoundBuilder(EditorView):
    @discord.ui.button(label="Add round", style=discord.ButtonStyle.primary)
    async def add_round(self, interaction, button):
        await interaction.response.edit_message(content="Select the track for the next round.",
                                                view=TrackPicker(self.cog, self.event_id))

    @discord.ui.button(label="Enable event", style=discord.ButtonStyle.success)
    async def enable(self, interaction, button):
        await interaction.response.defer(ephemeral=True)
        await self.cog._enable_and_report(interaction, self.event_id)
