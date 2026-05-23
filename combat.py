"""
cogs/combat.py – Tactical combat engine (Rock‑Paper‑Scissors), grid map, and battle logs.
"""

import random
import logging
import math
from datetime import datetime, timezone
from typing import Dict, Optional, Tuple

import discord
from discord import app_commands
from discord.ext import commands

log = logging.getLogger("DiscordDynasties.Combat")

# Unit base stats
UNIT_POWER = {"infantry": 2, "archers": 3, "cavalry": 4}
UNIT_DEFENSE = {"infantry": 1, "archers": 1, "cavalry": 2}

# Tactical bonus matrix (Rock‑Paper‑Scissors)
BONUS_MAP = {
    ("infantry", "cavalry"): 0.2,   # infantry beats cavalry
    ("cavalry", "archers"): 0.2,    # cavalry beats archers
    ("archers", "infantry"): 0.2,   # archers beat infantry
}

# Infamy threshold for level difference
INFAMY_LEVEL_DIFF = 5

def empire_power(empire: dict) -> int:
    """Calculate total raw power of an empire's army."""
    mil = empire["military"]
    return (
        mil["infantry"] * UNIT_POWER["infantry"]
        + mil["archers"] * UNIT_POWER["archers"]
        + mil["cavalry"] * UNIT_POWER["cavalry"]
    )

def empire_level(empire: dict) -> int:
    """Simple level based on building totals + military size."""
    bld = empire["buildings"]
    mil = empire["military"]
    total_units = mil["infantry"] + mil["archers"] + mil["cavalry"]
    return bld["castle"] + bld["mine"] + bld["farm"] + bld["barracks"] + total_units // 5


class BattleView(discord.ui.View):
    """View for the defender to choose their tactic (sent in their war room)."""

    def __init__(self, cog: "CombatCog", attacker_id: int, attacker_empire: dict, defender_empire: dict, attacker_tactic: str) -> None:
        super().__init__(timeout=60.0)
        self.cog = cog
        self.attacker_id = attacker_id
        self.attacker_empire = attacker_empire
        self.defender_empire = defender_empire
        self.attacker_tactic = attacker_tactic
        self.defender_tactic: Optional[str] = None

    async def on_timeout(self) -> None:
        """If defender doesn't respond, choose a random tactic."""
        if self.defender_tactic is None:
            self.defender_tactic = random.choice(["infantry", "cavalry", "archers"])
            # Process the battle
            await self.cog.resolve_battle(
                self.attacker_id, self.attacker_empire, self.defender_empire,
                self.attacker_tactic, self.defender_tactic,
                interaction=None
            )

    @discord.ui.button(label="⚔️ Infantry", style=discord.ButtonStyle.danger, custom_id="battle:infantry")
    async def infantry(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.select_tactic(interaction, "infantry")

    @discord.ui.button(label="🏹 Archers", style=discord.ButtonStyle.danger, custom_id="battle:archers")
    async def archers(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.select_tactic(interaction, "archers")

    @discord.ui.button(label="🐴 Cavalry", style=discord.ButtonStyle.danger, custom_id="battle:cavalry")
    async def cavalry(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.select_tactic(interaction, "cavalry")

    async def select_tactic(self, interaction: discord.Interaction, tactic: str) -> None:
        self.defender_tactic = tactic
        # Disable all buttons
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(view=self)
        await self.cog.resolve_battle(
            self.attacker_id, self.attacker_empire, self.defender_empire,
            self.attacker_tactic, tactic,
            interaction=interaction
        )
        self.stop()


class CombatCog(commands.Cog, name="Combat"):
    """Handles /attack, /map, and battle resolution."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.db = bot.db
        self.empires = bot.empires
        self.battles = self.db["battles"]  # collection for battle logs

    @app_commands.command(name="attack", description="Launch an attack against another empire.")
    @app_commands.describe(target="The ruler (Discord member) you want to attack", tactic="Your battle tactic")
    @app_commands.choices(tactic=[
        app_commands.Choice(name="Infantry Focus", value="infantry"),
        app_commands.Choice(name="Archer Focus", value="archers"),
        app_commands.Choice(name="Cavalry Focus", value="cavalry"),
    ])
    async def attack(self, interaction: discord.Interaction, target: discord.Member, tactic: str) -> None:
        """Initiate an attack. Checks shields, infamy, and sends a view to the defender."""
        # Fetch attacker's empire
        attacker_empire = await self.empires.find_one({"owner_id": interaction.user.id})
        if not attacker_empire:
            await interaction.response.send_message("❌ You don't have an empire. Use /start first.", ephemeral=True)
            return

        # Fetch defender's empire
        defender_empire = await self.empires.find_one({"owner_id": target.id})
        if not defender_empire:
            await interaction.response.send_message("❌ That player doesn't have an empire.", ephemeral=True)
            return

        # Can't attack self
        if attacker_empire["_id"] == defender_empire["_id"]:
            await interaction.response.send_message("❌ You cannot attack yourself.", ephemeral=True)
            return

        # Check newbie shield
        now = datetime.utcnow()
        if defender_empire.get("shield_until") and defender_empire["shield_until"] > now:
            await interaction.response.send_message(
                "🛡️ That empire is protected by a newbie shield. You cannot attack them yet.",
                ephemeral=True,
            )
            return

        # Infamy / level difference check
        attacker_lvl = empire_level(attacker_empire)
        defender_lvl = empire_level(defender_empire)
        # If defender has infamy, ignore level restrictions
        if defender_empire.get("infamy", 0) <= 0:
            if attacker_lvl > defender_lvl + INFAMY_LEVEL_DIFF:
                await interaction.response.send_message(
                    "⚖️ The power difference is too great! Attacking a much weaker empire would bring infamy. "
                    "You can still attack, but it will increase your infamy (making you open to bounties). "
                    "Use `/attack` again if you wish to proceed despite the consequences.",
                    ephemeral=True,
                )
                return

        # Check if attacker has units
        if empire_power(attacker_empire) == 0:
            await interaction.response.send_message("❌ You have no military units to attack with!", ephemeral=True)
            return

        # Defer because we will send a message to defender's war room
        await interaction.response.defer(ephemeral=True, thinking=True)

        # Send battle request to defender's war room
        war_room_id = defender_empire["channels"]["war_room_id"]
        war_room = self.bot.get_channel(war_room_id)
        if not war_room:
            await interaction.followup.send(
                "❌ Could not reach the defender's war room. They may have deleted it.",
                ephemeral=True,
            )
            return

        # Create the view for the defender
        view = BattleView(self, interaction.user.id, attacker_empire, defender_empire, tactic)
        embed = discord.Embed(
            title="⚔️ Incoming Attack!",
            description=f"**{interaction.user.display_name}** is attacking with a **{tactic.capitalize()}** tactic!\n"
                        f"Choose your defensive tactic within 60 seconds.",
            color=discord.Color.red(),
        )
        try:
            msg = await war_room.send(content=f"{target.mention}, you are under attack!", embed=embed, view=view)
        except (discord.Forbidden, discord.HTTPException) as e:
            log.error(f"Could not send battle request to defender: {e}")
            await interaction.followup.send("❌ Failed to deliver battle request to the defender.", ephemeral=True)
            return

        await interaction.followup.send(
            f"⚔️ Attack launched against **{target.display_name}**. They have 60 seconds to choose a defense.",
            ephemeral=True,
        )

    async def resolve_battle(
        self,
        attacker_id: int,
        attacker_empire: dict,
        defender_empire: dict,
        attacker_tactic: str,
        defender_tactic: str,
        interaction: Optional[discord.Interaction] = None,
    ) -> None:
        """Compute battle outcome, update armies, and log."""
        # Determine tactical bonuses (one-sided, winner gets +20%)
        bonus_attacker = 0.0
        bonus_defender = 0.0
        if (attacker_tactic, defender_tactic) in BONUS_MAP:
            bonus_attacker = BONUS_MAP[(attacker_tactic, defender_tactic)]
        elif (defender_tactic, attacker_tactic) in BONUS_MAP:
            bonus_defender = BONUS_MAP[(defender_tactic, attacker_tactic)]

        # Calculate raw power
        ap = empire_power(attacker_empire)
        dp = empire_power(defender_empire)

        # Defense ratings (castle provides base defense)
        a_def = attacker_empire["buildings"]["castle"] * 3
        d_def = defender_empire["buildings"]["castle"] * 3

        # Effective damage
        a_damage = max((ap * (1 + bonus_attacker)) - d_def, 0)
        d_damage = max((dp * (1 + bonus_defender)) - a_def, 0)

        # Casualty ratios (max 50%)
        a_casualty_ratio = min(d_damage / (ap + 1), 0.5)
        d_casualty_ratio = min(a_damage / (dp + 1), 0.5)

        def apply_casualties(empire: dict, ratio: float) -> dict:
            """Return a dict with new military counts after casualties."""
            mil = empire["military"]
            new_mil = {}
            for unit in ("infantry", "archers", "cavalry"):
                loss = math.floor(mil[unit] * ratio)
                new_mil[unit] = max(mil[unit] - loss, 0)
            return new_mil

        new_attacker_mil = apply_casualties(attacker_empire, a_casualty_ratio)
        new_defender_mil = apply_casualties(defender_empire, d_casualty_ratio)

        # Update both empires in DB
        await self.empires.update_one(
            {"_id": attacker_empire["_id"]},
            {"$set": {f"military.{k}": v for k, v in new_attacker_mil.items()}}
        )
        await self.empires.update_one(
            {"_id": defender_empire["_id"]},
            {"$set": {f"military.{k}": v for k, v in new_defender_mil.items()}}
        )

        # Infamy handling
        infamy_gained = 0
        if empire_level(attacker_empire) > empire_level(defender_empire) + INFAMY_LEVEL_DIFF:
            infamy_gained = 1
            await self.empires.update_one(
                {"_id": attacker_empire["_id"]},
                {"$inc": {"infamy": 1}}
            )

        # Create battle log entry
        log_entry = {
            "attacker_id": attacker_empire["owner_id"],
            "defender_id": defender_empire["owner_id"],
            "attacker_tactic": attacker_tactic,
            "defender_tactic": defender_tactic,
            "attacker_casualties": {k: attacker_empire["military"][k] - new_attacker_mil[k] for k in new_attacker_mil},
            "defender_casualties": {k: defender_empire["military"][k] - new_defender_mil[k] for k in new_defender_mil},
            "timestamp": datetime.utcnow(),
        }
        await self.battles.insert_one(log_entry)

        # Send result embeds to both war rooms
        embed_attacker = discord.Embed(title="⚔️ Battle Report", color=discord.Color.blue())
        embed_attacker.add_field(name="Your Tactic", value=attacker_tactic.capitalize(), inline=True)
        embed_attacker.add_field(name="Defender Tactic", value=defender_tactic.capitalize(), inline=True)
        embed_attacker.add_field(name="Your Casualties",
                                value="\n".join(f"{u}: {new_attacker_mil[u]} remaining" for u in new_attacker_mil),
                                inline=False)
        if infamy_gained:
            embed_attacker.add_field(name="⚠️ Infamy", value="Your unprovoked aggression has earned you 1 Infamy point!", inline=False)

        embed_defender = discord.Embed(title="🛡️ Battle Report", color=discord.Color.dark_red())
        embed_defender.add_field(name="Attacker Tactic", value=attacker_tactic.capitalize(), inline=True)
        embed_defender.add_field(name="Your Tactic", value=defender_tactic.capitalize(), inline=True)
        embed_defender.add_field(name="Your Casualties",
                                value="\n".join(f"{u}: {new_defender_mil[u]} remaining" for u in new_defender_mil),
                                inline=False)

        # Send to attacker's war room
        a_war = self.bot.get_channel(attacker_empire["channels"]["war_room_id"])
        if a_war:
            await a_war.send(embed=embed_attacker)

        # Send to defender's war room
        d_war = self.bot.get_channel(defender_empire["channels"]["war_room_id"])
        if d_war:
            await d_war.send(embed=embed_defender)

        # If interaction (defender selected tactic), we already responded; else no need.
        log.info(f"Battle resolved: {attacker_empire['empire_name']} vs {defender_empire['empire_name']}")

    @app_commands.command(name="map", description="Display a 10x10 map showing empires near you.")
    async def map_command(self, interaction: discord.Interaction) -> None:
        """Generate a simple text‑based grid with your empire at the center."""
        await interaction.response.defer()

        empire = await self.empires.find_one({"owner_id": interaction.user.id})
        if not empire:
            await interaction.followup.send("❌ You don't have an empire.", ephemeral=True)
            return

        my_x, my_y = empire["coords"]["x"], empire["coords"]["y"]
        # Collect all empires and scale coordinates into 0‑9 grid
        empires_cursor = self.empires.find({})
        grid = [[" " for _ in range(10)] for _ in range(10)]

        # Place other empires as "O", ours as "X"
        async for e in empires_cursor:
            ex, ey = e["coords"]["x"], e["coords"]["y"]
            # Scale: divide by 100, clamp
            gx = min(max(ex // 100, 0), 9)
            gy = min(max(ey // 100, 0), 9)
            if e["_id"] == empire["_id"]:
                grid[gy][gx] = "X"
            else:
                # Only show if space not already occupied by "X"
                if grid[gy][gx] == " ":
                    grid[gy][gx] = "O"

        # Build string
        map_str = "  " + " ".join(str(i) for i in range(10)) + "\n"
        for y, row in enumerate(grid):
            map_str += f"{y} " + " ".join(row) + "\n"
        embed = discord.Embed(title="🗺️ World Map", description=f"```\n{map_str}```", color=discord.Color.dark_green())
        embed.set_footer(text="X = Your Empire | O = Other Empire")
        await interaction.followup.send(embed=embed)

    @app_commands.command(name="battle_log", description="Show your last 5 battles.")
    async def battle_log(self, interaction: discord.Interaction) -> None:
        empire = await self.empires.find_one({"owner_id": interaction.user.id})
        if not empire:
            await interaction.response.send_message("❌ You don't have an empire.", ephemeral=True)
            return
        user_id = interaction.user.id
        cursor = self.battles.find(
            {"$or": [{"attacker_id": user_id}, {"defender_id": user_id}]}
        ).sort("timestamp", -1).limit(5)
        entries = await cursor.to_list(length=5)
        if not entries:
            await interaction.response.send_message("📭 No recent battles.", ephemeral=True)
            return

        description = ""
        for i, battle in enumerate(entries, 1):
            attacker = battle["attacker_id"]
            defender = battle["defender_id"]
            # Determine role
            role = "⚔️ Attacker" if attacker == user_id else "🛡️ Defender"
            description += (
                f"**{i}.** {role} | Tactic: {battle['attacker_tactic'].capitalize()} vs {battle['defender_tactic'].capitalize()}\n"
                f"    Your losses: {battle['attacker_casualties'] if role == '⚔️ Attacker' else battle['defender_casualties']}\n"
            )

        embed = discord.Embed(title="📜 Battle History", description=description, color=discord.Color.dark_grey())
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(CombatCog(bot))