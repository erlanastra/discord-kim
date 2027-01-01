
# cogs/staff_live_activity.py
# Live activity panel for nanZ Staff.
# Reads CHAT and VOICE totals from the existing TopStats cog.
# This cog intentionally does NOT collect messages or voice sessions itself.
# Python 3.8+ | discord.py 2.x

import asyncio
import json
import logging
import os
import tempfile
import time
from datetime import datetime, timedelta, timezone

import discord
from discord.ext import commands, tasks


# ============================================================
# CONFIGURATION
# ============================================================

STAFF_ROLE_ID = 1515023431815528468
LIVE_CHANNEL_ID = 1588528458764656782

UPDATE_INTERVAL_SECONDS = 60

WIB = timezone(timedelta(hours=7))

ROSTER_CACHE_SECONDS = 600
ROSTER_RETRY_SECONDS = 60

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_FILE = os.path.join(BASE_DIR, "staff_live_activity_state.json")

logger = logging.getLogger("nanZ-StaffLiveActivity")


# ============================================================
# HELPERS
# ============================================================

def format_voice_duration(seconds):
    """Format voice duration into a compact readable form."""
    seconds = max(0, int(seconds or 0))

    days, remainder = divmod(seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, _ = divmod(remainder, 60)

    if days:
        return f"{days}h {hours}j"
    if hours:
        return f"{hours}j {minutes}m"
    if minutes:
        return f"{minutes}m"
    return f"{seconds}d"


def safe_display_name(name):
    """Escape Markdown and prevent accidental mentions."""
    name = discord.utils.escape_markdown(str(name or "Unknown"))
    return name.replace("@", "@\u200b")[:80]


def read_state():
    if not os.path.exists(STATE_FILE):
        return {}

    try:
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            data = json.load(file)

        return data if isinstance(data, dict) else {}

    except (OSError, json.JSONDecodeError):
        logger.warning("State panel tidak dapat dibaca; pesan baru akan dibuat.")
        return {}


def write_state(data):
    """Atomic write to prevent corrupted state files."""
    directory = os.path.dirname(STATE_FILE)
    os.makedirs(directory, exist_ok=True)

    fd, temp_path = tempfile.mkstemp(
        prefix="staff_live_",
        suffix=".tmp",
        dir=directory,
    )

    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, indent=2)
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
# STAFF LIVE ACTIVITY COG
# ============================================================

class StaffLiveActivity(commands.Cog):
    """Live Staff activity panel using existing TopStats data."""

    def __init__(self, bot):
        self.bot = bot

        self.message = None
        self._state = read_state()

        self._staff_names = {}
        self._roster_loaded_at = 0.0
        self._roster_dirty = True
        self._roster_retry_after = 0.0

        self._update_lock = asyncio.Lock()

    async def cog_load(self):
        self.live_update_loop.start()

        logger.info(
            "Staff live activity aktif | role=%s | channel=%s | interval=%ss",
            STAFF_ROLE_ID,
            LIVE_CHANNEL_ID,
            UPDATE_INTERVAL_SECONDS,
        )

    def cog_unload(self):
        self.live_update_loop.cancel()

    # --------------------------------------------------------
    # TOPSTATS CONNECTION
    # --------------------------------------------------------

    def get_topstats(self):
        """Get the existing TopStats cog."""
        cog = self.bot.get_cog("TopStats")

        if cog is None:
            return None

        if not hasattr(cog, "aggregate_general"):
            logger.error("Cog TopStats tidak memiliki aggregate_general().")
            return None

        return cog

    async def get_target_channel(self):
        channel = self.bot.get_channel(LIVE_CHANNEL_ID)

        if channel is None:
            try:
                channel = await self.bot.fetch_channel(LIVE_CHANNEL_ID)

            except discord.NotFound:
                logger.error(
                    "Channel live activity tidak ditemukan: %s",
                    LIVE_CHANNEL_ID,
                )
                return None

            except discord.Forbidden:
                logger.error(
                    "Bot tidak memiliki akses membaca channel %s",
                    LIVE_CHANNEL_ID,
                )
                return None

            except discord.HTTPException as exc:
                logger.warning("Gagal mengambil channel live activity: %s", exc)
                return None

        if not hasattr(channel, "send") or not hasattr(channel, "guild"):
            logger.error("Target live activity bukan channel teks.")
            return None

        return channel

    # --------------------------------------------------------
    # STAFF ROSTER CACHE
    # --------------------------------------------------------

    def invalidate_roster(self):
        self._roster_dirty = True

    async def refresh_staff_roster(self, guild, role):
        """Fetch all human members holding the Staff role."""
        now = time.monotonic()

        if now < self._roster_retry_after:
            return bool(self._staff_names)

        if (
            not self._roster_dirty
            and self._staff_names
            and now - self._roster_loaded_at < ROSTER_CACHE_SECONDS
        ):
            return True

        if (
            not self._roster_dirty
            and now - self._roster_loaded_at < ROSTER_CACHE_SECONDS
        ):
            return True

        new_roster = {}
        scanned = 0

        try:
            async for member in guild.fetch_members(limit=None):
                scanned += 1

                if not member.bot and member.get_role(role.id) is not None:
                    new_roster[member.id] = member.display_name

                if scanned % 250 == 0:
                    await asyncio.sleep(0)

        except discord.Forbidden:
            self._roster_retry_after = now + ROSTER_RETRY_SECONDS

            logger.error(
                "Gagal membaca semua anggota. Aktifkan Server Members Intent "
                "dan pastikan bot memiliki izin yang diperlukan."
            )

            return bool(self._staff_names)

        except discord.HTTPException as exc:
            self._roster_retry_after = now + ROSTER_RETRY_SECONDS

            logger.warning(
                "Gagal mengambil daftar Staff dari Discord: %s",
                exc,
            )

            return bool(self._staff_names)

        self._staff_names = new_roster
        self._roster_loaded_at = time.monotonic()
        self._roster_dirty = False
        self._roster_retry_after = 0.0

        logger.info(
            "Roster Staff diperbarui: %s anggota (scan %s member).",
            len(new_roster),
            scanned,
        )

        return True

    @commands.Cog.listener()
    async def on_member_join(self, member):
        if any(role.id == STAFF_ROLE_ID for role in member.roles):
            self.invalidate_roster()

    @commands.Cog.listener()
    async def on_member_remove(self, member):
        if (
            member.id in self._staff_names
            or any(role.id == STAFF_ROLE_ID for role in member.roles)
        ):
            self.invalidate_roster()

    @commands.Cog.listener()
    async def on_member_update(self, before, after):
        before_has_staff = any(
            role.id == STAFF_ROLE_ID for role in before.roles
        )
        after_has_staff = any(
            role.id == STAFF_ROLE_ID for role in after.roles
        )

        if before_has_staff != after_has_staff:
            self.invalidate_roster()

    # --------------------------------------------------------
    # EMBED
    # --------------------------------------------------------

    def build_embed(self, guild, role, chat_totals, voice_totals):

        # Normalize chat and voice separately.
        # Both metrics have equal weight: 50% Chat + 50% Voice.

        staff_ids = list(self._staff_names.keys())

        chat_values = {
            uid: max(0, int(chat_totals.get(uid, 0) or 0))
            for uid in staff_ids
        }

        voice_values = {
            uid: max(0, int(voice_totals.get(uid, 0) or 0))
            for uid in staff_ids
        }

        max_chat = max(chat_values.values(), default=0)
        max_voice = max(voice_values.values(), default=0)

        activity_scores = {}

        for uid in staff_ids:
            chat_score = (
                chat_values[uid] / max_chat
                if max_chat else 0
            )

            voice_score = (
                voice_values[uid] / max_voice
                if max_voice else 0
            )

            activity_scores[uid] = (
                chat_score * 0.5
            ) + (
                voice_score * 0.5
            )

        # Sort from highest activity score to lowest.
        staff_ids.sort(
            key=lambda uid: (
                activity_scores[uid],
                chat_values[uid],
                voice_values[uid],
                self._staff_names[uid].casefold(),
            ),
            reverse=True,
        )

        total_chat = sum(chat_values.values())
        total_voice = sum(voice_values.values())

        now_ts = int(time.time())
        now = datetime.now(WIB)

        current_month = now.strftime("%Y-%m")
        month_label = now.strftime("%B %Y")

        # Main panel
        embed = discord.Embed(
            title="nanZ • STAFF ACTIVITY",
            description=(
                f"`{month_label.upper()}`  ·  {role.name}  ·  "
                f"Update <t:{now_ts}:R>"
            ),
            color=discord.Color.blurple(),
            timestamp=datetime.now(timezone.utc),
        )

        # Summary
        embed.add_field(
            name="STAFF",
            value=f"`{len(staff_ids)}`",
            inline=True,
        )

        embed.add_field(
            name="TOTAL CHAT",
            value=f"`{total_chat:,}`",
            inline=True,
        )

        embed.add_field(
            name="TOTAL VOICE",
            value=f"`{format_voice_duration(total_voice)}`",
            inline=True,
        )

        if not staff_ids:
            embed.add_field(
                name="RANKING",
                value="Belum ada anggota Staff.",
                inline=False,
            )

        else:
            lines = []

            for index, user_id in enumerate(staff_ids, start=1):
                name = safe_display_name(
                    self._staff_names[user_id]
                )

                chat_count = chat_values[user_id]
                voice_seconds = voice_values[user_id]

                activity_percent = round(
                    activity_scores[user_id] * 100
                )
                rank_label = {
                    1: "<a:nama_emoji:1550870838947872829>",
                    2: "<a:nama_emoji:1550871079914962975>",
                    3: "<a:nama_emoji:1557778384333971546>",
                }.get(index, f"**{index:02d}.**")

                lines.append(
                    f"{rank_label} **{name}**  ·  **{activity_percent}%**\n"
                    f"　↳ Chat: `{chat_count:,} pesan`"
                    f"　·　Voice: `{format_voice_duration(voice_seconds)}`"
                )
                
            # Split fields to respect Discord's 1024-character limit.
            chunks = []
            current = []
            current_length = 0

            for line in lines:
                line_length = len(line) + 1

                if (
                    current
                    and current_length + line_length > 1000
                ):
                    chunks.append("\n".join(current))
                    current = []
                    current_length = 0

                current.append(line)
                current_length += line_length

            if current:
                chunks.append("\n".join(current))

            for page_index, chunk in enumerate(chunks, start=1):

                field_name = (
                    "RANKING  ·  CHAT 50% + VOICE 50%"
                    if len(chunks) == 1
                    else f"RANKING  ·  BAGIAN {page_index}/{len(chunks)}"
                )

                embed.add_field(
                    name=field_name,
                    value=chunk,
                    inline=False,
                )

        embed.set_footer(
            text=(
                f"TopStats  ·  Bobot aktivitas 50:50  ·  "
                f"Refresh {UPDATE_INTERVAL_SECONDS}s"
            )
        )

        return embed

    # --------------------------------------------------------
    # MESSAGE MANAGEMENT
    # --------------------------------------------------------

    async def get_or_create_message(self, channel):

        if self.message is not None:
            return self.message

        message_id = self._state.get("message_id")

        if message_id:
            try:
                self.message = await channel.fetch_message(
                    int(message_id)
                )

                return self.message

            except discord.NotFound:
                logger.info(
                    "Pesan live activity lama sudah dihapus; "
                    "membuat pesan baru."
                )

            except discord.Forbidden:
                logger.error(
                    "Bot tidak memiliki izin membaca pesan live activity."
                )
                return None

            except discord.HTTPException as exc:
                logger.warning(
                    "Gagal mengambil pesan live activity: %s",
                    exc,
                )
                return None

        try:
            self.message = await channel.send(
                "⏳ **Menyiapkan Live Staff Activity...**"
            )

        except discord.Forbidden:
            logger.error(
                "Bot tidak memiliki izin mengirim pesan "
                "ke channel live activity."
            )
            return None

        except discord.HTTPException as exc:
            logger.warning(
                "Gagal membuat pesan live activity: %s",
                exc,
            )
            return None

        self._state = {
            "channel_id": LIVE_CHANNEL_ID,
            "message_id": self.message.id,
        }

        write_state(self._state)

        return self.message

    # --------------------------------------------------------
    # UPDATE
    # --------------------------------------------------------

    async def update_panel(self):

        async with self._update_lock:

            channel = await self.get_target_channel()

            if channel is None:
                return

            guild = channel.guild

            role = guild.get_role(STAFF_ROLE_ID)

            if role is None:
                logger.error(
                    "Role Staff %s tidak ditemukan di server %s.",
                    STAFF_ROLE_ID,
                    guild.name,
                )
                return

            topstats = self.get_topstats()

            if topstats is None:
                logger.warning(
                    "Menunggu cog TopStats tersedia; panel belum diperbarui."
                )
                return

            # Read existing TopStats aggregates directly.
            # This cog does not collect messages or voice sessions.

            roster_ok = await self.refresh_staff_roster(
                guild,
                role,
            )

            if not roster_ok:
                logger.warning(
                    "Roster Staff belum tersedia; panel belum diperbarui."
                )
                return

            # Current calendar month based on WIB.
            current_month = datetime.now(WIB).strftime("%Y-%m")

            chat_totals = topstats.aggregate_general(
                guild,
                "chat",
                current_month,
            )

            voice_totals = topstats.aggregate_general(
                guild,
                "voice_seconds",
                current_month,
            )

            embed = self.build_embed(
                guild,
                role,
                chat_totals,
                voice_totals,
            )

            message = await self.get_or_create_message(channel)

            if message is None:
                return

            try:
                await message.edit(
                    content=None,
                    embed=embed,
                )

            except discord.NotFound:
                self.message = None
                self._state = {}

                write_state(self._state)

                logger.info(
                    "Pesan live activity hilang; "
                    "akan dibuat ulang pada update berikutnya."
                )

            except discord.Forbidden:
                logger.error(
                    "Bot tidak memiliki izin mengedit pesan live activity."
                )

            except discord.HTTPException as exc:
                logger.warning(
                    "Gagal memperbarui panel Staff: %s",
                    exc,
                )

    @tasks.loop(seconds=UPDATE_INTERVAL_SECONDS)
    async def live_update_loop(self):

        try:
            await self.update_panel()

        except asyncio.CancelledError:
            raise

        except Exception:
            logger.exception(
                "Terjadi kesalahan pada live Staff activity."
            )

    @live_update_loop.before_loop
    async def before_live_update_loop(self):
        await self.bot.wait_until_ready()


# ============================================================
# SETUP
# ============================================================

async def setup(bot):

    if not bot.intents.members:
        logger.warning(
            "intents.members=False. Roster Staff mungkin tidak dapat "
            "dibaca lengkap. Aktifkan Server Members Intent "
            "di bot.py dan Developer Portal."
        )

    await bot.add_cog(
        StaffLiveActivity(bot)
    )

    logger.info(
        "StaffLiveActivity cog berhasil dimuat."
    )
