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
from typing import Optional, Literal

import discord
from discord import app_commands
from discord.ext import commands

from utils.database import DatabaseError
from utils.types import Tracks

logger = logging.getLogger(__name__)


async def autocomplete_track(interaction: discord.Interaction, value: str):
    query = value.casefold().replace("_", " ").strip()
    return [app_commands.Choice(name=t.name.replace("_", " "), value=t.value)
            for t in Tracks if query in t.name.replace("_", " ").casefold() or query in t.value.casefold()][:25]



class ConfirmView(discord.ui.View):
    """A confirmation view with Confirm/Cancel buttons."""

    def __init__(self, timeout: float = 60.0) -> None:
        super().__init__(timeout=timeout)
        self.value: Optional[bool] = None
        self.interaction: Optional[discord.Interaction] = None

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.success)
    async def confirm(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        """Handle confirm button click."""
        await interaction.response.defer()
        self.value = True
        self.interaction = interaction
        self.stop()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        """Handle cancel button click."""
        await interaction.response.defer()
        self.value = False
        self.interaction = interaction
        self.stop()

    async def on_timeout(self) -> None:
        """Handle view timeout."""
        self.value = None

class Admin(commands.Cog):
    """Admin cog for managing leaderboards and users."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        logger.info("Admin cog initialized")

    group = app_commands.Group(
        name="admin",
        description="Admin commands to manage leaderboards and users.",
        default_permissions=discord.Permissions(administrator=True),
    )

    # ==================== Helper Methods ====================

    async def is_admin(self, interaction: discord.Interaction) -> bool:
        """Require the Discord administrator permission."""

        if interaction.guild and interaction.user.guild_permissions.administrator:
            return True
        else:
            await interaction.response.send_message(
                "You do not have permission to use this command.", ephemeral=True
            )
            return False
        






    @group.command(name="rename_user", description="Rename a user on the permanent leaderboard")
    async def rename_user(self, interaction: discord.Interaction, user: discord.User, new_name: str):
        if not await self.is_admin(interaction):
            return
        try:
            count = await self.bot.database.rename_permanent_user(str(user.id), new_name)
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await interaction.response.send_message(
            f"Updated the permanent display name for {count} user(s).", ephemeral=True)

    @group.command(name="remove_times", description="Remove permanent leaderboard records")
    @app_commands.autocomplete(track=autocomplete_track)
    async def remove_times(
        self, interaction: discord.Interaction,
        scope: Literal["individual", "track", "class", "all"],
        track: str | None = None, user: discord.User | None = None,
        car_class: Literal["GT3", "GTE", "LMP3", "LMP2", "LMP2_ELMS", "HYPERCAR", "INNOVATIVE"] | None = None,
    ):
        if not await self.is_admin(interaction):
            return
        if track and track not in {t.value for t in Tracks}:
            await interaction.response.send_message("Select a track from the suggestions.", ephemeral=True)
            return
        valid = {
            "individual": bool(track and user and car_class),
            "track": bool(track and not user and not car_class),
            "class": bool(car_class and not user),
            "all": not (track or user or car_class),
        }
        if not valid[scope]:
            await interaction.response.send_message(
                "Individual needs a user, track and class. Track needs a track. Class accepts an optional track. All takes no filters.",
                ephemeral=True)
            return
        filters = dict(track=track, car_class=car_class, user_id=str(user.id) if user else None)
        count = await self.bot.database.remove_permanent_times(**filters)
        if not count:
            await interaction.response.send_message("No permanent records match.", ephemeral=True)
            return
        view = ConfirmView()
        await interaction.response.send_message(
            f"Remove {count} matching permanent record(s)? Event results will remain intact.",
            view=view, ephemeral=True)
        await view.wait()
        if view.value is not True:
            await interaction.edit_original_response(content="Removal cancelled or timed out.", view=None)
            return
        removed = await self.bot.database.remove_permanent_times(**filters, confirm=True)
        await interaction.edit_original_response(content=f"Removed {removed} permanent record(s).", view=None)

    # ==================== Blacklist Management ====================

    @group.command(name="blacklist")
    async def blacklist_user(
        self,
        interaction: discord.Interaction,
        user: discord.User,
        reason: Optional[str] = None,
    ) -> None:
        """Add a user to the blacklist.

        Parameters
        -----------
        user: discord.User
            The user to blacklist.
        reason: str
            Optional reason for blacklisting.
        """
        if not await self.is_admin(interaction):
            return

        logger.info(
            "User %s attempting to blacklist user %s (reason: %s)",
            interaction.user.id,
            user.id,
            reason,
        )

        embed = discord.Embed(
            title="Blacklist User",
            description=(
                f"Are you sure you want to blacklist **{user.display_name}** ({user.id})?"
            ),
            color=discord.Color.red(),
        )
        if reason:
            embed.add_field(name="Reason", value=reason, inline=False)

        view = ConfirmView()
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
        await view.wait()

        if view.value is None:
            await interaction.edit_original_response(
                content="Timed out.", embed=None, view=None
            )
        elif view.value:
            await self.bot.database.blacklist_user(str(user.id), reason)
            logger.info(
                "User %s blacklisted user %s",
                interaction.user.id,
                user.id,
            )
            await view.interaction.followup.send(
                f"**{user.display_name}** has been blacklisted!",
                ephemeral=True,
            )
        else:
            await view.interaction.followup.send("Cancelled.", ephemeral=True)

    @group.command(name="unblacklist")
    async def unblacklist_user(
        self, interaction: discord.Interaction, user: discord.User
    ) -> None:
        """Remove a user from the blacklist.

        Parameters
        -----------
        user: discord.User
            The user to remove from the blacklist.
        """
        if not await self.is_admin(interaction):
            return

        logger.info(
            "User %s attempting to unblacklist user %s",
            interaction.user.id,
            user.id,
        )

        embed = discord.Embed(
            title="Unblacklist User",
            description=(
                f"Are you sure you want to remove **{user.display_name}** "
                f"({user.id}) from the blacklist?"
            ),
            color=discord.Color.green(),
        )

        view = ConfirmView()
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
        await view.wait()

        if view.value is None:
            await interaction.edit_original_response(
                content="Timed out.", embed=None, view=None
            )
        elif view.value:
            removed = await self.bot.database.unblacklist_user(str(user.id))
            if removed:
                logger.info(
                    "User %s unblacklisted user %s",
                    interaction.user.id,
                    user.id,
                )
                await view.interaction.followup.send(
                    f"**{user.display_name}** has been removed from the blacklist!",
                    ephemeral=True,
                )
            else:
                await view.interaction.followup.send(
                    f"**{user.display_name}** was not in the blacklist.",
                    ephemeral=True,
                )
        else:
            await view.interaction.followup.send("Cancelled.", ephemeral=True)

    @group.command(name="check_blacklist")
    async def check_blacklist(
        self, interaction: discord.Interaction, user: discord.User
    ) -> None:
        """Check if a user is blacklisted.

        Parameters
        -----------
        user: discord.User
            The user to check.
        """
        if not await self.is_admin(interaction):
            return

        is_blacklisted = await self.bot.database.is_blacklisted(str(user.id))

        if is_blacklisted:
            embed = discord.Embed(
                title="User Blacklisted",
                description=(
                    f"**{user.display_name}** ({user.id}) is currently blacklisted."
                ),
                color=discord.Color.red(),
            )
        else:
            embed = discord.Embed(
                title="User Not Blacklisted",
                description=(
                    f"**{user.display_name}** ({user.id}) is not blacklisted."
                ),
                color=discord.Color.green(),
            )

        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ==================== Settings ====================
    @group.command(name="add_event_admin_role")
    @discord.app_commands.default_permissions(administrator=True)
    async def add_event_admin_role(
        self,
        interaction: discord.Interaction,
        role: discord.Role,
    ) -> None:
        """Add an event administrator role.

        Parameters
        -----------
        role: discord.Role
            The role to assign as event administrator.
        """
        if not await self.is_admin(interaction):
            return

        await self.bot.database.add_event_admin_role(role.id)
        logger.info(
            "User %s added event admin role %s",
            interaction.user.id,
            role.id,
        )
        await interaction.response.send_message(
            f"Event administrator role added: {role.name}.", ephemeral=True
        )

    @group.command(name="remove_event_admin_role")
    @discord.app_commands.default_permissions(administrator=True)
    async def remove_event_admin_role(
        self,
        interaction: discord.Interaction,
        role: discord.Role,
    ) -> None:
        """Remove an event administrator role.

        Parameters
        -----------
        role: discord.Role
            The role to remove from event administrators.
        """
        if not await self.is_admin(interaction):
            return

        removed = await self.bot.database.remove_event_admin_role(role.id)
        if removed:
            logger.info(
                "User %s removed event admin role %s",
                interaction.user.id,
                role.id,
            )
            await interaction.response.send_message(
                f"Event administrator role removed: {role.name}.", ephemeral=True
            )
        else:
            await interaction.response.send_message(
                f"Role {role.name} was not in the event administrator list.", ephemeral=True
            )

    @group.command(name="view_event_admin_roles")
    @discord.app_commands.default_permissions(administrator=True)
    async def view_event_admin_roles(
        self,
        interaction: discord.Interaction,
    ) -> None:
        """View the current event administrator role."""
        if not await self.is_admin(interaction):
            return

        role_ids = await self.bot.database.get_event_admin_roles()
        if role_ids:
            roles = [interaction.guild.get_role(role_id) for role_id in role_ids]
            role_names = [role.name if role else f"Role ID: {role_id} (not found)" for role, role_id in zip(roles, role_ids)]
            await interaction.response.send_message(
                f"Current event administrator roles: {', '.join(role_names)}.", ephemeral=True
            )
        else:
            await interaction.response.send_message(
                "No event administrator role is set.", ephemeral=True
            )

    # ==================== Error Handler ====================
    async def cog_app_command_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        """Handle errors from app commands in this cog."""
        if isinstance(error, app_commands.CheckFailure):
            logger.warning(
                "Permission denied for user %s on command",
                interaction.user.id,
            )
            await interaction.response.send_message(
                "You don't have permission to use this command.",
                ephemeral=True,
            )
        elif isinstance(error.__cause__, DatabaseError):
            logger.error("Database error in admin command: %s", error)
            await interaction.response.send_message(
                "A database error occurred. Please try again later.",
                ephemeral=True,
            )
        else:
            logger.exception("Unexpected error in admin command: %s", error)
            await interaction.response.send_message(
                f"An error occurred: {error}",
                ephemeral=True,
            )


async def setup(bot: commands.Bot) -> None:
    """Load the Admin cog."""
    await bot.add_cog(Admin(bot))
