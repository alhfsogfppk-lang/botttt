"""
cogs/economy.py – Passive income loops, upgrade mechanics, and persistent UI view.
"""

import logging
import math
from datetime import datetime, timezone
from typing import Optional

import discord
from discord.ext import commands, tasks
import motor.motor_asyncio

log = logging.getLogger("DiscordDynasties.Economy")

# Base upgrade costs
BUILDING_COSTS = {
    "castle": 500,   # gold
    "mine": 200,     # iron
    "farm": 100,     # food
}

# Hourly income per level
INCOME = {
    "gold": 20,      # per castle level
    "iron": 10,      # per mine level
    "food": 15,      # per farm level
}

FOOD_UPKEEP_PER_UNIT = 0.5

class EconomyView(discord.ui.View):
    """Persistent view for collecting taxes and upgrading buildings."""

    def __init__(self) -> None:
        super().__init__(timeout=None)  # persistent
        self.bot: Optional[commands.Bot] = None

    async def get_empire(self, interaction: discord.Interaction):
        """Fetch the empire document linked to this channel (diwan)."""
        if self.bot is None:
            self.bot = interaction.client
        channel_id = interaction.channel_id
        empire = await self.bot.empires.find_one({"channels.diwan_id": channel_id})
        return empire

    async def create_embed(self, bot: commands.Bot, empire: dict) -> discord.Embed:
        """Build an embed showing resources and building levels."""
        res = empire["resources"]
        bld = empire["buildings"]
        gov = empire["government_type"]
        embed = discord.Embed(
            title=f"🏰 {empire['empire_name']} – Imperial Treasury",
            color=discord.Color.gold(),
        )
        embed.add_field(name="💰 Gold", value=f"{res['gold']:,}", inline=True)
        embed.add_field(name="⛏️ Iron", value=f"{res['iron']:,}", inline=True)
        embed.add_field(name="🌾 Food", value=f"{res['food']:,}", inline=True)
        embed.add_field(
            name="🏗️ Buildings",
            value=(
                f"Castle Lv.{bld['castle']}\n"
                f"Mine Lv.{bld['mine']}\n"
                f"Farm Lv.{bld['farm']}\n"
                f"Barracks Lv.{bld['barracks']}"
            ),
            inline=False,
        )
        embed.add_field(name="⚖️ Government", value=gov, inline=True)
        embed.set_footer(text="Use the buttons below to manage your economy.")
        return embed

    @discord.ui.button(label="💰 Collect Taxes", style=discord.ButtonStyle.primary, custom_id="economy:collect")
    async def collect_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        empire = await self.get_empire(interaction)
        if not empire:
            await interaction.response.send_message("❌ Empire not found.", ephemeral=True)
            return

        # Check cooldown: must be at least 1 hour since last_collected
        now = datetime.utcnow()
        last = empire.get("last_collected")
        if last and (now - last).total_seconds() < 3600:
            remaining = int(3600 - (now - last).total_seconds())
            mins, secs = divmod(remaining, 60)
            await interaction.response.send_message(
                f"⏳ You can collect taxes again in {mins}m {secs}s.",
                ephemeral=True,
            )
            return

        # Calculate income
        bld = empire["buildings"]
        gold_inc = bld["castle"] * INCOME["gold"]
        iron_inc = bld["mine"] * INCOME["iron"]
        food_inc = bld["farm"] * INCOME["food"]
        # Food upkeep
        mil = empire["military"]
        total_units = mil["infantry"] + mil["archers"] + mil["cavalry"]
        food_cost = int(total_units * FOOD_UPKEEP_PER_UNIT)
        net_food = food_inc - food_cost

        # Update resources
        update = {
            "$inc": {
                "resources.gold": gold_inc,
                "resources.iron": iron_inc,
                "resources.food": net_food,
            },
            "$set": {"last_collected": now},
        }
        await self.bot.empires.update_one({"_id": empire["_id"]}, update)

        # Refresh empire data
        empire = await self.get_empire(interaction)  # re‑fetch
        embed = await self.create_embed(self.bot, empire)
        await interaction.response.edit_message(embed=embed, view=self)
        log.info(f"Taxes collected for {empire['empire_name']}")

    @discord.ui.button(label="⚒️ Upgrade Mine", style=discord.ButtonStyle.secondary, custom_id="economy:upgrade_mine")
    async def upgrade_mine_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.upgrade_building(interaction, "mine", "iron")

    @discord.ui.button(label="🌾 Upgrade Farm", style=discord.ButtonStyle.secondary, custom_id="economy:upgrade_farm")
    async def upgrade_farm_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.upgrade_building(interaction, "farm", "food")

    async def upgrade_building(self, interaction: discord.Interaction, building: str, resource_key: str) -> None:
        """Shared logic for upgrading a building."""
        empire = await self.get_empire(interaction)
        if not empire:
            await interaction.response.send_message("❌ Empire not found.", ephemeral=True)
            return

        current_level = empire["buildings"][building]
        base_cost = BUILDING_COSTS[building]
        cost = int(base_cost * (1.25 ** current_level))

        # Check resources
        if empire["resources"][resource_key] < cost:
            await interaction.response.send_message(
                f"❌ Not enough {resource_key}. Need {cost:,}, have {empire['resources'][resource_key]:,}.",
                ephemeral=True,
            )
            return

        # Defer because DB write may take a moment
        await interaction.response.defer(ephemeral=True, thinking=True)

        try:
            update = {
                "$inc": {
                    f"resources.{resource_key}": -cost,
                    f"buildings.{building}": 1,
                }
            }
            await self.bot.empires.update_one({"_id": empire["_id"]}, update)

            # Re‑fetch empire and refresh the UI
            empire = await self.get_empire(interaction)
            embed = await self.create_embed(self.bot, empire)
            # Edit the original message (the persistent view)
            await interaction.message.edit(embed=embed, view=self)
            await interaction.followup.send(
                f"✅ Upgraded {building.capitalize()} to Level {current_level+1}!",
                ephemeral=True,
            )
            log.info(f"{empire['empire_name']} upgraded {building} to Lv.{current_level+1}")
        except Exception as e:
            log.exception(f"Upgrade failed: {e}")
            await interaction.followup.send("❌ Upgrade failed due to an error.", ephemeral=True)


class EconomyCog(commands.Cog, name="Economy"):
    """Background resource loop and economy management."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.db = bot.db
        self.empires = bot.empires
        # The loop starts in cog_load
        self.resource_loop.start()

    def cog_unload(self) -> None:
        self.resource_loop.cancel()

    @tasks.loop(hours=1)
    async def resource_loop(self) -> None:
        """Hourly passive income update for all empires."""
        # Wait until bot is ready to avoid starting too early
        await self.bot.wait_until_ready()
        now = datetime.utcnow()

        async for empire in self.empires.find({}):
            # Only update if last_collected is at least 1 hour old
            last = empire.get("last_collected")
            if last and (now - last).total_seconds() < 3600:
                continue

            bld = empire["buildings"]
            mil = empire["military"]
            total_units = mil["infantry"] + mil["archers"] + mil["cavalry"]

            gold_inc = bld["castle"] * INCOME["gold"]
            iron_inc = bld["mine"] * INCOME["iron"]
            food_inc = bld["farm"] * INCOME["food"]
            food_cost = int(total_units * FOOD_UPKEEP_PER_UNIT)
            net_food = food_inc - food_cost

            try:
                await self.empires.update_one(
                    {"_id": empire["_id"]},
                    {
                        "$inc": {
                            "resources.gold": gold_inc,
                            "resources.iron": iron_inc,
                            "resources.food": net_food,
                        },
                        "$set": {"last_collected": now},
                    }
                )
            except Exception as e:
                log.error(f"Failed passive income for {empire['empire_name']}: {e}")

    @resource_loop.before_loop
    async def before_resource_loop(self) -> None:
        """Wait until the bot is ready before starting the loop."""
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(EconomyCog(bot))