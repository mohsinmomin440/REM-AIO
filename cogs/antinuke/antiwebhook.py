from utils.database import connect
import discord
from discord.ext import commands
import asyncio
import datetime

from cogs.antinuke._helpers import AuditRateLimiter

audit_rate_limiter = AuditRateLimiter()

class AntiWebhookUpdate(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def fetch_audit_logs(self, guild, action, target_id):
        try:
            now = datetime.datetime.now(datetime.timezone.utc)
            logs = [entry async for entry in guild.audit_logs(action=action, limit=1)]
            for entry in logs:
                if entry.target.id == target_id:
                    difference = (now - entry.created_at).total_seconds() * 1000
                    if difference < 3600000:  # Only consider entries from the last hour
                        return entry
        except (discord.HTTPException, discord.Forbidden):
            return None
        return None

    async def can_fetch_audit(self, guild_id, event_name, max_requests=6, interval=10, cooldown_duration=300):
        # Use the shared AuditRateLimiter instead of per-cog limits
        return audit_rate_limiter.can_fetch(guild_id, event_name, max_requests, interval, cooldown_duration)

    async def is_blacklisted_guild(self, guild_id):
        async with connect('block.db') as block_db:
            cursor = await block_db.execute("SELECT 1 FROM guild_blacklist WHERE guild_id = ?", (str(guild_id),))
            return await cursor.fetchone() is not None

    @commands.Cog.listener()
    async def on_webhooks_update(self, channel):
        guild = channel.guild
        if await self.is_blacklisted_guild(guild.id):
            return

        async with connect('anti.db') as db:
            async with db.execute("SELECT status FROM antinuke WHERE guild_id = ?", (guild.id,)) as cursor:
                antinuke_status = await cursor.fetchone()

            if not antinuke_status or not antinuke_status[0]:
                return

        if not await self.can_fetch_audit(guild.id, 'webhook_update'):
            return

        entry = await self.fetch_audit_logs(guild, discord.AuditLogAction.webhook_update, channel.id)
        if entry is None:
            return

        executor = entry.user

        if executor.id in {guild.owner_id, self.bot.user.id}:
            return

        async with connect('anti.db') as db:
            async with db.execute("SELECT mngweb FROM whitelisted_users WHERE guild_id = ? AND user_id = ?", 
                                  (guild.id, executor.id)) as cursor:
                whitelist_status = await cursor.fetchone()

            if whitelist_status and whitelist_status[0]:
                return

            async with db.execute("SELECT owner_id FROM extraowners WHERE guild_id = ? AND owner_id = ?", 
                                  (guild.id, executor.id)) as cursor:
                extra_owner_status = await cursor.fetchone()

            if extra_owner_status and extra_owner_status[0]:
                return

            try:
                await self.ban_executor_and_delete_webhook(guild, executor, entry.target)
                await asyncio.sleep(3)
            except (discord.HTTPException, discord.Forbidden):
                return

    async def ban_executor_and_delete_webhook(self, guild, executor, webhook):
        retries = 3
        while retries > 0:
            try:
                await guild.ban(executor, reason="Webhook Update | Unwhitelisted User")
                if webhook:
                    await webhook.delete(reason="Webhook updated by unwhitelisted user")
                return
            except discord.Forbidden:
                return
            except discord.HTTPException as e:
                if e.status == 429:
                    retry_after = e.response.headers.get('Retry-After')
                    if retry_after:
                        await asyncio.sleep(float(retry_after))
                else:
                    return
            except discord.errors.RateLimited as e:
                await asyncio.sleep(e.retry_after)
                retries -= 1

            retries -= 1
