
import os
import sqlite3
import asyncio

from datetime import datetime, timedelta, timezone

from discord.ext import commands


# ==========================================================
# CONFIGURATION
# ==========================================================

WIB = timezone(timedelta(hours=7))

PROJECT_ROOT = os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))
)

DB_PATH = os.path.join(
    PROJECT_ROOT,
    "ml_activity.db"
)

HEARTBEAT_INTERVAL = 30
MAX_HEARTBEAT_GAP = 120

SNAPSHOT_HOUR = 0
SNAPSHOT_MINUTE = 15

MEMBER_YIELD_INTERVAL = 100


# ==========================================================
# DATETIME HELPERS
# ==========================================================

def now_wib():
    return datetime.now(WIB)


def to_iso(value):

    if value is None:
        return None

    if value.tzinfo is None:
        value = value.replace(tzinfo=WIB)

    return value.astimezone(WIB).isoformat()


def parse_datetime(value):

    if not value:
        return None

    try:
        result = datetime.fromisoformat(value)

        if result.tzinfo is None:
            result = result.replace(tzinfo=WIB)

        return result.astimezone(WIB)

    except (TypeError, ValueError):
        return None


def date_start(day):

    return datetime.combine(
        datetime.fromisoformat(day).date(),
        datetime.min.time(),
        tzinfo=WIB
    )


def date_end(day):

    return date_start(day) + timedelta(days=1)


# ==========================================================
# COLLECTOR
# ==========================================================

class MLActivityCollector(commands.Cog):

    def __init__(self, bot):

        self.bot = bot

        self.db = sqlite3.connect(
            DB_PATH,
            timeout=30
        )

        self.db.row_factory = sqlite3.Row

        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA busy_timeout=30000")

        self.worker_task = None

        # Lock untuk snapshot.
        self._lock = asyncio.Lock()

        # Lock untuk riwayat keanggotaan.
        self._membership_lock = asyncio.Lock()

        self._closed = False

        self.init_database()

    # ======================================================
    # DATABASE
    # ======================================================

    def init_database(self):

        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS collector_meta (
                meta_key TEXT PRIMARY KEY,
                meta_value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS members (
                guild_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                joined_at TEXT,
                left_at TEXT,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS membership_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                event_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS membership_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                joined_at TEXT NOT NULL,
                left_at TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_membership_sessions
            ON membership_sessions (
                guild_id,
                user_id,
                joined_at
            );

            CREATE TABLE IF NOT EXISTS coverage_days (
                guild_id TEXT NOT NULL,
                activity_date TEXT NOT NULL,
                first_heartbeat_at TEXT,
                last_heartbeat_at TEXT,
                heartbeat_count INTEGER NOT NULL DEFAULT 0,
                invalid_reason TEXT,
                PRIMARY KEY (guild_id, activity_date)
            );

            CREATE TABLE IF NOT EXISTS daily_activity (
                guild_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                activity_date TEXT NOT NULL,
                chat_count INTEGER NOT NULL DEFAULT 0,
                voice_seconds INTEGER NOT NULL DEFAULT 0,
                voice_available INTEGER NOT NULL DEFAULT 1,
                captured_at TEXT NOT NULL,
                PRIMARY KEY (
                    guild_id,
                    user_id,
                    activity_date
                )
            );

            CREATE TABLE IF NOT EXISTS daily_snapshots (
                guild_id TEXT NOT NULL,
                activity_date TEXT NOT NULL,
                snapshot_at TEXT NOT NULL,
                member_count INTEGER NOT NULL,
                roster_verified INTEGER NOT NULL,
                PRIMARY KEY (guild_id, activity_date)
            );
        """)

        self.db.execute("""
            INSERT OR IGNORE INTO collector_meta (
                meta_key,
                meta_value
            )
            VALUES (?, ?)
        """, (
            "first_full_day",
            (
                now_wib().date() + timedelta(days=1)
            ).isoformat()
        ))

        self.db.commit()

    def get_meta(self, key):

        row = self.db.execute("""
            SELECT meta_value
            FROM collector_meta
            WHERE meta_key = ?
        """, (key,)).fetchone()

        return row["meta_value"] if row else None

    def set_meta(self, key, value):

        self.db.execute("""
            INSERT INTO collector_meta (
                meta_key,
                meta_value
            )
            VALUES (?, ?)

            ON CONFLICT(meta_key)
            DO UPDATE SET
                meta_value = excluded.meta_value
        """, (
            key,
            str(value)
        ))

    def snapshot_exists(self, guild_id, activity_date):

        row = self.db.execute("""
            SELECT 1
            FROM daily_snapshots
            WHERE guild_id = ?
              AND activity_date = ?
        """, (
            str(guild_id),
            activity_date
        )).fetchone()

        return row is not None

    # ======================================================
    # COVERAGE VALIDATION
    # ======================================================

    def invalidate_day(self, guild_id, day, reason):

        self.db.execute("""
            INSERT INTO coverage_days (
                guild_id,
                activity_date,
                invalid_reason
            )
            VALUES (?, ?, ?)

            ON CONFLICT(guild_id, activity_date)
            DO UPDATE SET
                invalid_reason = COALESCE(
                    coverage_days.invalid_reason,
                    excluded.invalid_reason
                )
        """, (
            str(guild_id),
            day,
            reason
        ))

    def invalidate_range(
        self,
        guild_id,
        start,
        end,
        reason
    ):

        if start is None or end is None or end <= start:
            return

        cursor = start.date()

        while cursor <= end.date():

            day = cursor.isoformat()

            start_of_day = date_start(day)
            end_of_day = date_end(day)

            if start < end_of_day and end > start_of_day:

                self.invalidate_day(
                    guild_id,
                    day,
                    reason
                )

            cursor += timedelta(days=1)

    def record_heartbeat(self, guild_id, timestamp):

        guild_id = str(guild_id)

        day = timestamp.date().isoformat()
        stamp = to_iso(timestamp)

        key = "last_heartbeat:" + guild_id

        previous = parse_datetime(
            self.get_meta(key)
        )

        if previous is not None:

            gap = (
                timestamp - previous
            ).total_seconds()

            if gap < 0:

                self.invalidate_day(
                    guild_id,
                    day,
                    "heartbeat_clock_reversed"
                )

            elif gap > MAX_HEARTBEAT_GAP:

                self.invalidate_range(
                    guild_id,
                    previous,
                    timestamp,
                    "heartbeat_gap"
                )

        self.db.execute("""
            INSERT INTO coverage_days (
                guild_id,
                activity_date,
                first_heartbeat_at,
                last_heartbeat_at,
                heartbeat_count
            )
            VALUES (?, ?, ?, ?, 1)

            ON CONFLICT(guild_id, activity_date)
            DO UPDATE SET
                first_heartbeat_at = CASE
                    WHEN coverage_days.first_heartbeat_at IS NULL
                    THEN excluded.first_heartbeat_at
                    WHEN excluded.first_heartbeat_at
                         < coverage_days.first_heartbeat_at
                    THEN excluded.first_heartbeat_at
                    ELSE coverage_days.first_heartbeat_at
                END,

                last_heartbeat_at = excluded.last_heartbeat_at,

                heartbeat_count =
                    coverage_days.heartbeat_count + 1
        """, (
            guild_id,
            day,
            stamp,
            stamp
        ))

        self.db.execute("""
            INSERT INTO collector_meta (
                meta_key,
                meta_value
            )
            VALUES (?, ?)

            ON CONFLICT(meta_key)
            DO UPDATE SET
                meta_value = excluded.meta_value
        """, (
            key,
            stamp
        ))

        self.db.commit()

    def coverage_is_complete(self, guild_id, day):

        row = self.db.execute("""
            SELECT *
            FROM coverage_days
            WHERE guild_id = ?
              AND activity_date = ?
        """, (
            str(guild_id),
            day
        )).fetchone()

        if row is None:
            return False, "coverage_missing"

        if row["invalid_reason"]:
            return False, row["invalid_reason"]

        first = parse_datetime(
            row["first_heartbeat_at"]
        )

        last = parse_datetime(
            row["last_heartbeat_at"]
        )

        if first is None or last is None:
            return False, "heartbeat_missing"

        start = date_start(day)
        end = date_end(day)

        tolerance = timedelta(
            seconds=MAX_HEARTBEAT_GAP
        )

        if first > start + tolerance:
            return False, "day_started_late"

        if last < end - tolerance:
            return False, "day_ended_early"

        return True, None

    # ======================================================
    # MEMBERSHIP HISTORY
    # ======================================================

    def save_member(
        self,
        member,
        event_type=None,
        commit=True
    ):

        timestamp = now_wib()
        stamp = to_iso(timestamp)

        guild_id = str(member.guild.id)
        user_id = str(member.id)

        joined = to_iso(member.joined_at)

        if joined is None:
            joined = stamp

        self.db.execute("""
            INSERT INTO members (
                guild_id,
                user_id,
                joined_at,
                left_at,
                first_seen_at,
                last_seen_at
            )
            VALUES (?, ?, ?, NULL, ?, ?)

            ON CONFLICT(guild_id, user_id)
            DO UPDATE SET
                joined_at = excluded.joined_at,
                left_at = NULL,
                last_seen_at = excluded.last_seen_at
        """, (
            guild_id,
            user_id,
            joined,
            stamp,
            stamp
        ))

        session = self.db.execute("""
            SELECT id, joined_at
            FROM membership_sessions
            WHERE guild_id = ?
              AND user_id = ?
              AND left_at IS NULL
            ORDER BY id DESC
            LIMIT 1
        """, (
            guild_id,
            user_id
        )).fetchone()

        if session is None:

            self.db.execute("""
                INSERT INTO membership_sessions (
                    guild_id,
                    user_id,
                    joined_at,
                    left_at
                )
                VALUES (?, ?, ?, NULL)
            """, (
                guild_id,
                user_id,
                joined
            ))

        else:

            old_join = parse_datetime(
                session["joined_at"]
            )

            new_join = parse_datetime(joined)

            if (
                old_join is not None
                and new_join is not None
                and abs(
                    (new_join - old_join).total_seconds()
                ) > 5
            ):

                self.db.execute("""
                    UPDATE membership_sessions
                    SET left_at = ?
                    WHERE id = ?
                """, (
                    joined,
                    session["id"]
                ))

                self.db.execute("""
                    INSERT INTO membership_sessions (
                        guild_id,
                        user_id,
                        joined_at,
                        left_at
                    )
                    VALUES (?, ?, ?, NULL)
                """, (
                    guild_id,
                    user_id,
                    joined
                ))

        if event_type:

            self.db.execute("""
                INSERT INTO membership_events (
                    guild_id,
                    user_id,
                    event_type,
                    event_at
                )
                VALUES (?, ?, ?, ?)
            """, (
                guild_id,
                user_id,
                event_type,
                stamp
            ))

        if commit:
            self.db.commit()

    async def sync_members(self, guild):

        async with self._membership_lock:

            guild_id = str(guild.id)

            current_ids = set()

            previous_sync = parse_datetime(
                self.get_meta(
                    "roster_sync:" + guild_id
                )
            )

            timestamp = now_wib()
            stamp = to_iso(timestamp)

            count = 0

            try:

                async for member in guild.fetch_members(limit=None):

                    if member.bot:
                        continue

                    if member.joined_at is None:

                        self.db.rollback()

                        self.invalidate_day(
                            guild_id,
                            timestamp.date().isoformat(),
                            "member_join_date_missing"
                        )

                        self.db.commit()

                        return None

                    self.save_member(
                        member,
                        commit=False
                    )

                    current_ids.add(str(member.id))
                    count += 1

                    if count % MEMBER_YIELD_INTERVAL == 0:

                        self.db.commit()

                        await asyncio.sleep(0)

                # Commit batch terakhir.
                self.db.commit()

                rows = self.db.execute("""
                    SELECT user_id
                    FROM members
                    WHERE guild_id = ?
                      AND left_at IS NULL
                """, (guild_id,)).fetchall()

                registered_ids = {
                    row["user_id"] for row in rows
                }

                missing_ids = (
                    registered_ids - current_ids
                )

                if missing_ids:

                    for user_id in missing_ids:

                        self.db.execute("""
                            UPDATE members
                            SET left_at = ?,
                                last_seen_at = ?
                            WHERE guild_id = ?
                              AND user_id = ?
                        """, (
                            stamp,
                            stamp,
                            guild_id,
                            user_id
                        ))

                        self.db.execute("""
                            UPDATE membership_sessions
                            SET left_at = ?
                            WHERE guild_id = ?
                              AND user_id = ?
                              AND left_at IS NULL
                        """, (
                            stamp,
                            guild_id,
                            user_id
                        ))

                    if previous_sync is not None:

                        self.invalidate_range(
                            guild_id,
                            previous_sync,
                            timestamp,
                            "membership_changed_during_gap"
                        )

                self.set_meta(
                    "roster_sync:" + guild_id,
                    stamp
                )

                self.db.commit()

                print(
                    "[ML Collector] Roster sinkron:",
                    guild.name,
                    "| Anggota:",
                    count,
                    "| Keluar saat rekonsiliasi:",
                    len(missing_ids)
                )

                return current_ids

            except BaseException:

                self.db.rollback()
                raise

    @commands.Cog.listener()
    async def on_member_join(self, member):

        if member.bot:
            return

        async with self._membership_lock:

            self.save_member(
                member,
                event_type="join"
            )

        print(
            "[ML Collector] Join tercatat:",
            member.id
        )

    @commands.Cog.listener()
    async def on_member_remove(self, member):

        if member.bot:
            return

        async with self._membership_lock:

            stamp = to_iso(now_wib())

            guild_id = str(member.guild.id)
            user_id = str(member.id)

            self.db.execute("""
                UPDATE members
                SET left_at = ?,
                    last_seen_at = ?
                WHERE guild_id = ?
                  AND user_id = ?
            """, (
                stamp,
                stamp,
                guild_id,
                user_id
            ))

            self.db.execute("""
                UPDATE membership_sessions
                SET left_at = ?
                WHERE guild_id = ?
                  AND user_id = ?
                  AND left_at IS NULL
            """, (
                stamp,
                guild_id,
                user_id
            ))

            self.db.execute("""
                INSERT INTO membership_events (
                    guild_id,
                    user_id,
                    event_type,
                    event_at
                )
                VALUES (?, ?, ?, ?)
            """, (
                guild_id,
                user_id,
                "leave",
                stamp
            ))

            self.db.commit()

        print(
            "[ML Collector] Leave tercatat:",
            member.id
        )

    # ======================================================
    # TOPSTATS HEALTH
    # ======================================================

    async def top_stats_is_healthy(self, guild):

        top_stats = self.bot.get_cog("TopStats")

        if top_stats is None:
            return False, "topstats_missing"

        sync_event = getattr(
            top_stats,
            "_sync_complete",
            None
        )

        if sync_event is None:
            return False, "topstats_sync_unavailable"

        if not sync_event.is_set():
            return False, "topstats_sync_pending"
        
        sync_success = getattr(
            top_stats,
            "_sync_success",
            False
        )

        if sync_success is not True:
            sync_error = getattr(
                top_stats,
                "_sync_error",
                None
            )

            return False, (
                "topstats_sync_failed:"
                + str(sync_error or "unknown")
            )

        checkpoint_loop = getattr(
            top_stats,
            "voice_checkpoint_loop",
            None
        )

        save_loop = getattr(
            top_stats,
            "save_loop",
            None
        )

        if (
            checkpoint_loop is None
            or not checkpoint_loop.is_running()
        ):
            return False, "voice_checkpoint_not_running"

        if (
            save_loop is None
            or not save_loop.is_running()
        ):
            return False, "topstats_save_loop_not_running"

        try:

            await top_stats.checkpoint_all_voice()

        except Exception as exc:

            return False, (
                "topstats_save_error:"
                + type(exc).__name__
            )

        if top_stats.dirty:
            return False, "topstats_still_dirty"

        active = {
            (
                str(key[0]),
                str(key[1])
            )
            for key in top_stats._active_voice.keys()
        }

        expected = set()

        bot_id = (
            self.bot.user.id
            if self.bot.user is not None
            else None
        )

        for user_id, state in guild.voice_states.items():

            if state.channel is None:
                continue

            # Abaikan bot milik aplikasi ini.
            if bot_id is not None and user_id == bot_id:
                continue

            member = guild.get_member(user_id)

            if member is not None and member.bot:
                continue

            expected.add((
                str(guild.id),
                str(user_id)
            ))

        missing = expected - active

        if missing:
            return False, (
                "voice_session_reconciliation_incomplete"
            )

        return True, None

    # ======================================================
    # HEARTBEAT
    # ======================================================

    async def heartbeat_all(self):

        for guild in self.bot.guilds:

            healthy, reason = await self.top_stats_is_healthy(
                guild
            )

            guild_id = str(guild.id)
            day = now_wib().date().isoformat()

            if not healthy:

                self.invalidate_day(
                    guild_id,
                    day,
                    reason or "topstats_unhealthy"
                )

                self.db.commit()

                print(
                    "[ML Collector] Coverage tidak valid:",
                    guild.name,
                    reason
                )

                continue

            self.record_heartbeat(
                guild_id,
                now_wib()
            )

    # ======================================================
    # DAILY SNAPSHOT
    # ======================================================

    async def create_daily_snapshot(
        self,
        guild,
        activity_date
    ):

        async with self._lock:

            guild_id = str(guild.id)

            if self.snapshot_exists(
                guild_id,
                activity_date
            ):
                return True

            first_full_day = self.get_meta(
                "first_full_day"
            )

            if (
                first_full_day is None
                or activity_date < first_full_day
            ):
                return False

            healthy, reason = await self.top_stats_is_healthy(
                guild
            )

            if not healthy:

                print(
                    "[ML Collector] Snapshot ditunda:",
                    activity_date,
                    "| TopStats:",
                    reason
                )

                return False

            valid, reason = self.coverage_is_complete(
                guild_id,
                activity_date
            )

            if not valid:

                print(
                    "[ML Collector] Snapshot ditolak:",
                    activity_date,
                    "| Alasan:",
                    reason
                )

                return False

            try:

                current_ids = await self.sync_members(guild)

            except Exception as exc:

                print(
                    "[ML Collector] Gagal sinkron roster:",
                    repr(exc)
                )

                return False

            if current_ids is None:
                return False

            # Periksa kembali coverage setelah roster sync.
            valid, reason = self.coverage_is_complete(
                guild_id,
                activity_date
            )

            if not valid:

                print(
                    "[ML Collector] Snapshot dibatalkan:",
                    activity_date,
                    "| Coverage:",
                    reason
                )

                return False

            top_stats = self.bot.get_cog("TopStats")

            if top_stats is None:
                return False

            guild_data = top_stats.data.get(
                "guilds", {}
            ).get(guild_id, {})

            days = guild_data.get("days", {})

            day_data = days.get(activity_date, {})

            if not isinstance(day_data, dict):
                return False

            chat_data = day_data.get("chat", {})
            voice_data = day_data.get("voice_seconds", {})

            if (
                not isinstance(chat_data, dict)
                or not isinstance(voice_data, dict)
            ):
                return False

            start = date_start(activity_date)
            end = date_end(activity_date)

            sessions = self.db.execute("""
                SELECT user_id, joined_at, left_at
                FROM membership_sessions
                WHERE guild_id = ?
            """, (guild_id,)).fetchall()

            active_ids = set()

            for session in sessions:

                joined = parse_datetime(
                    session["joined_at"]
                )

                left = parse_datetime(
                    session["left_at"]
                )

                if joined is None:
                    return False

                if joined >= end:
                    continue

                if left is not None and left <= start:
                    continue

                active_ids.add(
                    session["user_id"]
                )

            captured_at = to_iso(now_wib())

            records = []

            for user_id in active_ids:

                try:

                    chat_count = int(
                        chat_data.get(user_id, 0)
                    )

                    voice_seconds = int(
                        voice_data.get(user_id, 0)
                    )

                except (TypeError, ValueError):

                    print(
                        "[ML Collector] Data aktivitas tidak valid:",
                        user_id,
                        activity_date
                    )

                    return False

                if chat_count < 0 or voice_seconds < 0:
                    return False

                records.append((
                    guild_id,
                    user_id,
                    activity_date,
                    chat_count,
                    voice_seconds,
                    1,
                    captured_at
                ))

            try:

                with self.db:

                    self.db.executemany("""
                        INSERT INTO daily_activity (
                            guild_id,
                            user_id,
                            activity_date,
                            chat_count,
                            voice_seconds,
                            voice_available,
                            captured_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?)

                        ON CONFLICT(
                            guild_id,
                            user_id,
                            activity_date
                        )
                        DO NOTHING
                    """, records)

                    self.db.execute("""
                        INSERT INTO daily_snapshots (
                            guild_id,
                            activity_date,
                            snapshot_at,
                            member_count,
                            roster_verified
                        )
                        VALUES (?, ?, ?, ?, 1)

                        ON CONFLICT(guild_id, activity_date)
                        DO NOTHING
                    """, (
                        guild_id,
                        activity_date,
                        captured_at,
                        len(records)
                    ))

                print(
                    "[ML Collector] Snapshot berhasil:",
                    activity_date,
                    "| Anggota:",
                    len(records)
                )

                return True

            except sqlite3.Error as exc:

                print(
                    "[ML Collector] Database error:",
                    repr(exc)
                )

                return False

    # ======================================================
    # BACKGROUND WORKER
    # ======================================================

    async def worker(self):

        await self.bot.wait_until_ready()

        print(
            "[ML Collector] Worker aktif."
        )

        # Tunggu TopStats tersedia dan sinkronisasi awal selesai.
        while not self.bot.is_closed():

            top_stats = self.bot.get_cog("TopStats")

            sync_event = (
                getattr(top_stats, "_sync_complete", None)
                if top_stats is not None
                else None
            )
            
            sync_success = (
                getattr(top_stats, "_sync_success", False)
                if top_stats is not None
                else False
            )

            if (
                sync_event is not None
                and sync_event.is_set()
                and sync_success is True
            ):
                break

            await asyncio.sleep(5)

        if self.bot.is_closed():
            return

        # Sinkronisasi roster awal.
        for guild in self.bot.guilds:

            try:

                result = await self.sync_members(guild)

                if result is None:

                    print(
                        "[ML Collector] Roster awal belum valid:",
                        guild.name
                    )

            except asyncio.CancelledError:
                raise

            except Exception as exc:

                print(
                    "[ML Collector] Sinkronisasi awal gagal:",
                    guild.name,
                    repr(exc)
                )

        while not self.bot.is_closed():

            try:

                await self.heartbeat_all()

                current = now_wib()

                snapshot_due = (
                    current.hour > SNAPSHOT_HOUR
                    or (
                        current.hour == SNAPSHOT_HOUR
                        and current.minute >= SNAPSHOT_MINUTE
                    )
                )

                if snapshot_due:

                    activity_date = (
                        current.date() - timedelta(days=1)
                    ).isoformat()

                    for guild in self.bot.guilds:

                        await self.create_daily_snapshot(
                            guild,
                            activity_date
                        )

            except asyncio.CancelledError:
                raise

            except Exception as exc:

                print(
                    "[ML Collector] Worker error:",
                    repr(exc)
                )

            await asyncio.sleep(
                HEARTBEAT_INTERVAL
            )

    # ======================================================
    # LIFECYCLE
    # ======================================================

    async def cog_load(self):

        self.worker_task = asyncio.create_task(
            self.worker()
        )

        print(
            "[ML Collector] Cog berhasil dimuat."
        )

    async def cog_unload(self):

        self._closed = True

        if (
            self.worker_task is not None
            and not self.worker_task.done()
        ):

            self.worker_task.cancel()

            try:

                await self.worker_task

            except asyncio.CancelledError:
                pass

        try:

            self.db.commit()
            self.db.close()

        except sqlite3.Error:
            pass

        print(
            "[ML Collector] Database ditutup."
        )


# ==========================================================
# SETUP
# ==========================================================

async def setup(bot):

    if bot.get_cog("TopStats") is None:

        raise RuntimeError(
            "ML Collector harus dimuat setelah TopStats."
        )

    cog = MLActivityCollector(bot)

    await bot.add_cog(cog)

    print(
        "[ML Collector] Extension berhasil didaftarkan."
    )
