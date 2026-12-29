"""Button-based fixed-weather editor for imported rounds."""

import math
import re
import time

import discord

from utils.types import Classes, GripLevel, WeatherConditions
from utils.manual_events import format_local_time, parse_local_time
from utils.class_colors import parse_color


WEATHER_OPTIONS = {
    WeatherConditions.CLEAR: ("Clear", "Bright sun with no cloud cover."),
    WeatherConditions.LIGHT_CLOUDS: ("Light Clouds", "Mostly sunny with scattered, thin clouds."),
    WeatherConditions.PARTIALLY_CLOUDY: ("Partly Cloudy", "A mix of sun and moderate cloud cover."),
    WeatherConditions.MOSTLY_CLOUDY: ("Mostly Cloudy", "Heavy cloud cover with occasional sun."),
    WeatherConditions.OVERCAST: ("Overcast", "Complete cloud cover blocking direct sunlight."),
    WeatherConditions.CLOUDY_DRIZZLE: ("Cloudy & Drizzle", "Very light precipitation."),
    WeatherConditions.CLOUDY_LIGHT_RAIN: ("Cloudy & Light Rain", "Light rain under cloudy skies."),
    WeatherConditions.OVERCAST_LIGHT_RAIN: ("Overcast & Light Rain", "Light rain under overcast skies."),
    WeatherConditions.OVERCAST_RAIN: ("Overcast & Rain", "Steady rain under overcast skies."),
    WeatherConditions.OVERCAST_HEAVY_RAIN: ("Overcast & Heavy Rain", "Heavy precipitation."),
    WeatherConditions.OVERCAST_STORM: ("Overcast & Storm", "Storm conditions with intense rain."),
}
GRIP_OPTIONS = {
    GripLevel.GREEN: ("Green", "A green track."),
    GripLevel.NATURALLY_PROGRESSING: ("Naturally Progressing", "Grip develops as the session progresses."),
    GripLevel.HEAVY_GRIP: ("Heavy Grip", "The heavy-grip preset."),
    GripLevel.LOW_GRIP: ("Low Grip", "The low-grip preset."),
    GripLevel.MEDIUM_GRIP: ("Medium Grip", "The medium-grip preset."),
    GripLevel.SATURATED_GRIP: ("Saturated Grip", "The saturated-grip preset."),
}
REALROAD_WET_OPTIONS = {
    0: ("Dry", "Dry real-road conditions."),
    1: ("Damp", "Damp real-road conditions."),
    2: ("Slightly wet", "Slightly wet real-road conditions."),
    3: ("Wet", "Wet real-road conditions."),
    4: ("Very wet", "Very wet real-road conditions."),
    5: ("Extremely wet", "Extremely wet real-road conditions."),
}
DEFAULT_TOD = 12 * 60
DEFAULT_WEATHER = {"temperature": 22, "rain": 0, "condition": 0,
                   "grip_level": 4, "realroad_wet": 0, "tod": DEFAULT_TOD}


def format_tod(minutes):
    minutes = int(minutes) % (24 * 60)
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def parse_tod(value):
    value = value.strip()
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
        raise ValueError("Enter time in 24-hour HH:MM format, from 00:00 to 23:59.")
    hours, minutes = map(int, value.split(":"))
    return hours * 60 + minutes


def normalize_weather(values, fallback_tod=DEFAULT_TOD):
    weather = dict(values or {})
    if type(fallback_tod) is not int or not 0 <= fallback_tod < 24 * 60:
        fallback_tod = DEFAULT_TOD
    if "realroad_wet" not in weather and "water_depth" in weather:
        weather["realroad_wet"] = weather["water_depth"]
    weather.pop("water_depth", None)
    defaults = {**DEFAULT_WEATHER, "tod": fallback_tod}
    for key, default in defaults.items():
        weather.setdefault(key, default)
    if type(weather["tod"]) is not int or not 0 <= weather["tod"] < 24 * 60:
        weather["tod"] = fallback_tod
    if type(weather["realroad_wet"]) is not int or weather["realroad_wet"] not in REALROAD_WET_OPTIONS:
        weather["realroad_wet"] = 0
    return weather


class WeatherNumbers(discord.ui.Modal, title="Temperature, rain and time"):
    temperature = discord.ui.TextInput(label="Temperature (°C, -20 to 60)", max_length=8)
    rain = discord.ui.TextInput(label="Rain (%, 0 to 100)", max_length=8)
    time_of_day = discord.ui.TextInput(label="Time of day (24-hour HH:MM)", max_length=5)

    def __init__(self, menu):
        super().__init__()
        self.menu = menu
        values = menu.working if hasattr(menu, "working") else menu.values
        self.temperature.default = str(values["temperature"])
        self.rain.default = str(values["rain"])
        self.time_of_day.default = format_tod(values.get("tod", DEFAULT_TOD))

    async def on_submit(self, interaction):
        if not await self.menu.authorized(interaction):
            await interaction.response.send_message("You cannot edit this weather.", ephemeral=True)
            return
        try:
            temperature, rain = float(self.temperature.value), float(self.rain.value)
            tod = parse_tod(self.time_of_day.value)
            if not (math.isfinite(temperature) and math.isfinite(rain) and -20 <= temperature <= 60 and 0 <= rain <= 100):
                raise ValueError
        except ValueError as error:
            await interaction.response.send_message(
                str(error) if "time in 24-hour" in str(error)
                else "Enter a temperature from -20 to 60, rain from 0 to 100, and time in HH:MM format.",
                ephemeral=True)
            return
        self.menu.working.update(temperature=temperature, rain=rain, tod=tod)
        self.menu.editing = True
        self.menu._build()
        await interaction.response.edit_message(embed=self.menu.embed(), view=self.menu)


class WeatherSelect(discord.ui.Select):
    def __init__(self, menu, key, row=None):
        options = (WEATHER_OPTIONS if key == "condition" else GRIP_OPTIONS if key == "grip_level"
                   else REALROAD_WET_OPTIONS)
        choices = []
        for item, (label, description) in options.items():
            value = getattr(item, "value", item)
            choices.append(discord.SelectOption(label=label, value=str(value), description=description[:100],
                                                default=value == menu.working[key]))
        placeholder = {"condition": "Choose weather", "grip_level": "Choose track grip",
                       "realroad_wet": "Choose track wetness"}[key]
        row = row if row is not None else {"condition": 0, "grip_level": 1, "realroad_wet": 2}[key]
        super().__init__(placeholder=placeholder, min_values=1, max_values=1, options=choices, row=row)
        self.menu, self.key = menu, key

    async def callback(self, interaction):
        if not await self.menu.authorized(interaction):
            await interaction.response.send_message("You cannot edit this weather.", ephemeral=True)
            return
        self.menu.working[self.key] = int(self.values[0])
        self.menu._build()
        await interaction.response.edit_message(embed=self.menu.embed(), view=self.menu)


class WeatherMenu(discord.ui.View):
    def __init__(self, cog, requester_id, round_label, track, save, previous=None, fallback_tod=DEFAULT_TOD):
        super().__init__(timeout=600)
        self.cog, self.requester_id = cog, requester_id
        self.round_label, self.track, self.save_callback = round_label, track, save
        self.values = normalize_weather(previous, fallback_tod)
        self.working = dict(self.values)
        self.editing = False
        self._build()

    async def authorized(self, interaction):
        return interaction.user.id == self.requester_id and await self.cog._is_manager(interaction)

    async def interaction_check(self, interaction):
        if await self.authorized(interaction):
            return True
        await interaction.response.send_message("You cannot edit this weather.", ephemeral=True)
        return False

    def embed(self):
        weather = self.working if self.editing else self.values
        embed = discord.Embed(title=f"{self.round_label} · Fixed weather"[:256],
                              description=f"**Track:** {self.track}\n"
                              f"**Time:** {format_tod(weather['tod'])}\n"
                              f"**Temperature:** {weather['temperature']}°C  ·  **Rain:** {weather['rain']}%",
                              color=discord.Color.blue())
        embed.add_field(name="Weather", value=WEATHER_OPTIONS[WeatherConditions(weather["condition"])][0], inline=True)
        embed.add_field(name="Track grip", value=GRIP_OPTIONS[GripLevel(weather["grip_level"])][0], inline=True)
        embed.add_field(name="Track wetness", value=REALROAD_WET_OPTIONS[weather["realroad_wet"]][0], inline=True)
        if self.editing:
            embed.description += "\n\nEditing weather settings."
        return embed

    def _build(self):
        self.clear_items()
        if self.editing:
            self.add_item(WeatherSelect(self, "condition"))
            self.add_item(WeatherSelect(self, "grip_level"))
            self.add_item(WeatherSelect(self, "realroad_wet"))
            self.add_item(discord.ui.Button(label="Temperature / rain / time", style=discord.ButtonStyle.secondary,
                                            row=3, custom_id=f"weather:numbers:{id(self)}"))
            self.children[-1].callback = self.numbers
            self.add_item(discord.ui.Button(label="Save round", style=discord.ButtonStyle.success,
                                            row=3, custom_id=f"weather:save:{id(self)}"))
            self.children[-1].callback = self.save
            self.add_item(discord.ui.Button(label="Cancel changes", style=discord.ButtonStyle.secondary,
                                            row=3, custom_id=f"weather:cancel:{id(self)}"))
            self.children[-1].callback = self.cancel
        else:
            self.add_item(discord.ui.Button(label="Edit", style=discord.ButtonStyle.primary,
                                            custom_id=f"weather:edit:{id(self)}"))
            self.children[-1].callback = self.start_edit
            self.add_item(discord.ui.Button(label="Cancel", style=discord.ButtonStyle.secondary,
                                            custom_id=f"weather:close:{id(self)}"))
            self.children[-1].callback = self.close

    async def numbers(self, interaction):
        await interaction.response.send_modal(WeatherNumbers(self))

    async def start_edit(self, interaction):
        self.working = dict(self.values)
        self.editing = True
        self._build()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    async def save(self, interaction):
        previous = dict(self.values)
        self.values = dict(self.working)
        self.editing = False
        self._build()
        await interaction.response.edit_message(content="Saving round weather…", embed=self.embed(), view=self)
        saved = await self.save_callback(interaction, dict(self.values))
        if saved is False:
            self.values = previous
            self.working = dict(self.working)
            self.editing = True
            self._build()
            await interaction.edit_original_response(content="Round weather was not saved. Review the values and try again.",
                                                    embed=self.embed(), view=self)
        else:
            await interaction.edit_original_response(content="Round weather saved.", embed=self.embed(), view=self)

    async def cancel(self, interaction):
        self.working = dict(self.values)
        self.editing = False
        self._build()
        await interaction.response.edit_message(content="Changes discarded.", embed=self.embed(), view=self)

    async def close(self, interaction):
        self.stop()
        await interaction.response.edit_message(content="Weather editor closed.", embed=None, view=None)


class WizardNumbers(WeatherNumbers):
    async def on_submit(self, interaction):
        if not await self.menu.authorized(interaction):
            await interaction.response.send_message("You cannot edit this event.", ephemeral=True)
            return
        try:
            temperature, rain = float(self.temperature.value), float(self.rain.value)
            tod = parse_tod(self.time_of_day.value)
            if not (math.isfinite(temperature) and math.isfinite(rain) and -20 <= temperature <= 60 and 0 <= rain <= 100):
                raise ValueError
        except ValueError as error:
            await interaction.response.send_message(
                str(error) if "time in 24-hour" in str(error)
                else "Enter a temperature from -20 to 60, rain from 0 to 100, and time in HH:MM format.",
                ephemeral=True)
            return
        self.menu.working.update(temperature=temperature, rain=rain, tod=tod)
        self.menu._build()
        await interaction.response.edit_message(embed=self.menu.embed(), view=self.menu)


class DraftTrackSelect(discord.ui.Select):
    def __init__(self, wizard, page):
        from utils.track_groups import manual_tracks
        tracks = manual_tracks()[page * 25:(page + 1) * 25]
        super().__init__(placeholder="Select a track", options=[
            discord.SelectOption(label=t.name.replace("_", " ").title()[:100], value=t.value) for t in tracks])
        self.wizard, self.page = wizard, page

    async def callback(self, interaction):
        if not await self.wizard.authorized(interaction):
            await interaction.response.send_message("You cannot edit this draft.", ephemeral=True)
            return
        if not self.wizard.draft["scheduled"]:
            self.wizard.add_draft_round(self.values[0], None)
            await interaction.response.edit_message(content=None, embed=self.wizard.embed(), view=self.wizard)
            return
        await interaction.response.send_modal(DraftRoundTimeModal(self.wizard, self.values[0]))


class DraftTrackPicker(discord.ui.View):
    def __init__(self, wizard, page=0):
        super().__init__(timeout=600)
        self.wizard, self.page = wizard, page
        from utils.track_groups import manual_tracks
        self.add_item(DraftTrackSelect(wizard, page))
        self.previous.disabled = page == 0
        self.next_page.disabled = (page + 1) * 25 >= len(manual_tracks())

    @discord.ui.button(label="Previous tracks", style=discord.ButtonStyle.secondary)
    async def previous(self, interaction, button):
        await interaction.response.edit_message(view=DraftTrackPicker(self.wizard, self.page - 1))

    @discord.ui.button(label="Next tracks", style=discord.ButtonStyle.secondary)
    async def next_page(self, interaction, button):
        await interaction.response.edit_message(view=DraftTrackPicker(self.wizard, self.page + 1))

    @discord.ui.button(label="Back to event", style=discord.ButtonStyle.secondary, row=2)
    async def cancel(self, interaction, button):
        await interaction.response.edit_message(content="Round not added.",
                                                embed=self.wizard.embed(), view=self.wizard)


class DraftRoundTimeModal(discord.ui.Modal, title="New round"):
    def __init__(self, wizard, track):
        super().__init__()
        self.wizard, self.track = wizard, track
        zone = wizard.draft.get("timezone_name", "UTC")
        previous = wizard.rounds[-1]["starts_at"] if wizard.rounds else None
        default = format_local_time(previous + 7 * 24 * 60 * 60, zone) if previous is not None else None
        self.start = discord.ui.TextInput(label=f"Start in {zone}"[:45], required=True, max_length=16,
                                          default=default, placeholder="YYYY-MM-DD HH:MM")
        self.add_item(self.start)

    async def on_submit(self, interaction):
        if not await self.wizard.authorized(interaction):
            await interaction.response.send_message("You cannot edit this draft.", ephemeral=True)
            return
        try:
            start = parse_local_time(self.start.value, self.wizard.draft.get("timezone_name", "UTC"))
            previous = self.wizard.rounds[-1]["starts_at"] if self.wizard.rounds else None
            if previous is not None and start <= previous:
                raise ValueError("Round starts must increase.")
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        self.wizard.add_draft_round(self.track, start)
        await interaction.response.edit_message(content=None, embed=self.wizard.embed(), view=self.wizard)


class DraftEndTimeModal(discord.ui.Modal, title="Series end date"):
    def __init__(self, wizard):
        super().__init__()
        self.wizard = wizard
        zone = wizard.draft.get("timezone_name", "UTC")
        self.end = discord.ui.TextInput(label=f"End in {zone}"[:45], max_length=16,
                                        placeholder="YYYY-MM-DD HH:MM")
        self.add_item(self.end)

    async def on_submit(self, interaction):
        if not await self.wizard.authorized(interaction):
            await interaction.response.send_message("You cannot edit this draft.", ephemeral=True)
            return
        try:
            end = parse_local_time(self.end.value, self.wizard.draft.get("timezone_name", "UTC"))
            if end <= max(time.time(), self.wizard.rounds[-1]["starts_at"]):
                raise ValueError("The end must be in the future and after the last round starts.")
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        self.wizard.draft["end_time"] = end
        await self.wizard.submit(interaction)


class DraftColorModal(discord.ui.Modal, title="Class color"):
    def __init__(self, wizard, class_id):
        super().__init__()
        self.wizard, self.class_id = wizard, class_id
        self.color = discord.ui.TextInput(label="Color name or #RRGGBB", placeholder="green or #205090; blank resets", required=False, max_length=20,
                                          default=wizard.draft.get("class_colors", {}).get(class_id, ""))
        self.add_item(self.color)

    async def on_submit(self, interaction):
        if not await self.wizard.authorized(interaction):
            await interaction.response.send_message("You cannot edit this draft.", ephemeral=True)
            return
        try:
            color = parse_color(self.color.value)
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        colors = self.wizard.draft.setdefault("class_colors", {})
        if color:
            colors[self.class_id] = color
        else:
            colors.pop(self.class_id, None)
        await interaction.response.defer(ephemeral=True)


class DraftColorSelect(discord.ui.Select):
    def __init__(self, wizard, classes):
        self.wizard = wizard
        super().__init__(placeholder="Choose a class", options=[
            discord.SelectOption(label=str(item["name"])[:100], value=str(item["id"])) for item in classes
        ])

    async def callback(self, interaction):
        await interaction.response.send_modal(DraftColorModal(self.wizard, self.values[0]))


class DraftColorMenu(discord.ui.View):
    def __init__(self, wizard):
        super().__init__(timeout=1800)
        self.wizard = wizard
        classes = wizard.draft.get("color_classes", [])
        self.add_item(DraftColorSelect(wizard, classes[:25]))

    async def interaction_check(self, interaction):
        if await self.wizard.authorized(interaction):
            return True
        await interaction.response.send_message("You cannot edit this draft.", ephemeral=True)
        return False

    @discord.ui.button(label="Next", style=discord.ButtonStyle.success, row=2)
    async def continue_to_weather(self, interaction, button):
        await interaction.response.edit_message(content=None, embed=self.wizard.embed(), view=self.wizard)


class ClassColorGate(discord.ui.View):
    """Offer class colors before opening the event's weather wizard."""

    def __init__(self, wizard):
        super().__init__(timeout=1800)
        self.wizard = wizard

    async def interaction_check(self, interaction):
        if await self.wizard.authorized(interaction):
            return True
        await interaction.response.send_message("You cannot edit this draft.", ephemeral=True)
        return False

    @discord.ui.button(label="Keep default colors", style=discord.ButtonStyle.secondary)
    async def keep_defaults(self, interaction, button):
        await interaction.response.edit_message(content=None, embed=self.wizard.embed(), view=self.wizard)

    @discord.ui.button(label="Change class colors", style=discord.ButtonStyle.primary)
    async def change_colors(self, interaction, button):
        await interaction.response.edit_message(
            content="Choose a class, then enter a hex code or basic color name.",
            embed=None, view=DraftColorMenu(self.wizard))


class EventWizard(discord.ui.View):
    def add_draft_round(self, track, start):
        if self.rounds:
            self.confirm_current_weather()
        self.rounds.append({"id": len(self.rounds) + 1, "track": track,
                                   "starts_at": start, "weather": None, "configured": False})
        self.index = len(self.rounds) - 1
        self.editing = False
        self.working = self.inherited_weather()
        self._build()

    def __init__(self, cog, requester_id, rounds, draft, complete):
        super().__init__(timeout=1800)
        self.cog, self.requester_id, self.rounds = cog, requester_id, rounds
        self.draft, self.complete_callback = draft, complete
        self.index, self.editing, self.cancel_confirm = 0, False, False
        self.choosing_end = False
        self.working = self.inherited_weather()
        self._build()

    async def authorized(self, interaction):
        return interaction.user.id == self.requester_id and await self.cog._is_manager(interaction)

    async def interaction_check(self, interaction):
        if await self.authorized(interaction):
            return True
        await interaction.response.send_message("You cannot manage this draft.", ephemeral=True)
        return False

    def inherited_weather(self):
        round_data = self.rounds[self.index] if self.rounds else {}
        fallback_tod = self.draft.get("start_time", DEFAULT_TOD)
        if round_data.get("configured"):
            return normalize_weather(round_data["weather"], fallback_tod)
        for previous in reversed(self.rounds[:self.index]):
            if previous["configured"]:
                return normalize_weather(previous["weather"], fallback_tod)
        return normalize_weather(round_data.get("weather"), fallback_tod)

    def confirm_current_weather(self, edited=False):
        """Accept the displayed weather and carry edits through inherited rounds."""
        current = self.rounds[self.index]
        if current["configured"] and not edited:
            return
        current.update(weather=dict(self.working), configured=True)
        if edited:
            current["weather_edited"] = True
            for following in self.rounds[self.index + 1:]:
                if following.get("weather_edited"):
                    break
                if following["configured"]:
                    following["weather"] = dict(self.working)

    def embed(self):
        name = self.draft["name"]
        if not self.rounds:
            return discord.Embed(title=name, description="No rounds added yet. Add a round to begin.",
                                 color=discord.Color.blue())
        round_data = self.rounds[self.index]
        weather = normalize_weather(round_data["weather"] if round_data["configured"] else self.working,
                                    self.draft.get("start_time", DEFAULT_TOD))
        condition = WEATHER_OPTIONS[WeatherConditions(weather["condition"])][0]
        grip = GRIP_OPTIONS[GripLevel(weather["grip_level"])][0]
        embed = discord.Embed(
            title=f"Round {self.index + 1} of {len(self.rounds)} · {round_data['track']}"[:256],
            description=(f"**Event:** {name}\n"
                         f"**Time of day:** {format_tod(weather['tod'])}\n"
                         f"**Temperature:** {weather['temperature']}°C\n**Rain:** {weather['rain']}%\n"
                         f"**Weather:** {condition}\n**Track grip:** {grip}\n"
                         f"**Track wetness:** {REALROAD_WET_OPTIONS[weather['realroad_wet']][0]}"),
            color=discord.Color.blue())
        if self.draft["kind"] == "manual":
            embed.description += (
                f"\n**Event channel:** {self.draft['event_channel'].mention}"
                f"\n**Announcement channel:** {self.draft['announcement_channel'].mention}"
                f"\n**Classes:** {', '.join(Classes(value).name.replace('_', ' ') for value in self.draft['classes'])}"
                f"\n**Fixed setup:** {'Yes' if self.draft['fixed_setup'] else 'No'}")
        if self.draft.get("scheduled", False) and round_data.get("starts_at"):
            zone = self.draft.get("timezone_name", "UTC")
            start = f"{format_local_time(round_data['starts_at'], zone)} {zone}"
            embed.add_field(name="Starts", value=start, inline=False)
        return embed

    def _button(self, label, callback, row, style=discord.ButtonStyle.secondary, disabled=False):
        button = discord.ui.Button(label=label, style=style, row=row, disabled=disabled)
        button.callback = callback
        self.add_item(button)

    def _build(self):
        self.clear_items()
        if self.choosing_end:
            self._button("Add end date", self.add_end, 0, discord.ButtonStyle.primary)
            self._button("No end date", self.skip_end, 0, discord.ButtonStyle.success)
            self._button("Back", self.back_from_end, 0, discord.ButtonStyle.secondary)
            return
        if self.cancel_confirm:
            self._button("Keep editing", self.keep_draft, 0, discord.ButtonStyle.secondary)
            self._button("Cancel wizard", self.confirm_cancel, 0, discord.ButtonStyle.danger)
            return
        if self.rounds:
            self._button("Previous round", self.previous, 2 if self.editing else 0,
                         disabled=self.index == 0 or self.editing)
            self._button("Next round", self.next_round, 2 if self.editing else 0,
                         disabled=self.index + 1 >= len(self.rounds) or self.editing)
            if self.editing:
                self.add_item(WeatherSelect(self, "condition"))
                self.add_item(WeatherSelect(self, "grip_level"))
                self.add_item(WeatherSelect(self, "realroad_wet", row=3))
                self._button("Temperature / rain / time", self.numbers, 4, discord.ButtonStyle.secondary)
                self._button("Save round", self.save_round, 4, discord.ButtonStyle.success)
                self._button("Cancel changes", self.cancel_round_edits, 4, discord.ButtonStyle.secondary)
            else:
                self._button("Edit weather", self.edit_round, 1, discord.ButtonStyle.primary)
            if self.draft["kind"] == "manual" and not self.editing:
                self._button("Add round", self.add_round, 2, discord.ButtonStyle.secondary)
            last = self.index == len(self.rounds) - 1
            if last:
                final_label = "Import event" if self.draft["kind"] == "import" else "Create event"
                ready = not self.editing and all(r["configured"] or i == self.index
                                                 for i, r in enumerate(self.rounds))
                self._button(final_label, self.finish, 4, discord.ButtonStyle.success, disabled=not ready)
        else:
            if self.draft["kind"] == "manual":
                self._button("Add round", self.add_round, 0, discord.ButtonStyle.primary)
        self._button("Cancel", self.cancel, 4, discord.ButtonStyle.danger)

    async def refresh(self, interaction, content=None):
        self._build()
        await interaction.response.edit_message(content=content, embed=self.embed(), view=self)

    async def previous(self, interaction):
        self.index -= 1
        self.working = self.inherited_weather()
        await self.refresh(interaction)

    async def next_round(self, interaction):
        self.confirm_current_weather()
        self.index += 1
        self.working = self.inherited_weather()
        await self.refresh(interaction)

    async def edit_round(self, interaction):
        self.working = self.inherited_weather()
        self.editing = True
        await self.refresh(interaction)

    async def numbers(self, interaction):
        await interaction.response.send_modal(WizardNumbers(self))

    async def save_round(self, interaction):
        self.confirm_current_weather(edited=True)
        self.editing = False
        if self.index + 1 < len(self.rounds):
            self.index += 1
        self.working = self.inherited_weather()
        await self.refresh(interaction, "Round weather saved.")

    async def cancel_round_edits(self, interaction):
        self.editing = False
        self.working = self.inherited_weather()
        await self.refresh(interaction, "Changes discarded.")

    async def add_round(self, interaction):
        await interaction.response.edit_message(content="Choose a track for the new round.",
                                                embed=None, view=DraftTrackPicker(self))

    async def cancel(self, interaction):
        self.cancel_confirm = True
        await self.refresh(interaction, "Are you sure you want to cancel this draft? Nothing has been created.")

    async def keep_draft(self, interaction):
        self.cancel_confirm = False
        await self.refresh(interaction)

    async def confirm_cancel(self, interaction):
        self.stop()
        await interaction.response.edit_message(content="Draft cancelled.", embed=None, view=None)

    async def finish(self, interaction):
        if (not self.rounds or self.editing or self.index != len(self.rounds) - 1
                or not all(r["configured"] for r in self.rounds[:-1])):
            await interaction.response.send_message("Continue through the rounds before finishing.", ephemeral=True)
            return
        self.confirm_current_weather()
        if self.draft.get("scheduled"):
            self.choosing_end = True
            await self.refresh(interaction, "Would you like to add a series end date? Without one, the event stays active until you finish it.")
            return
        await self.submit(interaction)

    async def add_end(self, interaction):
        await interaction.response.send_modal(DraftEndTimeModal(self))

    async def skip_end(self, interaction):
        self.draft["end_time"] = None
        await self.submit(interaction)

    async def back_from_end(self, interaction):
        self.choosing_end = False
        await self.refresh(interaction)

    async def submit(self, interaction):
        self.choosing_end = False
        await interaction.response.defer(ephemeral=True)
        completed = await self.complete_callback(interaction, self.rounds)
        if completed is False:
            self._build()
            await interaction.edit_original_response(
                content="The event was not created. Fix the reported issue and try again.",
                embed=self.embed(), view=self)
            return
        self.stop()
        await interaction.edit_original_response(content="Event created.", embed=None, view=None)
