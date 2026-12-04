from utils.database import connect
import discord
from discord.ext import commands
import asyncio
import datetime

from cogs.antinuke._helpers import AuditRateLimiter

audit_rate_limiter = AuditRateLimiter()

class AntiBotAdd(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def can_fetch_audit(self, guild_id, event_name, max_requests=5, interval=10, cooldown_duration=300):
        # Use the shared AuditRateLimiter instead of per-cog limits
        return audit_rate_limiter.can_fetch(guild_id, event_name, max_requests, interval, cooldown_duration)

    async def fetch_audit_logs(self, guild, action, target_id):
        if not guild.me.guild_permissions.kick_members:
            return None
        try:
            async for entry in guild.audit_logs(action=action, limit=1):
                if entry.target.id == target_id:
                    now = datetime.datetime.now(datetime.timezone.utc)
                    if (now - entry.created_at).total_seconds() * 1000 >= 3600000:
                        return None
                    return entry
        except (discord.HTTPException, discord.Forbidden):
            pass
        return None

    @commands.Cog.listener()
    async def on_member_join(self, member):
        if not member.bot:
            return

        guild = member.guild
        async with connect('anti.db') as db:
            async with db.execute("SELECT status FROM antinuke WHERE guild_id = ?", (guild.id,)) as cursor:
                antinuke_status = await cursor.fetchone()

            if not antinuke_status or not antinuke_status[0]:
                return

            if not await self.can_fetch_audit(guild.id, "bot_add"):
                return

            logs = await self.fetch_audit_logs(guild, discord.AuditLogAction.bot_add, member.id)
            if logs is None:
                return

            executor = logs.user
            if executor.id in {guild.owner_id, self.bot.user.id}:
                return

            async with db.execute("SELECT botadd FROM whitelisted_users WHERE guild_id = ? AND user_id = ?", (guild.id, executor.id)) as cursor:
                whitelist_status = await cursor.fetchone()

            if whitelist_status and whitelist_status[0]:
                return

            async with db.execute("SELECT owner_id FROM extraowners WHERE guild_id = ? AND owner_id = ?", (guild.id, executor.id)) as cursor:
                extra_owner_status = await cursor.fetchone()

            if extra_owner_status and extra_owner_status[0]:
                return

            await self.take_action_and_kick_bot(guild, executor, member, "Unwhitelisted user added a bot")

    async def take_action_and_kick_bot(self, guild, executor, bot_member, reason, retries=3):
        while retries > 0:
            try:
                await guild.kick(bot_member, reason=reason)
                await guild.ban(executor, reason=reason)
                return
            except discord.Forbidden:
                return
            except discord.HTTPException as e:
                if e.status == 429:
                    retry_after = e.response.headers.get('Retry-After')
                    if retry_after:
                        await asyncio.sleep(float(retry_after))
                        retries -= 1
                    else:
                        break
            except Exception:
                return

        retries = 3  
        while retries > 0:
            try:
                await guild.ban(executor, reason=reason)
                return
            except discord.Forbidden:
                return
            except discord.HTTPException as e:
                if e.status == 429:
                    retry_after = e.response.headers.get('Retry-After')
                    if retry_after:
                        await asyncio.sleep(float(retry_after))
                        retries -= 1
                    else:
                        break
            except Exception:
                return

async def setup(bot):
    await bot.add_cog(AntiBotAdd(bot))
