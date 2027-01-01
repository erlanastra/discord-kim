
# cogs/top_voice_alltime.py
# nanZ TOP VOICE ALL TIME
# Reads voice totals from the existing TopStats cog.
# Python 3.8+ | discord.py 2.x

import asyncio
import json
import logging
import os
import tempfile
import time
from datetime import timedelta

import discord
from discord.ext import commands, tasks


# ============================================================
# CONFIGURATION
# ============================================================

LIVE_CHANNEL_ID = 1588589979821670571

UPDATE_INTERVAL_SECONDS = 60
TOP_LIMIT = 10

PROJECT_ROOT = os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))
)

STATE_FILE = os.path.join(
    PROJECT_ROOT,
    "top_voice_alltime_state.json",
)

logger = logging.getLogger("nanZ-TopVoiceAllTime")


# ============================================================
# HELPERS
# ============================================================

def format_duration(seconds):
    seconds = max(0, int(seconds or 0))

    days, remainder = divmod(seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes = remainder // 60

    if days:
        return f"{days} hari {hours} jam"

    if hours:
        return f"{hours} jam {minutes} menit"

    return f"{minutes} menit"


def safe_name(name):
    name = discord.utils.escape_markdown(
        str(name or "Unknown")
    )
    return name.replace("@", "@\u200b")[:80]


def read_state():
    if not os.path.exists(STATE_FILE):
        return {}

    try:
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            data = json.load(file)

        return data if isinstance(data, dict) else {}

    except (OSError, json.JSONDecodeError):
        logger.warning("State Top Voice tidak dapat dibaca.")
        return {}


def write_state(data):
    directory = os.path.dirname(STATE_FILE)
    os.makedirs(directory, exist_ok=True)

    fd, temp_path = tempfile.mkstemp(
        prefix="top_voice_",
        suffix=".tmp",
        dir=directory,
    )

    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(data, file, indent=2)
            file.flush()
            os.fsync(file.fileno())

        os.replace(temp_path, STATE_FILE)

    finally:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass


# ============================================================
# TOP VOICE ALL TIME
# ============================================================

class TopVoiceAllTime(commands.Cog):

    def __init__(self, bot):
        self.bot = bot

        self.message = None
        self.state = read_state()

        self.update_lock = asyncio.Lock()

    async def cog_load(self):
        self.voice_update_loop.start()

        logger.info(
            "Top Voice All Time aktif | channel=%s",
            LIVE_CHANNEL_ID,
        )

    def cog_unload(self):
        self.voice_update_loop.cancel()

    # --------------------------------------------------------
    # CHANNEL
    # --------------------------------------------------------

    async def get_channel(self):

        channel = self.bot.get_channel(
            LIVE_CHANNEL_ID
        )

        if channel is None:
            try:
                channel = await self.bot.fetch_channel(
                    LIVE_CHANNEL_ID
                )

            except discord.NotFound:
                logger.error(
                    "Channel Top Voice tidak ditemukan."
                )
                return None

            except discord.Forbidden:
                logger.error(
                    "Bot tidak memiliki akses ke channel Top Voice."
                )
                return None

            except discord.HTTPException as exc:
                logger.warning(
                    "Gagal mengambil channel: %s",
                    exc,
                )
                return None

        if not hasattr(channel, "guild") or not hasattr(channel, "send"):
            logger.error("Target Top Voice bukan channel teks.")
            return None

        return channel

    # --------------------------------------------------------
    # TOPSTATS
    # --------------------------------------------------------

    def get_topstats(self):

        topstats = self.bot.get_cog("TopStats")

        if topstats is None:
            logger.warning(
                "Cog TopStats belum tersedia."
            )
            return None

        if not hasattr(topstats, "aggregate_general"):
            logger.error(
                "TopStats tidak memiliki aggregate_general()."
            )
            return None

        return topstats

    # --------------------------------------------------------
    # MEMBER NAME
    # --------------------------------------------------------

    async def get_member_name(self, guild, user_id):

        member = guild.get_member(user_id)

        if member is not None:
            return safe_name(member.display_name)

        try:
            member = await guild.fetch_member(user_id)

            return safe_name(member.display_name)

        except discord.NotFound:
            return f"User {user_id}"

        except discord.Forbidden:
            return f"User {user_id}"

        except discord.HTTPException:
            return f"User {user_id}"

    # --------------------------------------------------------
    # EMBED
    # --------------------------------------------------------

    async def build_embed(self, guild, totals):

        # Ignore zero-duration entries.
        ranking = [
            (user_id, int(seconds))
            for user_id, seconds in totals.items()
            if int(seconds) > 0
        ]

        ranking.sort(
            key=lambda item: item[1],
            reverse=True,
        )

        total_voice = sum(
            seconds for _, seconds in ranking
        )

        tracked_members = len(ranking)

        now_ts = int(time.time())

        embed = discord.Embed(
            title="nanZ • TOP VOICE",
            description=(
                "**ALL TIME**  ·  "
                f"Update <t:{now_ts}:R>"
            ),
            color=discord.Color.blurple(),
        )

        embed.add_field(
            name="MEMBERS",
            value=f"`{tracked_members:,}`",
            inline=True,
        )

        embed.add_field(
            name="TOTAL VOICE",
            value=f"`{format_duration(total_voice)}`",
            inline=True,
        )

        embed.add_field(
            name="RANKING",
            value=(
                f"`TOP {min(TOP_LIMIT, tracked_members)}`"
            ),
            inline=True,
        )

        if not ranking:
            embed.add_field(
                name="TOP VOICE RANKING",
                value="Belum ada data aktivitas voice.",
                inline=False,
            )

        else:
            lines = []

            medals = {
                1: "<a:nama_emoji:1550870838947872829>",
                2: "<a:nama_emoji:1550871079914962975>",
                3: "<a:nama_emoji:1557778384333971546>",
            }

            for index, (user_id, seconds) in enumerate(
                ranking[:TOP_LIMIT],
                start=1,
            ):
                name = await self.get_member_name(
                    guild,
                    user_id,
                )

                rank = medals.get(
                    index,
                    f"**{index:02d}.**",
                )

                lines.append(
                    f"{rank} **{name}**\n"
                    f"　↳ 🎙️ `{format_duration(seconds)}`"
                )

            embed.add_field(
                name="LEADERBOARD · ALL TIME",
                value="\n".join(lines),
                inline=False,
            )

        embed.set_footer(
            text=(
                "TopStats  ·  All-time voice duration  ·  "
                f"Refresh {UPDATE_INTERVAL_SECONDS}s"
            )
        )

        return embed

    # --------------------------------------------------------
    # MESSAGE
    # --------------------------------------------------------

    async def get_or_create_message(self, channel):

        if self.message is not None:
            return self.message

        message_id = self.state.get("message_id")

        if message_id:
            try:
                self.message = await channel.fetch_message(
                    int(message_id)
                )

                return self.message

            except discord.NotFound:
                logger.info(
                    "Pesan Top Voice lama tidak ditemukan."
                )

            except discord.Forbidden:
                logger.error(
                    "Bot tidak bisa membaca pesan Top Voice."
                )
                return None

            except discord.HTTPException as exc:
                logger.warning(
                    "Gagal mengambil pesan Top Voice: %s",
                    exc,
                )
                return None

        try:
            self.message = await channel.send(
                "⏳ **Menyiapkan Top Voice All Time...**"
            )

        except discord.Forbidden:
            logger.error(
                "Bot tidak memiliki izin mengirim pesan."
            )
            return None

        except discord.HTTPException as exc:
            logger.warning(
                "Gagal membuat pesan Top Voice: %s",
                exc,
            )
            return None

        self.state = {
            "channel_id": LIVE_CHANNEL_ID,
            "message_id": self.message.id,
        }

        write_state(self.state)

        return self.message

    # --------------------------------------------------------
    # UPDATE PANEL
    # --------------------------------------------------------

    async def update_panel(self):

        async with self.update_lock:

            channel = await self.get_channel()

            if channel is None:
                return

            guild = channel.guild

            topstats = self.get_topstats()

            if topstats is None:
                return

            # "all" means accumulated data from every recorded day.
            # Active voice sessions are included by TopStats.

            totals = topstats.aggregate_general(
                guild,
                "voice_seconds",
                "all",
            )

            embed = await self.build_embed(
                guild,
                totals,
            )

            message = await self.get_or_create_message(
                channel
            )

            if message is None:
                return

            try:
                await message.edit(
                    content=None,
                    embed=embed,
                )

            except discord.NotFound:
                self.message = None
                self.state = {}

                write_state(self.state)

                logger.info(
                    "Pesan Top Voice dihapus; "
                    "akan dibuat ulang pada update berikutnya."
                )

            except discord.Forbidden:
                logger.error(
                    "Bot tidak memiliki izin mengedit pesan Top Voice."
                )

            except discord.HTTPException as exc:
                logger.warning(
                    "Gagal memperbarui Top Voice: %s",
                    exc,
                )

    # --------------------------------------------------------
    # UPDATE LOOP
    # --------------------------------------------------------

    @tasks.loop(seconds=UPDATE_INTERVAL_SECONDS)
    async def voice_update_loop(self):

        try:
            await self.update_panel()

        except asyncio.CancelledError:
            raise

        except Exception:
            logger.exception(
                "Terjadi kesalahan pada Top Voice All Time."
            )

    @voice_update_loop.before_loop
    async def before_voice_update_loop(self):
        await self.bot.wait_until_ready()


# ============================================================
# SETUP
# ============================================================

async def setup(bot):

    await bot.add_cog(
        TopVoiceAllTime(bot)
    )

    logger.info(
        "TopVoiceAllTime berhasil dimuat."
    )
