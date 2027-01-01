import os
import asyncio

from discord.ext import commands
import discord

from cogs.verifysystem import VerifyButton, VoiceVerifyButtonView
from cogs.setupquote import QuoteView
from cogs.ticket import TicketView
from cogs.setup_minat import MinatView
from cogs.setup_game import GameView
from cogs.setup_botgame import BotGameView
from cogs.role_request import RoleRequestView

from dotenv import load_dotenv
from database import db

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN")

if not TOKEN:
    raise RuntimeError("DISCORD_TOKEN tidak ditemukan di environment variable")

# ==========================================================
# BOT
# ==========================================================

intents = discord.Intents.all()
bot = commands.Bot(command_prefix="!", intents=intents)


# ==========================================================
# READY
# ==========================================================

@bot.event
async def on_ready():
    print("=" * 50)
    print(f"Bot online sebagai {bot.user}")
    print("Persistent Views Loaded")
    print("=" * 50)


# ==========================================================
# LOAD COGS
# ==========================================================

async def load_cogs():
    cogs = [
        "cogs.system_monitor",
        "cogs.apipi",
        "cogs.post",
        "cogs.ai",
        "cogs.entrance",
        "cogs.greeting",
        "cogs.megagombal",
        "cogs.booster",
        "cogs.say",
        "cogs.afk",
        "cogs.autoemoji",
        "cogs.nzloyalist",
        "cogs.cantikganteng",
        "cogs.setup_game",
        "cogs.setup_botgame",
        "cogs.nanzteamevent",
        "cogs.setup_minat",
        "cogs.setupquote",
        "cogs.nanzquiz",
        "cogs.autoreply",
        "cogs.nanzpanel",
        "cogs.top_stats",
        "cogs.suggestion",
        "cogs.arcane_rank",
        "cogs.auto_comment_thread",
        "cogs.role_request",
        "cogs.staff_attendance",
        "cogs.staff_directory",
        "cogs.moderation",
        "cogs.warn",
        "cogs.verifygreeting",
        "cogs.ticket",
        "cogs.musicbotdirectory",
        "cogs.voice_control",
        "cogs.donation",
        "cogs.verifysystem",
        "cogs.nanzkelasticket",
        "cogs.nanzkelasadmin",
        "cogs.nanzchannelguide",
        "cogs.moddcrManager",
        "cogs.nanz_task",
        "cogs.about",
        "cogs.member_control",
        "cogs.staff_live_activity",
        "cogs.top_voice_alltime",
        "cogs.hall_of_time",
        "cogs.welcome",
    ]

    required_verification_cogs = {
        "cogs.verifygreeting",
        "cogs.verifysystem",
    }
    failed_required = []

    for cog in cogs:
        try:
            await bot.load_extension(cog)
            print(f"Loaded: {cog.split('.')[-1]}.py")
        except Exception as exc:
            print(f"Gagal load {cog.split('.')[-1]}.py: {exc}")
            if cog in required_verification_cogs:
                failed_required.append(cog)

    if failed_required:
        failed_names = ", ".join(failed_required)
        raise RuntimeError(
            "Cog verifikasi wajib gagal dimuat: "
            f"{failed_names}. Bot dihentikan agar tidak berjalan dengan "
            "fitur verifikasi yang diam-diam tidak aktif."
        )


# ==========================================================
# REGISTER PERSISTENT VIEWS
# ==========================================================

def register_persistent_views():
    # Verification member panel
    bot.add_view(VerifyButton(bot))

    # Tombol Join Voice Verif yang dipakai setelah formulir terkirim
    bot.add_view(VoiceVerifyButtonView(bot))

    # Quote
    bot.add_view(QuoteView(bot))

    # Ticket
    bot.add_view(TicketView())

    # Minat
    bot.add_view(MinatView())

    # Game
    bot.add_view(GameView())

    # Bot Game (OwO / UwU)
    bot.add_view(BotGameView())

    # Custom Role Request
    bot.add_view(RoleRequestView())

    print("Persistent Views berhasil didaftarkan.")


# ==========================================================
# MAIN
# ==========================================================

async def main():
    await db.connect()
    try:
        async with bot:
            await load_cogs()
            register_persistent_views()
            await bot.start(TOKEN)
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
