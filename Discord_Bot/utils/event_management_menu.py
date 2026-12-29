"""Discord menus for editing and changing the status of an event."""

from datetime import datetime, timezone

import discord
from utils.manual_events import format_local_time, parse_local_time


class EventMenu(discord.ui.View):
    def __init__(self, cog, event_id, requester_id):
        super().__init__(timeout=600)
        self.cog, self.event_id, self.requester_id = cog, event_id, requester_id

    async def interaction_check(self, interaction):
        if interaction.user.id == self.requester_id and await self.cog._can_manage_event(interaction, self.event_id):
            return True
        await interaction.response.send_message("You cannot manage this event.", ephemeral=True)
        return False


class SettingsModal(discord.ui.Modal, title="Event settings"):
    def __init__(self, cog, event_id, settings):
        super().__init__()
        self.cog, self.event_id = cog, event_id
        self.name = discord.ui.TextInput(label="Event name", default=settings["name"], max_length=100)
        self.classes = discord.ui.TextInput(label="Allowed classes (comma separated)",
                                            default=settings["classes"], max_length=200)
        self.add_item(self.name)
        self.add_item(self.classes)
        self.end = None
        self.zone = settings.get("timezone_name", "UTC")
        if settings["scheduled"]:
            end = format_local_time(settings["end_time"], self.zone) if settings["end_time"] is not None else None
            self.end = discord.ui.TextInput(label=f"Series end in {self.zone}"[:45], default=end,
                                            required=False, max_length=16, placeholder="YYYY-MM-DD HH:MM")
            self.add_item(self.end)

    async def on_submit(self, interaction):
        if not await self.cog._can_manage_event(interaction, self.event_id):
            await interaction.response.send_message("You cannot manage this event.", ephemeral=True)
            return
        end_utc = None
        if self.end and self.end.value:
            try:
                end = parse_local_time(self.end.value, self.zone)
                end_utc = datetime.fromtimestamp(end, timezone.utc).strftime("%Y-%m-%d %H:%M")
            except ValueError as error:
                await interaction.response.send_message(str(error), ephemeral=True)
                return
        await self.cog._edit_settings(interaction, str(self.event_id), name=self.name.value,
                                      classes=self.classes.value, end_utc=end_utc)


class ChannelPicker(EventMenu):
    def __init__(self, cog, event_id, requester_id, field):
        super().__init__(cog, event_id, requester_id)
        self.field = field
        self.add_item(ChannelSelect(self))


class ChannelSelect(discord.ui.ChannelSelect):
    def __init__(self, menu):
        super().__init__(placeholder="Choose a text channel", channel_types=[discord.ChannelType.text], min_values=1, max_values=1)
        self.menu = menu

    async def callback(self, interaction):
        channel = interaction.guild.get_channel(self.values[0].id)
        if not channel:
            await interaction.response.send_message("That channel is unavailable.", ephemeral=True)
            return
        await self.menu.cog._edit_settings(interaction, str(self.menu.event_id), **{self.menu.field: channel})


class EditMenu(EventMenu):
    @discord.ui.button(label="Settings and classes", style=discord.ButtonStyle.primary)
    async def settings(self, interaction, button):
        data = await self.cog._event_menu_settings(self.event_id)
        await interaction.response.send_modal(SettingsModal(self.cog, self.event_id, data))

    @discord.ui.button(label="Event channel", style=discord.ButtonStyle.secondary)
    async def event_channel(self, interaction, button):
        await interaction.response.send_message("Choose the event channel.", ephemeral=True,
            view=ChannelPicker(self.cog, self.event_id, self.requester_id, "event_channel"))

    @discord.ui.button(label="Announcement channel", style=discord.ButtonStyle.secondary)
    async def announcement_channel(self, interaction, button):
        await interaction.response.send_message("Choose the announcement channel.", ephemeral=True,
            view=ChannelPicker(self.cog, self.event_id, self.requester_id, "announcement_channel"))

    @discord.ui.button(label="Toggle fixed setup", style=discord.ButtonStyle.secondary)
    async def fixed_setup(self, interaction, button):
        data = await self.cog._event_menu_settings(self.event_id)
        await self.cog._edit_settings(interaction, str(self.event_id), fixed_setup=not data["fixed_setup"])

    @discord.ui.button(label="Rounds and weather", style=discord.ButtonStyle.primary)
    async def rounds(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.cog._show_round_menu(interaction, self.event_id, self.requester_id)

    @discord.ui.button(label="Resume setup", style=discord.ButtonStyle.secondary)
    async def configure(self, interaction, button):
        await self.cog._configure_event(interaction, str(self.event_id))


class RoundSelect(discord.ui.Select):
    def __init__(self, menu):
        entries = menu.rounds[menu.page * 25:(menu.page + 1) * 25]
        super().__init__(placeholder="Choose a round", options=[
            discord.SelectOption(label=r["label"][:100], value=str(r["id"]), description=r["track"][:100])
            for r in entries])
        self.menu = menu

    async def callback(self, interaction):
        selected = next(r for r in self.menu.rounds if r["id"] == int(self.values[0]))
        await interaction.response.send_message(selected["label"], ephemeral=True,
            view=RoundActions(self.menu.cog, self.menu.event_id, self.menu.requester_id, selected))


class RoundMenu(EventMenu):
    def __init__(self, cog, event_id, requester_id, rounds, manual, page=0):
        super().__init__(cog, event_id, requester_id)
        self.rounds, self.manual, self.page = rounds, manual, page
        if rounds:
            self.add_item(RoundSelect(self))
        self.previous.disabled = page == 0
        self.next_page.disabled = (page + 1) * 25 >= len(rounds)
        self.add_round.disabled = not manual

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary)
    async def previous(self, interaction, button):
        await interaction.response.edit_message(view=RoundMenu(self.cog, self.event_id, self.requester_id,
                                                              self.rounds, self.manual, self.page - 1))

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary)
    async def next_page(self, interaction, button):
        await interaction.response.edit_message(view=RoundMenu(self.cog, self.event_id, self.requester_id,
                                                              self.rounds, self.manual, self.page + 1))

    @discord.ui.button(label="Add round", style=discord.ButtonStyle.primary)
    async def add_round(self, interaction, button):
        from utils.event_editor import TrackPicker
        await interaction.response.send_message("Select the track for the next round.", ephemeral=True,
                                                view=TrackPicker(self.cog, self.event_id))


class RoundActions(EventMenu):
    def __init__(self, cog, event_id, requester_id, round_info):
        super().__init__(cog, event_id, requester_id)
        self.round_info = round_info
        self.details.disabled = not round_info["editable_details"]

    @discord.ui.button(label="Weather and grip", style=discord.ButtonStyle.primary)
    async def weather(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.cog._show_round_weather(interaction, self.event_id, self.round_info["id"])

    @discord.ui.button(label="Track and start time", style=discord.ButtonStyle.secondary)
    async def details(self, interaction, button):
        await self.cog._edit_manual_round(interaction, str(self.event_id), self.round_info["id"])


class StatusMenu(EventMenu):
    def __init__(self, cog, event_id, requester_id, enabled):
        super().__init__(cog, event_id, requester_id)
        self.enable.disabled = enabled
        self.disable.disabled = not enabled

    @discord.ui.button(label="Enable", style=discord.ButtonStyle.success)
    async def enable(self, interaction, button):
        await interaction.response.edit_message(content="Enabling event…", view=None)
        await self.cog._enable_and_report(interaction, self.event_id)

    @discord.ui.button(label="Disable", style=discord.ButtonStyle.danger)
    async def disable(self, interaction, button):
        await interaction.response.edit_message(content="Disabling event…", view=None)
        try:
            await self.cog._set_event_disabled(self.event_id)
        except Exception as error:
            await interaction.followup.send(f"Could not finish disabling the event: {error}", ephemeral=True)
            return
        await interaction.followup.send("Event disabled. New submissions are paused.", ephemeral=True)
