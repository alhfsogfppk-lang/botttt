"""
cogs/onboarding.py – Empire creation, role provisioning, and private category/channel setup.
"""

import random
import logging
from datetime import datetime, timedelta
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands
import motor.motor_asyncio

log = logging.getLogger("DiscordDynasties.Onboarding")

# Valid government types
VALID_GOV_TYPES = {"Military", "Trade", "Agriculture"}

# Channel names (Arabic)
CHANNELS = {
    "diwan": "الديوان-الملكي",
    "war_room": "غرفة-العمليات",
    "treasury": "الخزينة",
}

# Cost/income are defined in economy cog, here we only need the modal.

class StartEmpireModal(discord.ui.Modal, title="Found Your Empire"):
    """Modal to collect Empire Name and Government Type."""
    empire_name = discord.ui.TextInput(
        label="Empire Name",
        placeholder="Enter a unique name for your empire...",
        max_length=50,
        required=True,
    )
    gov_type = discord.ui.TextInput(
        label="Government Type",
        placeholder="Military, Trade, or Agriculture",
        max_length=20,
        required=True,
    )

    def __init__(self, cog: "OnboardingCog") -> None:
        super().__init__()
        self.cog = cog

    async def on_submit(self, interaction: discord.Interaction) -> None:
        # Validate government type
        gov = self.gov_type.value.strip().capitalize()
        if gov not in VALID_GOV_TYPES:
            await interaction.response.send_message(
                f"❌ Invalid government type. Choose from: {', '.join(VALID_GOV_TYPES)}.",
                ephemeral=True,
            )
            return

        await self.cog.create_empire(interaction, self.empire_name.value.strip(), gov)


class OnboardingCog(commands.Cog, name="Onboarding"):
    """Handles /start and empire creation."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.db = bot.db
        self.empires = bot.empires

    @app_commands.command(name="start", description="Found a new empire and claim your place in Discord Dynasties.")
    async def start_command(self, interaction: discord.Interaction) -> None:
        """Launch the empire creation modal after checking existing empire."""
        # Check if user already has an empire
        existing = await self.empires.find_one({"owner_id": interaction.user.id})
        if existing:
            await interaction.response.send_message(
                "🚫 You already own an empire! Each ruler can only have one.",
                ephemeral=True,
            )
            return

        # Show modal
        modal = StartEmpireModal(self)
        await interaction.response.send_modal(modal)

    async def create_empire(self, interaction: discord.Interaction, name: str, gov_type: str) -> None:
        """Core logic: role, category, channels, DB insert, and persistent view."""
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message("❌ This command must be used in a server.", ephemeral=True)
            return

        # Defer because the following operations may take time
        await interaction.response.defer(ephemeral=True, thinking=True)

        try:
            # --- 1. Create Emperor Role ---
            role_name = f"👑 Emperor {name}"
            role = await guild.create_role(
                name=role_name,
                color=discord.Color.gold(),
                reason="Discord Dynasties empire creation",
            )
            # Assign role to user
            member = interaction.user
            await member.add_roles(role, reason="Empire founder")

            # --- 2. Create Category with strict permissions ---
            category_name = f"🏰 {name}"
            # Permission overwrites
            overwrites = {
                guild.default_role: discord.PermissionOverwrite(view_channel=False),
                guild.me: discord.PermissionOverwrite(
                    view_channel=True,
                    send_messages=True,
                    embed_links=True,
                    read_message_history=True,
                ),
                role: discord.PermissionOverwrite(
                    view_channel=True,
                    send_messages=True,
                    embed_links=True,
                    read_message_history=True,
                ),
            }
            category = await guild.create_category(
                name=category_name,
                overwrites=overwrites,
                reason="Empire private category",
            )

            # --- 3. Create three text channels ---
            channel_ids = {}
            for key, ch_name in CHANNELS.items():
                channel = await category.create_text_channel(name=ch_name)
                channel_ids[key] = channel.id

            # --- 4. Generate random, unoccupied coordinates ---
            coords = await self._generate_coords()

            # --- 5. Build empire document ---
            now = datetime.utcnow()
            empire_doc = {
                "owner_id": interaction.user.id,
                "empire_name": name,
                "government_type": gov_type,
                "resources": {"gold": 500, "iron": 100, "food": 200},
                "buildings": {"castle": 1, "mine": 1, "farm": 1, "barracks": 0},
                "military": {"infantry": 0, "archers": 0, "cavalry": 0},
                "techs": [],
                "coords": {"x": coords[0], "y": coords[1]},
                "infamy": 0,
                "shield_until": now + timedelta(days=3),
                "channels": {
                    "category_id": category.id,
                    "diwan_id": channel_ids["diwan"],
                    "war_room_id": channel_ids["war_room"],
                    "treasury_id": channel_ids.get("treasury"),
                },
                "last_collected": now,
            }

            result = await self.empires.insert_one(empire_doc)
            empire_doc["_id"] = result.inserted_id

            # --- 6. Send persistent Economy UI in #الديوان-الملكي ---
            diwan_channel = guild.get_channel(channel_ids["diwan"])
            if diwan_channel:
                from cogs.economy import EconomyView  # local import to avoid circular
                view = EconomyView()
                embed = await view.create_embed(self.bot, empire_doc)
                msg = await diwan_channel.send(embed=embed, view=view)
                # Store the message ID for persistent view re‑registration
                await self.empires.update_one(
                    {"_id": empire_doc["_id"]},
                    {"$set": {"economy_message_id": msg.id}}
                )
                # Register the view for this specific message
                self.bot.add_view(view, message_id=msg.id)

            await interaction.followup.send(
                f"✅ Empire **{name}** has been founded!\n"
                f"You now have a private category `{category_name}` and your advisor awaits in {diwan_channel.mention if diwan_channel else '#الديوان-الملكي'}.",
                ephemeral=True,
            )

        except discord.Forbidden:
            await interaction.followup.send(
                "❌ I don’t have the required permissions (e.g., manage roles, manage channels). Please check my role.",
                ephemeral=True,
            )
        except discord.HTTPException as e:
            log.exception(f"HTTP error during empire creation: {e}")
            await interaction.followup.send(
                "❌ An unexpected Discord API error occurred. Please try again later.",
                ephemeral=True,
            )
        except Exception as e:
            log.exception(f"Unexpected error in create_empire: {e}")
            await interaction.followup.send(
                "❌ Something went wrong while creating your empire. The error has been logged.",
                ephemeral=True,
            )

    async def _generate_coords(self, max_x: int = 1000, max_y: int = 1000) -> tuple[int, int]:
        """Generate a random coordinate pair not occupied by any existing empire."""
        while True:
            x = random.randint(0, max_x)
            y = random.randint(0, max_y)
            exists = await self.empires.find_one({"coords.x": x, "coords.y": y})
            if not exists:
                return (x, y)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(OnboardingCog(bot))