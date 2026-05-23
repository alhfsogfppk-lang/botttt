"""
main.py – Discord Dynasties Bot Entry Point
Handles MongoDB connection, global error handling, persistent views, and bot startup.
All user-facing messages are fully localized in Arabic.
"""

import os
import logging
import asyncio
from datetime import datetime
from typing import Optional

import discord
from discord.ext import commands
from motor.motor_asyncio import AsyncIOMotorClient

# إعداد السجلات للمطورين (تظل بالإنجليزية لمتابعة الأخطاء عالمياً)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
log = logging.getLogger("DiscordDynasties")

class DiscordDynastiesBot(commands.Bot):
    """Custom Bot subclass with Motor client and persistent view management."""

    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.members = True          # مطلوب لمنح الرتب تلقائياً للاعبين الجدد
        intents.message_content = False # الأوامر تفاعلية (Slash Commands) ولا تحتاج لقراءة الشات
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
        )
        self.mongo_client: Optional[AsyncIOMotorClient] = None
        self.db = None
        self.empires = None

    async def setup_hook(self) -> None:
        """Called once before the bot starts running."""
        # الاتصال بقاعدة البيانات
        mongo_uri = os.getenv("MONGO_URI")
        if not mongo_uri:
            raise RuntimeError("MONGO_URI environment variable not set.")
        self.mongo_client = AsyncIOMotorClient(mongo_uri)
        self.db = self.mongo_client["discord_dynasties"]
        self.empires = self.db["empires"]
        log.info("Connected to MongoDB.")

        # تحميل ملفات اللعبة الأساسية (Cogs)
        for cog in ("cogs.onboarding", "cogs.economy", "cogs.combat"):
            try:
                await self.load_extension(cog)
                log.info(f"Cog loaded: {cog}")
            except Exception as e:
                log.exception(f"Failed to load cog {cog}: {e}")

        # تسجيل الأزرار المستمرة في الخلفية بعد جاهزية البوت
        self.loop.create_task(self.register_persistent_views_after_ready())

    async def on_ready(self) -> None:
        log.info(f"Logged in as {self.user} (ID: {self.user.id})")

    async def register_persistent_views_after_ready(self) -> None:
        """Wait until the bot is fully ready, then re-register EconomyViews for all empires."""
        await self.wait_until_ready()
        # استيراد الواجهة من ملف الاقتصاد لمنع التداخل البرمجي
        from cogs.economy import EconomyView

        async for empire in self.empires.find({"economy_message_id": {"$exists": True}}):
            diwan_id = empire.get("channels", {}).get("diwan_id")
            message_id = empire.get("economy_message_id")
            if not diwan_id or not message_id:
                continue

            channel = self.get_channel(diwan_id)
            if not channel:
                continue

            try:
                msg = await channel.fetch_message(message_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                log.warning(f"Economy message {message_id} for empire {empire['empire_name']} not found, creating new one.")
                # إعادة إنشاء رسالة الديوان الملكي إذا حُذفت بالخطأ
                try:
                    view = EconomyView()
                    embed = await view.create_embed(self, empire)
                    msg = await channel.send(embed=embed, view=view)
                    await self.empires.update_one(
                        {"_id": empire["_id"]},
                        {"$set": {"economy_message_id": msg.id}}
                    )
                except Exception as e:
                    log.exception(f"Failed to recreate economy message: {e}")
                continue

            # إعادة ربط الأزرار بالرسالة الحالية ليظل التفاعل يعمل
            view = EconomyView()
            self.add_view(view, message_id=msg.id)
            log.info(f"Re‑registered economy view for {empire['empire_name']}")

    async def on_app_command_error(
        self, interaction: discord.Interaction, error: discord.app_commands.AppCommandError
    ) -> None:
        """نظام معالجة الأخطاء العالمي - واجهة عربية بالكامل للاعبين"""
        if isinstance(error, discord.app_commands.CommandOnCooldown):
            await interaction.response.send_message(
                f"⏳ هذا الأمر في فترة تهدئة مؤقتة. يرجى المحاولة مجدداً بعد {error.retry_after:.1f} ثانية.",
                ephemeral=True,
            )
        elif isinstance(error, discord.app_commands.MissingPermissions):
            await interaction.response.send_message(
                "🚫 عذراً، أنت لا تمتلك الصلاحيات الكافية لتنفيذ هذا الأمر الإداري.", ephemeral=True
            )
        elif isinstance(error, discord.app_commands.BotMissingPermissions):
            await interaction.response.send_message(
                "🛠️ أحتاج إلى صلاحيات إضافية في السيرفر (إدارة القنوات/الرتب) لأتمكن من تنفيذ هذا الإجراء.", ephemeral=True
            )
        else:
            log.error(f"Unhandled command error from {interaction.user}: {error}", exc_info=True)
            # رد آمن وسري للاعب في حال حدوث خطأ برمجي غير متوقع
            try:
                error_msg = "❌ حدث خطأ غير متوقع في النظام. تم تسجيل المشكلة وإبلاغ المطورين لحلها."
                if not interaction.response.is_done():
                    await interaction.response.send_message(error_msg, ephemeral=True)
                else:
                    await interaction.followup.send(error_msg, ephemeral=True)
            except discord.HTTPException:
                pass


# تشغيل البوت
bot = DiscordDynastiesBot()

if __name__ == "__main__":
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise RuntimeError("DISCORD_TOKEN environment variable not set.")
    bot.run(token)
