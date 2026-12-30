import discord
from discord.ext import commands
from datetime import datetime
import traceback


MONITOR_CHANNEL_ID = 1555244706135285875


class SystemMonitor(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def log(
        self,
        title: str,
        description: str,
        level: str = "INFO",
        feature: str = "System"
    ):
        channel = self.bot.get_channel(MONITOR_CHANNEL_ID)

        if channel is None:
            try:
                channel = await self.bot.fetch_channel(MONITOR_CHANNEL_ID)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                return

        colors = {
            "INFO": discord.Color.blue(),
            "SUCCESS": discord.Color.green(),
            "WARNING": discord.Color.orange(),
            "ERROR": discord.Color.red()
        }

        embed = discord.Embed(
            title=title,
            description=description,
            color=colors.get(level, discord.Color.blurple()),
            timestamp=datetime.utcnow()
        )

        embed.add_field(name="Kategori", value=feature, inline=True)
        embed.add_field(name="Level", value=level, inline=True)
        embed.set_footer(text="NANZ System Monitor")

        try:
            await channel.send(embed=embed)
        except discord.HTTPException:
            pass

    @commands.Cog.listener()
    async def on_ready(self):
        await self.log(
            title="Bot Online",
            description=f"**{self.bot.user}** berhasil terhubung ke Discord.",
            level="SUCCESS",
            feature="Startup"
        )

    @commands.Cog.listener()
    async def on_command_completion(self, ctx):
        await self.log(
            title="Command Berhasil",
            description=(
                f"**Command:** `!{ctx.command.qualified_name}`\n"
                f"**Pengguna:** {ctx.author.mention}\n"
                f"**Server:** {ctx.guild.name if ctx.guild else 'DM'}\n"
                f"**Channel:** {ctx.channel.mention}"
            ),
            level="SUCCESS",
            feature="Command"
        )

    @commands.Cog.listener()
    async def on_command_error(self, ctx, error):
        # Abaikan command yang tidak ditemukan agar log tidak terlalu ramai.
        if isinstance(error, commands.CommandNotFound):
            return

        # Hindari mencatat ulang error yang sudah ditangani command atau cog.
        if ctx.command and (
            ctx.command.has_error_handler()
            or (ctx.cog and ctx.cog.has_error_handler())
        ):
            return

        original = getattr(error, "original", error)

        await self.log(
            title="Command Error",
            description=(
                f"**Command:** `!{ctx.command.qualified_name if ctx.command else 'Unknown'}`\n"
                f"**Pengguna:** {ctx.author.mention}\n"
                f"**Server:** {ctx.guild.name if ctx.guild else 'DM'}\n"
                f"**Channel:** {ctx.channel.mention}\n"
                f"**Error:**\n```py\n{str(original)[:1500]}\n```"
            ),
            level="ERROR",
            feature="Command"
        )

        if isinstance(original, commands.MissingPermissions):
            message = "Kamu tidak memiliki izin untuk menggunakan command ini."
        elif isinstance(original, commands.BotMissingPermissions):
            message = "Bot tidak memiliki izin yang diperlukan."
        elif isinstance(original, commands.MissingRequiredArgument):
            message = "Ada argumen command yang belum diisi."
        elif isinstance(original, commands.CommandOnCooldown):
            message = f"Command sedang cooldown. Coba lagi dalam {original.retry_after:.1f} detik."
        else:
            message = "Terjadi kesalahan saat menjalankan command."

        try:
            await ctx.send(message, delete_after=10)
        except discord.HTTPException:
            pass

    @commands.command(name="monitor_test")
    @commands.is_owner()
    async def monitor_test(self, ctx):
        await self.log(
            title="Monitor Test",
            description=f"Tes monitor berhasil dijalankan oleh {ctx.author.mention}.",
            level="SUCCESS",
            feature="Testing"
        )

        await ctx.reply("✅ System Monitor berhasil diuji.", mention_author=False)


async def setup(bot):
    await bot.add_cog(SystemMonitor(bot))