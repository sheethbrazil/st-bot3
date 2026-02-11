import os
import re
import json
import time
import random
import asyncio
from dataclasses import dataclass
from collections import defaultdict, deque

import discord
from discord import app_commands
from discord.ext import commands


# =========================
# Load config
# =========================
with open("config.json", "r", encoding="utf-8") as f:
    CFG = json.load(f)

TOKEN = os.getenv("DISCORD_TOKEN", "").strip()  # <-- Railway ENV
if not TOKEN:
    raise RuntimeError("DISCORD_TOKEN environment variable is missing.")

GUILD_ID = int(CFG["GUILD_ID"])

WELCOME_CHANNEL_ID = int(CFG["WELCOME_CHANNEL_ID"])
SUGGESTIONS_CHANNEL_ID = int(CFG["SUGGESTIONS_CHANNEL_ID"])
VIOLATIONS_CHANNEL_ID = int(CFG["VIOLATIONS_CHANNEL_ID"])

WELCOME_CHAT_CHANNEL_ID = int(CFG.get("WELCOME_CHAT_CHANNEL_ID", 0))
WELCOME_RULES_CHANNEL_ID = int(CFG.get("WELCOME_RULES_CHANNEL_ID", 0))
WELCOME_SUPPORT_CHANNEL_ID = int(CFG.get("WELCOME_SUPPORT_CHANNEL_ID", 0))

AUTO_ROLES = [int(x) for x in CFG["AUTO_ROLES"]]
ADMIN_ROLE_ID = int(CFG["ADMIN_ROLE_ID"])

ANTISPAM_MAX = int(CFG["ANTISPAM"]["MAX_MESSAGES"])
ANTISPAM_WINDOW = int(CFG["ANTISPAM"]["WINDOW_SECONDS"])
ANTISPAM_TIMEOUT = int(CFG["ANTISPAM"]["TIMEOUT_SECONDS"])

BAD_WORDS = [w.strip().lower() for w in CFG.get("BAD_WORDS", []) if w.strip()]

TEMPVOICE_CREATE_CHANNEL_ID = int(CFG["TEMPVOICE_CREATE_CHANNEL_ID"])
PANEL_IMAGE_URL = str(CFG.get("PANEL_IMAGE_URL", "")).strip()

MENTION_TEXTS = [
    "حد ناداني 🤔",
    "هاا؟ مين يناديني 😅",
    "أنا هنا! وش تبي؟ 👀",
    "سمعت منشن… خير؟ 😎"
]


# =========================
# Bot setup
# =========================
intents = discord.Intents.default()
intents.members = True
intents.message_content = True
intents.voice_states = True

bot = commands.Bot(command_prefix="!", intents=intents)


# =========================
# Helpers
# =========================
def is_admin_member(member: discord.Member) -> bool:
    return any(r.id == ADMIN_ROLE_ID for r in member.roles)

def contains_bad_word(text: str) -> bool:
    t = text.lower()
    return any(w in t for w in BAD_WORDS)

async def safe_delete(msg: discord.Message):
    try:
        await msg.delete()
    except Exception:
        pass

async def safe_dm(user: discord.abc.User, content: str):
    try:
        await user.send(content)
    except Exception:
        pass

async def safe_send(channel: discord.abc.Messageable, content: str = None, embed: discord.Embed = None, view: discord.ui.View = None):
    try:
        return await channel.send(content=content, embed=embed, view=view)
    except Exception:
        return None

async def apply_timeout(member: discord.Member, seconds: int, reason: str):
    try:
        until = discord.utils.utcnow() + discord.timedelta(seconds=seconds)
        await member.timeout(until, reason=reason)
    except Exception:
        pass

def mention_to_id(text: str) -> int | None:
    ids = re.findall(r"\d{15,25}", str(text))
    return int(ids[0]) if ids else None


# =========================
# Anti-spam
# =========================
user_msgs = defaultdict(lambda: deque())  # key = (guild_id, user_id)


# =========================
# Suggestions System
# =========================
class SuggestionView(discord.ui.View):
    def __init__(self, author_id: int):
        super().__init__(timeout=None)
        self.author_id = author_id
        self.up = 0
        self.down = 0
        self.voted = set()

    def _update_embed(self, embed: discord.Embed) -> discord.Embed:
        embed.clear_fields()
        embed.add_field(name="✅ موافق", value=str(self.up), inline=True)
        embed.add_field(name="❌ غير موافق", value=str(self.down), inline=True)
        embed.add_field(name="🧾 صاحب الاقتراح", value=f"<@{self.author_id}>", inline=False)
        return embed

    async def _edit(self, interaction: discord.Interaction):
        msg = interaction.message
        if not msg or not msg.embeds:
            return
        embed = msg.embeds[0]
        self._update_embed(embed)
        await msg.edit(embed=embed, view=self)

    @discord.ui.button(label="✅ موافق", style=discord.ButtonStyle.success)
    async def agree(self, interaction: discord.Interaction, button: discord.ui.Button):
        uid = interaction.user.id
        if uid in self.voted:
            return await interaction.response.send_message("سبق وصوّتت.", ephemeral=True)
        self.voted.add(uid)
        self.up += 1
        await interaction.response.defer()
        await self._edit(interaction)

    @discord.ui.button(label="❌ غير موافق", style=discord.ButtonStyle.danger)
    async def disagree(self, interaction: discord.Interaction, button: discord.ui.Button):
        uid = interaction.user.id
        if uid in self.voted:
            return await interaction.response.send_message("سبق وصوّتت.", ephemeral=True)
        self.voted.add(uid)
        self.down += 1
        await interaction.response.defer()
        await self._edit(interaction)

    @discord.ui.button(label="👑 قبول", style=discord.ButtonStyle.primary)
    async def accept(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not isinstance(interaction.user, discord.Member) or not is_admin_member(interaction.user):
            return await interaction.response.send_message("هذا الزر للإدارة فقط.", ephemeral=True)

        guild = interaction.guild
        if guild:
            author = guild.get_member(self.author_id)
            if author:
                await safe_dm(author, "✅ تم **قبول** اقتراحك من الإدارة. شكراً لك!")

        msg = interaction.message
        if msg and msg.embeds:
            embed = msg.embeds[0]
            embed.title = "💡 اقتراح ✅ (مقبول)"
            await msg.edit(embed=embed, view=self)

        await interaction.response.send_message("تم القبول ✅", ephemeral=True)

    @discord.ui.button(label="🚫 رفض", style=discord.ButtonStyle.secondary)
    async def reject(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not isinstance(interaction.user, discord.Member) or not is_admin_member(interaction.user):
            return await interaction.response.send_message("هذا الزر للإدارة فقط.", ephemeral=True)

        guild = interaction.guild
        if guild:
            author = guild.get_member(self.author_id)
            if author:
                await safe_dm(author, "🚫 تم **رفض** اقتراحك من الإدارة. شكراً لمشاركتك!")

        msg = interaction.message
        if msg and msg.embeds:
            embed = msg.embeds[0]
            embed.title = "💡 اقتراح 🚫 (مرفوض)"
            await msg.edit(embed=embed, view=self)

        await interaction.response.send_message("تم الرفض 🚫", ephemeral=True)


# =========================
# Temp Voice System
# =========================
@dataclass
class TempVoiceInfo:
    owner_id: int
    voice_channel_id: int
    control_channel_id: int

tempvoices: dict[int, TempVoiceInfo] = {}  # key = voice_channel_id


class TargetMemberModal(discord.ui.Modal):
    def __init__(self, title: str, voice_id: int, action: str):
        super().__init__(title=title)
        self.voice_id = voice_id
        self.action = action
        self.target = discord.ui.TextInput(label="اكتب ID العضو أو منشن", placeholder="مثال: 123... أو @user", required=True)
        self.add_item(self.target)

    async def on_submit(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild:
            return await interaction.response.send_message("خطأ.", ephemeral=True)

        voice = guild.get_channel(self.voice_id)
        if not isinstance(voice, discord.VoiceChannel):
            return await interaction.response.send_message("الروم الصوتي غير موجود.", ephemeral=True)

        tid = mention_to_id(self.target.value)
        if not tid:
            return await interaction.response.send_message("ID/منشن غير صحيح.", ephemeral=True)

        member = guild.get_member(tid)
        if not member:
            return await interaction.response.send_message("ما لقيت العضو.", ephemeral=True)

        if self.action == "add":
            try:
                ow = voice.overwrites_for(member)
                ow.view_channel = True
                ow.connect = True
                await voice.set_permissions(member, overwrite=ow)
                return await interaction.response.send_message(f"✅ تم إضافة {member.mention}.", ephemeral=True)
            except Exception:
                return await interaction.response.send_message("ما قدرت أضيفه (صلاحيات).", ephemeral=True)

        if self.action == "ban":
            try:
                ow = voice.overwrites_for(member)
                ow.view_channel = False
                ow.connect = False
                await voice.set_permissions(member, overwrite=ow)
                if member.voice and member.voice.channel and member.voice.channel.id == voice.id:
                    await member.move_to(None)
                return await interaction.response.send_message(f"✅ تم حظر {member.mention}.", ephemeral=True)
            except Exception:
                return await interaction.response.send_message("ما قدرت أحظره (صلاحيات).", ephemeral=True)

        if self.action == "kick":
            try:
                if member.voice and member.voice.channel and member.voice.channel.id == voice.id:
                    await member.move_to(None)
                    return await interaction.response.send_message(f"✅ تم طرد {member.mention}.", ephemeral=True)
                return await interaction.response.send_message("العضو مو داخل الروم.", ephemeral=True)
            except Exception:
                return await interaction.response.send_message("ما قدرت أطرده (صلاحيات).", ephemeral=True)


class RenameModal(discord.ui.Modal, title="تغيير اسم الروم"):
    name_input = discord.ui.TextInput(label="الاسم الجديد", placeholder="اكتب اسم", required=True, max_length=60)

    def __init__(self, voice_id: int):
        super().__init__()
        self.voice_id = voice_id

    async def on_submit(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild:
            return await interaction.response.send_message("خطأ.", ephemeral=True)

        voice = guild.get_channel(self.voice_id)
        if not isinstance(voice, discord.VoiceChannel):
            return await interaction.response.send_message("الروم الصوتي غير موجود.", ephemeral=True)

        try:
            await voice.edit(name=str(self.name_input.value).strip())
            await interaction.response.send_message("✅ تم تغيير الاسم.", ephemeral=True)
        except Exception:
            await interaction.response.send_message("ما قدرت أغير الاسم (صلاحيات).", ephemeral=True)


class TempVoicePanel(discord.ui.View):
    def __init__(self, voice_id: int, owner_id: int):
        super().__init__(timeout=None)
        self.voice_id = voice_id
        self.owner_id = owner_id

    def _allowed(self, member: discord.Member) -> bool:
        return member.id == self.owner_id or is_admin_member(member)

    async def _get_voice(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild:
            return None
        ch = guild.get_channel(self.voice_id)
        if not isinstance(ch, discord.VoiceChannel):
            await interaction.response.send_message("الروم الصوتي غير موجود.", ephemeral=True)
            return None
        return ch

    @discord.ui.button(label="🔓 فتح الروم", style=discord.ButtonStyle.success)
    async def unlock(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not isinstance(interaction.user, discord.Member) or not self._allowed(interaction.user):
            return await interaction.response.send_message("فقط صاحب الروم أو الإدارة.", ephemeral=True)

        voice = await self._get_voice(interaction)
        if not voice:
            return
        try:
            ow = voice.overwrites_for(interaction.guild.default_role)
            ow.view_channel = True
            ow.connect = True
            await voice.set_permissions(interaction.guild.default_role, overwrite=ow)
            await interaction.response.send_message("✅ تم فتح الروم.", ephemeral=True)
        except Exception:
            await interaction.response.send_message("ما قدرت أفتح الروم (صلاحيات).", ephemeral=True)

    @discord.ui.button(label="🔒 قفل الروم", style=discord.ButtonStyle.danger)
    async def lock(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not isinstance(interaction.user, discord.Member) or not self._allowed(interaction.user):
            return await interaction.response.send_message("فقط صاحب الروم أو الإدارة.", ephemeral=True)

        voice = await self._get_voice(interaction)
        if not voice:
            return
        try:
            ow = voice.overwrites_for(interaction.guild.default_role)
            ow.view_channel = True
            ow.connect = False
            await voice.set_permissions(interaction.guild.default_role, overwrite=ow)
            await interaction.response.send_message("✅ تم قفل الروم.", ephemeral=True)
        except Exception:
            await interaction.response.send_message("ما قدرت أقفل الروم (صلاحيات).", ephemeral=True)

    @discord.ui.button(label="➕ إضافة عضو", style=discord.ButtonStyle.primary)
    async def add_member(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not isinstance(interaction.user, discord.Member) or not self._allowed(interaction.user):
            return await interaction.response.send_message("فقط صاحب الروم أو الإدارة.", ephemeral=True)
        await interaction.response.send_modal(TargetMemberModal("إضافة عضو", self.voice_id, "add"))

    @discord.ui.button(label="🚫 حظر عضو", style=discord.ButtonStyle.secondary)
    async def ban_member(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not isinstance(interaction.user, discord.Member) or not self._allowed(interaction.user):
            return await interaction.response.send_message("فقط صاحب الروم أو الإدارة.", ephemeral=True)
        await interaction.response.send_modal(TargetMemberModal("حظر عضو", self.voice_id, "ban"))

    @discord.ui.button(label="👢 طرد عضو", style=discord.ButtonStyle.secondary)
    async def kick_member(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not isinstance(interaction.user, discord.Member) or not self._allowed(interaction.user):
            return await interaction.response.send_message("فقط صاحب الروم أو الإدارة.", ephemeral=True)
        await interaction.response.send_modal(TargetMemberModal("طرد عضو", self.voice_id, "kick"))

    @discord.ui.button(label="✏️ تغيير الاسم", style=discord.ButtonStyle.primary)
    async def rename(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not isinstance(interaction.user, discord.Member) or not self._allowed(interaction.user):
            return await interaction.response.send_message("فقط صاحب الروم أو الإدارة.", ephemeral=True)
        await interaction.response.send_modal(RenameModal(self.voice_id))


async def create_temp_voice(member: discord.Member, category: discord.CategoryChannel | None):
    guild = member.guild
    admin_role = guild.get_role(ADMIN_ROLE_ID)

    # Voice perms: default closed
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=True, connect=False),
        member: discord.PermissionOverwrite(view_channel=True, connect=True, manage_channels=True, move_members=True)
    }
    if admin_role:
        overwrites[admin_role] = discord.PermissionOverwrite(view_channel=True, connect=True, manage_channels=True, move_members=True)

    voice = await guild.create_voice_channel(
        name=f"🔊・{member.display_name}",
        category=category,
        overwrites=overwrites,
        reason="Temp voice created"
    )

    # Control text channel (options room)
    ctrl_overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        member: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
    }
    if admin_role:
        ctrl_overwrites[admin_role] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)

    control = await guild.create_text_channel(
        name=f"🔧・خيارات-{member.display_name}",
        category=category,
        overwrites=ctrl_overwrites,
        reason="Temp voice options"
    )

    # ✅ أهم شيء: الصورة تكون فوق الإمبد
    # نرسل رسالة صورة (embed صورة فقط) ثم الإمبد اللي فيه الأزرار
    if PANEL_IMAGE_URL:
        img_embed = discord.Embed(color=0x2B2D31)
        img_embed.set_image(url=PANEL_IMAGE_URL)
        await safe_send(control, embed=img_embed)

    panel_embed = discord.Embed(
        title="لوحة تحكم الروم الصوتي",
        description="اختر من الأزرار:",
        color=0x2B2D31
    )
    panel_embed.add_field(name="", value="🔓 فتح الروم / 🔒 قفل الروم", inline=False)
    panel_embed.add_field(name="", value="➕ إضافة عضو / 🚫 حظر عضو / 👢 طرد عضو", inline=False)
    panel_embed.add_field(name="", value="✏️ تغيير الاسم", inline=False)

    view = TempVoicePanel(voice.id, member.id)
    await safe_send(control, embed=panel_embed, view=view)

    tempvoices[voice.id] = TempVoiceInfo(owner_id=member.id, voice_channel_id=voice.id, control_channel_id=control.id)

    # Move member in
    try:
        await member.move_to(voice, reason="Move to temp voice")
    except Exception:
        pass


async def cleanup_temp_voice(guild: discord.Guild, voice_id: int):
    info = tempvoices.get(voice_id)
    if not info:
        return

    voice = guild.get_channel(info.voice_channel_id)
    control = guild.get_channel(info.control_channel_id)

    # Delete voice if empty
    if isinstance(voice, discord.VoiceChannel):
        if len(voice.members) > 0:
            return

    try:
        if isinstance(control, discord.TextChannel):
            await control.delete(reason="Temp voice cleanup")
    except Exception:
        pass

    try:
        if isinstance(voice, discord.VoiceChannel):
            await voice.delete(reason="Temp voice cleanup")
    except Exception:
        pass

    tempvoices.pop(voice_id, None)


# =========================
# Slash Commands: /embed /suggest /role
# =========================
@bot.tree.command(name="embed", description="اكتب إمبد وأرسله لروم تختاره")
@app_commands.describe(
    title="عنوان الإمبد",
    description="وصف الإمبد",
    channel="اختر الروم اللي ينرسل فيه (اختياري)",
    color_hex="لون الإمبد (اختياري) مثال: #ffc513"
)
async def embed_cmd(interaction: discord.Interaction, title: str, description: str,
                    channel: discord.TextChannel | None = None, color_hex: str | None = None):

    target = channel or interaction.channel
    if not isinstance(target, discord.TextChannel):
        return await interaction.response.send_message("هذا الأمر يشتغل في روم كتابي.", ephemeral=True)

    col = 0x2B2D31
    if color_hex:
        ch = color_hex.strip().replace("#", "")
        if re.fullmatch(r"[0-9a-fA-F]{6}", ch):
            col = int(ch, 16)

    embed = discord.Embed(title=title, description=description, color=col)
    embed.set_footer(text=f"By {interaction.user}", icon_url=getattr(interaction.user.display_avatar, "url", None))

    await safe_send(target, embed=embed)
    await interaction.response.send_message(f"✅ تم إرسال الإمبد في {target.mention}", ephemeral=True)


@bot.tree.command(name="suggest", description="أرسل اقتراح في روم الاقتراحات")
@app_commands.describe(text="نص الاقتراح")
async def suggest_cmd(interaction: discord.Interaction, text: str):
    if not interaction.guild:
        return await interaction.response.send_message("هذا الأمر داخل سيرفر فقط.", ephemeral=True)
    if interaction.channel_id != SUGGESTIONS_CHANNEL_ID:
        return await interaction.response.send_message("روح روم الاقتراحات واكتب الأمر هناك.", ephemeral=True)

    embed = discord.Embed(title="💡 اقتراح", description=text, color=0x2B2D31)
    view = SuggestionView(author_id=interaction.user.id)
    view._update_embed(embed)

    await interaction.response.send_message("✅ تم إرسال الاقتراح!", ephemeral=True)
    await safe_send(interaction.channel, embed=embed, view=view)


@bot.tree.command(name="role_add", description="إعطاء رتبة لعضو (للإدارة فقط)")
@app_commands.describe(member="العضو", role="الرتبة")
async def role_add_cmd(interaction: discord.Interaction, member: discord.Member, role: discord.Role):
    if not isinstance(interaction.user, discord.Member) or not is_admin_member(interaction.user):
        return await interaction.response.send_message("هذا الأمر للإدارة فقط.", ephemeral=True)
    try:
        await member.add_roles(role, reason=f"Role add by {interaction.user}")
        await interaction.response.send_message(f"✅ تم إعطاء {role.mention} لـ {member.mention}", ephemeral=True)
    except Exception:
        await interaction.response.send_message("ما قدرت أعطي الرتبة (صلاحيات).", ephemeral=True)


@bot.tree.command(name="role_remove", description="إزالة رتبة من عضو (للإدارة فقط)")
@app_commands.describe(member="العضو", role="الرتبة")
async def role_remove_cmd(interaction: discord.Interaction, member: discord.Member, role: discord.Role):
    if not isinstance(interaction.user, discord.Member) or not is_admin_member(interaction.user):
        return await interaction.response.send_message("هذا الأمر للإدارة فقط.", ephemeral=True)
    try:
        await member.remove_roles(role, reason=f"Role remove by {interaction.user}")
        await interaction.response.send_message(f"✅ تم إزالة {role.mention} من {member.mention}", ephemeral=True)
    except Exception:
        await interaction.response.send_message("ما قدرت أشيل الرتبة (صلاحيات).", ephemeral=True)


# =========================
# Events
# =========================
@bot.event
async def on_ready():
    # Sync slash commands to your server only (fast)
    try:
        guild_obj = discord.Object(id=GUILD_ID)
        await bot.tree.sync(guild=guild_obj)
    except Exception:
        pass
    print(f"✅ Logged in as {bot.user} ({bot.user.id})")


@bot.event
async def on_member_join(member: discord.Member):
    # Auto roles
    for rid in AUTO_ROLES:
        role = member.guild.get_role(rid)
        if role:
            try:
                await member.add_roles(role, reason="Auto roles")
            except Exception:
                pass

    # Welcome embed (مثل الصورة + صورة العضو)
    ch = member.guild.get_channel(WELCOME_CHANNEL_ID)
    if not isinstance(ch, discord.TextChannel):
        return

    embed = discord.Embed(
        title="👋 Welcome!",
        description=f"Welcome {member.mention}!",
        color=0x2B2D31
    )

    if WELCOME_CHAT_CHANNEL_ID:
        embed.add_field(name="", value=f"💬 Say Hi in <#{WELCOME_CHAT_CHANNEL_ID}>", inline=False)
    if WELCOME_RULES_CHANNEL_ID:
        embed.add_field(name="", value=f"📜 Check Rules <#{WELCOME_RULES_CHANNEL_ID}>", inline=False)
    if WELCOME_SUPPORT_CHANNEL_ID:
        embed.add_field(name="", value=f"🛠 Support in <#{WELCOME_SUPPORT_CHANNEL_ID}>", inline=False)

    embed.add_field(name="", value="❤️ استمتع معنا", inline=False)
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.set_footer(text=f"Member #{member.guild.member_count}")

    await ch.send(embed=embed)


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return

    # Mention bot reply
    if bot.user and bot.user in message.mentions:
        await safe_send(message.channel, content=random.choice(MENTION_TEXTS))

    # Bad words filter: delete + DM + report channel
    if contains_bad_word(message.content):
        await safe_delete(message)

        await safe_dm(
            message.author,
            f"⚠️ تنبيه: تم حذف رسالتك لأنها تحتوي كلمات ممنوعة.\n"
            f"📍 السيرفر: **{message.guild.name if message.guild else 'Unknown'}**\n"
            f"📌 الروم: <#{message.channel.id}>"
        )

        if message.guild:
            vch = message.guild.get_channel(VIOLATIONS_CHANNEL_ID)
            if isinstance(vch, discord.TextChannel):
                embed = discord.Embed(
                    title="🚫 مخالفة كلمات ممنوعة",
                    description=f"العضو: {message.author.mention}\nالروم: <#{message.channel.id}>",
                    color=0xED4245
                )
                embed.add_field(name="📄 المحتوى (مختصر)", value=(message.content[:900] or "-"), inline=False)
                embed.set_footer(text=f"User ID: {message.author.id}")
                await safe_send(vch, embed=embed)

        return

    # Anti-spam: 10 messages in 10 seconds
    if message.guild and isinstance(message.author, discord.Member):
        now = time.time()
        dq = user_msgs[(message.guild.id, message.author.id)]
        dq.append(now)
        while dq and now - dq[0] > ANTISPAM_WINDOW:
            dq.popleft()

        if len(dq) >= ANTISPAM_MAX:
            dq.clear()
            await apply_timeout(message.author, ANTISPAM_TIMEOUT, "Anti-spam")
            await safe_send(message.channel, content=f"⏳ {message.author.mention} تم إيقافه مؤقتًا بسبب السبام.")
            return

    await bot.process_commands(message)


@bot.event
async def on_voice_state_update(member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
    # If joined create-channel -> create temp voice
    if after.channel and after.channel.id == TEMPVOICE_CREATE_CHANNEL_ID:
        create_channel = after.channel
        category = create_channel.category if isinstance(create_channel, discord.VoiceChannel) else None
        await create_temp_voice(member, category)

    # Cleanup if someone left a temp voice
    # check both before and after to be safe
    if before.channel and isinstance(before.channel, discord.VoiceChannel):
        if before.channel.id in tempvoices:
            await cleanup_temp_voice(member.guild, before.channel.id)

    if after.channel and isinstance(after.channel, discord.VoiceChannel):
        if after.channel.id in tempvoices:
            await cleanup_temp_voice(member.guild, after.channel.id)


# =========================
# Run
# =========================
bot.run(TOKEN)
