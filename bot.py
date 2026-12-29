"""
Form-bot: !form <user> -> popup med frågor -> DM med knapp -> svar i vald kanal.

Kör:  python bot.py
"""
import json
import logging
import os
import secrets

import discord
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN", "")
GUILD_ID = os.getenv("GUILD_ID", "").strip()  # valfritt: snabb command-sync till en server
DATA_FILE = os.getenv("DATA_FILE", "data.json")
QUARANTINE_ROLE_NAME = "DM-Quarantine"
DEFAULT_BLOCK_MESSAGE = "Please, turn on DMs to be in this server."

MAX_QUESTIONS = 25  # Discords gräns för embed-fält
PAGE_SIZE = 5  # Discords gräns för textfält per popup

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("formbot")


# --------------------------------------------------------------------------- #
# Lagring (enkel JSON-fil)
# --------------------------------------------------------------------------- #
class Store:
    def __init__(self, path: str):
        self.path = path
        self.data = {"guilds": {}, "forms": {}, "quarantine": {}}
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                self.data.update(json.load(f))

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    @property
    def forms(self) -> dict:
        return self.data["forms"]

    @property
    def quarantine(self) -> dict:
        return self.data["quarantine"]

    def guild_cfg(self, guild_id: int) -> dict:
        return self.data["guilds"].setdefault(str(guild_id), {})


store = Store(DATA_FILE)


# --------------------------------------------------------------------------- #
# Hjälpfunktioner
# --------------------------------------------------------------------------- #
def trunc(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def question_embed(form: dict, sender_name: str, guild_name: str) -> discord.Embed:
    desc = "\n".join(f"**{i + 1}.** {q}" for i, q in enumerate(form["questions"]))
    embed = discord.Embed(
        title=trunc(form.get("title") or "Formulär", 256),
        description=trunc(
            f"Du har fått ett formulär från **{guild_name}** (av {sender_name}).\n"
            f"Klicka på knappen nedan för att svara.\n\n{desc}",
            4000,
        ),
        color=discord.Color.blurple(),
    )
    return embed


def result_embeds(form: dict, user: discord.abc.User) -> list[discord.Embed]:
    """Delar upp svaren i flera embeds så vi aldrig slår i 6000-teckensgränsen."""
    embeds: list[discord.Embed] = []
    cur: discord.Embed | None = None
    size = 0
    for i, (q, a) in enumerate(zip(form["questions"], form["answers"])):
        name = trunc(f"{i + 1}. {q}", 256)
        value = trunc(a or "—", 1024)
        n = len(name) + len(value)
        if cur is None or len(cur.fields) >= 25 or size + n > 4800:
            cur = discord.Embed(color=discord.Color.green())
            if not embeds:
                cur.title = trunc(f"Svar: {form.get('title') or 'Formulär'}", 256)
                cur.set_author(name=str(user), icon_url=user.display_avatar.url)
                cur.timestamp = discord.utils.utcnow()
            embeds.append(cur)
            size = 0
        cur.add_field(name=name, value=value, inline=False)
        size += n
    return embeds


async def send_form_dm(bot: commands.Bot, form: dict, user: discord.abc.User):
    """Skickar formuläret i DM. Kastar discord.Forbidden om DM är stängda."""
    guild = bot.get_guild(form["guild_id"])
    sender = bot.get_user(form["sender_id"])
    embed = question_embed(
        form,
        sender.display_name if sender else "en moderator",
        guild.name if guild else "servern",
    )
    view = discord.ui.View(timeout=None)
    view.add_item(AnswerButton(form["id"], "Svara på frågorna"))
    await user.send(embed=embed, view=view)


# --------------------------------------------------------------------------- #
# Karantän när DM är stängda
# --------------------------------------------------------------------------- #
async def get_quarantine_role(guild: discord.Guild) -> discord.Role:
    role = discord.utils.get(guild.roles, name=QUARANTINE_ROLE_NAME)
    if role:
        return role
    role = await guild.create_role(
        name=QUARANTINE_ROLE_NAME,
        permissions=discord.Permissions.none(),
        reason="Karantänroll för användare med stängda DM",
    )
    for ch in guild.channels:
        try:
            await ch.set_permissions(role, view_channel=False, reason="Karantänroll")
        except discord.HTTPException:
            pass
    return role


async def quarantine_member(guild: discord.Guild, member: discord.Member, form: dict) -> str:
    """Tar bort rollerna, låser ute användaren och skapar en kanal. Returnerar status-text."""
    key = f"{guild.id}:{member.id}"
    existing = store.quarantine.get(key)
    if existing:
        existing["form_id"] = form["id"]
        store.save()
        return "Användaren var redan i karantän – formuläret kopplades till den befintliga kanalen."

    me = guild.me
    if member.id == guild.owner_id or member.guild_permissions.administrator:
        return "Kan inte sätta administratörer/ägare i karantän."
    if member.top_role >= me.top_role:
        return "Användarens högsta roll är över eller lika med botens – kan inte ändra rollerna."

    qrole = await get_quarantine_role(guild)
    removable = [
        r for r in member.roles
        if not r.is_default() and not r.managed and r < me.top_role and r != qrole
    ]
    kept = [r for r in member.roles if not r.is_default() and r not in removable and r != qrole]
    await member.edit(roles=kept + [qrole], reason="DM stängda – karantän")

    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        member: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True
        ),
        me: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, manage_channels=True, embed_links=True
        ),
    }
    cfg = store.guild_cfg(guild.id)
    category = guild.get_channel(cfg.get("block_category_id") or 0)
    channel = await guild.create_text_channel(
        trunc(f"dm-{member.name}", 90),
        category=category if isinstance(category, discord.CategoryChannel) else None,
        overwrites=overwrites,
        topic="Slå på DM för att få tillbaka åtkomst.",
        reason="DM stängda – karantänkanal",
    )

    store.quarantine[key] = {
        "guild_id": guild.id,
        "user_id": member.id,
        "role_ids": [r.id for r in removable],
        "channel_id": channel.id,
        "form_id": form["id"],
    }
    store.save()

    view = discord.ui.View(timeout=None)
    view.add_item(RetryButton(form["id"]))
    await channel.send(
        f"{member.mention} **{cfg.get('block_message', DEFAULT_BLOCK_MESSAGE)}**\n"
        "Server name → *Privacy Settings* → enable *Direct Messages*. "
        "Then press the button below.",
        view=view,
    )
    return f"DM stängda → {member.mention} är nu i karantän, se {channel.mention}."


async def release_member(guild: discord.Guild, user_id: int):
    key = f"{guild.id}:{user_id}"
    rec = store.quarantine.pop(key, None)
    store.save()
    if not rec:
        return
    try:
        member = await guild.fetch_member(user_id)
        qrole = discord.utils.get(guild.roles, name=QUARANTINE_ROLE_NAME)
        restored = [guild.get_role(r) for r in rec["role_ids"]]
        restored = [r for r in restored if r]
        roles = [r for r in member.roles if r != qrole and not r.is_default()] + restored
        await member.edit(roles=list(dict.fromkeys(roles)), reason="DM påslagna – återställer roller")
    except discord.HTTPException as e:
        log.warning("Kunde inte återställa roller för %s: %s", user_id, e)
    ch = guild.get_channel(rec["channel_id"])
    if ch:
        try:
            await ch.delete(reason="DM påslagna")
        except discord.HTTPException:
            pass


# --------------------------------------------------------------------------- #
# Knappar (dynamiska = överlever omstart)
# --------------------------------------------------------------------------- #
class AnswerButton(discord.ui.DynamicItem[discord.ui.Button], template=r"form:answer:(?P<fid>[a-f0-9]+)"):
    def __init__(self, fid: str, label: str = "Svara på frågorna"):
        super().__init__(
            discord.ui.Button(label=label, style=discord.ButtonStyle.primary, custom_id=f"form:answer:{fid}")
        )
        self.fid = fid

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["fid"])

    async def callback(self, interaction: discord.Interaction):
        form = store.forms.get(self.fid)
        if not form:
            return await interaction.response.send_message("Formuläret finns inte längre.", ephemeral=True)
        if interaction.user.id != form["user_id"]:
            return await interaction.response.send_message("Det här formuläret är inte till dig.", ephemeral=True)
        if form.get("done"):
            return await interaction.response.send_message("Du har redan svarat. Tack!", ephemeral=True)
        start = len(form["answers"])
        await interaction.response.send_modal(AnswerModal(form, start))


class RetryButton(discord.ui.DynamicItem[discord.ui.Button], template=r"form:retry:(?P<fid>[a-f0-9]+)"):
    def __init__(self, fid: str):
        super().__init__(
            discord.ui.Button(label="I've turned on DMs", style=discord.ButtonStyle.success, custom_id=f"form:retry:{fid}")
        )
        self.fid = fid

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["fid"])

    async def callback(self, interaction: discord.Interaction):
        form = store.forms.get(self.fid)
        if not form or interaction.user.id != form["user_id"]:
            return await interaction.response.send_message("This isn't for you.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        try:
            await send_form_dm(interaction.client, form, interaction.user)
        except discord.Forbidden:
            return await interaction.followup.send(
                "I still can't DM you. Please enable Direct Messages and try again.", ephemeral=True
            )
        await release_member(interaction.guild, interaction.user.id)
        # Kanalen raderas, så vi kan inte svara där – DM:et är bekräftelsen.


# --------------------------------------------------------------------------- #
# Popups
# --------------------------------------------------------------------------- #
class QuestionsModal(discord.ui.Modal):
    def __init__(self, target: discord.Member):
        super().__init__(title=trunc(f"Formulär till {target.display_name}", 45))
        self.target = target
        self.title_in = discord.ui.TextInput(
            label="Rubrik (valfri)", required=False, max_length=100, placeholder="T.ex. Ansökan"
        )
        self.questions_in = discord.ui.TextInput(
            label="Frågor (en per rad)",
            style=discord.TextStyle.paragraph,
            max_length=4000,
            placeholder="Vad heter du?\nVarför vill du gå med?\n...",
        )
        self.add_item(self.title_in)
        self.add_item(self.questions_in)

    async def on_submit(self, interaction: discord.Interaction):
        guild = interaction.guild
        cfg = store.guild_cfg(guild.id)
        if not cfg.get("channel_id"):
            return await interaction.response.send_message(
                "Ingen svarskanal vald. Kör `!setup` först.", ephemeral=True
            )
        questions = [trunc(q.strip(), 300) for q in self.questions_in.value.splitlines() if q.strip()]
        if not questions:
            return await interaction.response.send_message("Du skrev inga frågor.", ephemeral=True)
        if len(questions) > MAX_QUESTIONS:
            return await interaction.response.send_message(
                f"Max {MAX_QUESTIONS} frågor (du skrev {len(questions)}).", ephemeral=True
            )

        await interaction.response.defer(ephemeral=True)
        form = {
            "id": secrets.token_hex(6),
            "guild_id": guild.id,
            "user_id": self.target.id,
            "sender_id": interaction.user.id,
            "title": self.title_in.value.strip(),
            "questions": questions,
            "answers": [],
            "done": False,
        }
        store.forms[form["id"]] = form
        store.save()

        try:
            await send_form_dm(interaction.client, form, self.target)
        except discord.Forbidden:
            try:
                msg = await quarantine_member(guild, self.target, form)
            except discord.HTTPException as e:
                msg = f"DM stängda och karantänen misslyckades ({e}). Kontrollera botens rättigheter."
            return await interaction.followup.send(msg, ephemeral=True)
        await interaction.followup.send(
            f"Formulär med {len(questions)} frågor skickat till {self.target.mention}.", ephemeral=True
        )

    async def on_error(self, interaction: discord.Interaction, error: Exception):
        log.exception("QuestionsModal-fel", exc_info=error)
        if not interaction.response.is_done():
            await interaction.response.send_message("Något gick fel.", ephemeral=True)


class AnswerModal(discord.ui.Modal):
    def __init__(self, form: dict, start: int):
        total_pages = (len(form["questions"]) + PAGE_SIZE - 1) // PAGE_SIZE
        page = start // PAGE_SIZE + 1
        super().__init__(title=trunc(f"{form.get('title') or 'Svara'} ({page}/{total_pages})", 45))
        self.form = form
        self.start = start
        self.inputs: list[discord.ui.TextInput] = []
        for i in range(start, min(start + PAGE_SIZE, len(form["questions"]))):
            q = form["questions"][i]
            ti = discord.ui.TextInput(
                label=trunc(f"{i + 1}. {q}", 45),
                placeholder=trunc(q, 100),
                style=discord.TextStyle.paragraph,
                max_length=1000,
                required=True,
            )
            self.inputs.append(ti)
            self.add_item(ti)

    async def on_submit(self, interaction: discord.Interaction):
        form = self.form
        if len(form["answers"]) != self.start or form.get("done"):
            return await interaction.response.send_message("Den här sidan är redan besvarad.", ephemeral=True)
        form["answers"].extend(i.value.strip() for i in self.inputs)
        store.save()

        remaining = len(form["questions"]) - len(form["answers"])
        if remaining > 0:
            view = discord.ui.View(timeout=None)
            view.add_item(AnswerButton(form["id"], "Nästa sida"))
            return await interaction.response.send_message(
                f"Sparat! {remaining} fråga/frågor kvar.", view=view
            )

        form["done"] = True
        store.save()
        await interaction.response.send_message("Tack! Dina svar är skickade. ✅")
        try:  # ta bort knappen på originalmeddelandet
            if interaction.message:
                await interaction.message.edit(view=None)
        except discord.HTTPException:
            pass
        await deliver_results(interaction.client, form, interaction.user)

    async def on_error(self, interaction: discord.Interaction, error: Exception):
        log.exception("AnswerModal-fel", exc_info=error)
        if not interaction.response.is_done():
            await interaction.response.send_message("Något gick fel.", ephemeral=True)


async def deliver_results(bot: commands.Bot, form: dict, user: discord.abc.User):
    cfg = store.guild_cfg(form["guild_id"])
    channel = bot.get_channel(cfg.get("channel_id", 0))
    embeds = result_embeds(form, user)
    ping = f"<@{form['sender_id']}> {user.mention} har svarat på formuläret."
    try:
        if channel is None:
            raise discord.NotFound  # type: ignore[call-arg]
        await channel.send(ping, embeds=[embeds[0]])
        for e in embeds[1:]:
            await channel.send(embed=e)
    except Exception:
        log.exception("Kunde inte posta svar i kanalen")
        sender = bot.get_user(form["sender_id"])
        if sender:
            try:
                await sender.send("Kunde inte posta i svarskanalen, här är svaren:")
                for e in embeds:
                    await sender.send(embed=e)
            except discord.HTTPException:
                pass


# --------------------------------------------------------------------------- #
# Bot + kommandon
# --------------------------------------------------------------------------- #
PREFIX = "!"


class OpenModalView(discord.ui.View):
    """Knapp som öppnar frågepopupen (popups kan bara öppnas från en knapp/interaktion)."""

    def __init__(self, author_id: int, target: discord.Member):
        super().__init__(timeout=300)
        self.author_id = author_id
        self.target = target

    @discord.ui.button(label="Write questions", style=discord.ButtonStyle.primary)
    async def open(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.author_id:
            return await interaction.response.send_message("Only the sender can use this.", ephemeral=True)
        await interaction.response.send_modal(QuestionsModal(self.target))

    async def on_timeout(self):
        self.clear_items()


class FormBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True  # privilegierad: slå på i Developer Portal
        super().__init__(command_prefix=PREFIX, intents=intents, help_command=None)

    async def setup_hook(self):
        self.add_dynamic_items(AnswerButton, RetryButton)

    async def on_ready(self):
        log.info("Inloggad som %s", self.user)

    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel):
        role = discord.utils.get(channel.guild.roles, name=QUARANTINE_ROLE_NAME)
        if role:
            try:
                await channel.set_permissions(role, view_channel=False, reason="Karantänroll")
            except discord.HTTPException:
                pass


bot = FormBot()


@bot.command(name="form")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def form_cmd(ctx: commands.Context, user: discord.Member):
    """!form @user – skicka ett formulär i DM"""
    if user.bot:
        return await ctx.reply("You can't send a form to a bot.")
    await ctx.reply(
        f"Click the button to write the questions for {user.mention}.",
        view=OpenModalView(ctx.author.id, user),
        allowed_mentions=discord.AllowedMentions.none(),
    )


@bot.command(name="setup")
@commands.guild_only()
@commands.has_permissions(manage_guild=True)
async def setup_cmd(
    ctx: commands.Context,
    results_channel: discord.TextChannel,
    block_category: discord.CategoryChannel | None = None,
    *,
    block_message: str | None = None,
):
    """!setup #results-channel [category name/ID] [block message]"""
    cfg = store.guild_cfg(ctx.guild.id)
    cfg["channel_id"] = results_channel.id
    cfg["block_category_id"] = block_category.id if block_category else None
    if block_message:
        cfg["block_message"] = trunc(block_message, 1000)
    cfg.setdefault("block_message", DEFAULT_BLOCK_MESSAGE)
    store.save()
    notes = []
    try:
        await get_quarantine_role(ctx.guild)
    except discord.HTTPException as e:
        notes.append(f"⚠️ Could not create the {QUARANTINE_ROLE_NAME} role ({e}). Give the bot Manage Roles/Channels.")
    await ctx.reply(
        f"✅ Done!\n• Results: {results_channel.mention}\n"
        f"• Block category: {block_category.mention if block_category else 'none'}\n"
        f"• Block message: {cfg['block_message']}\n" + "\n".join(notes)
    )


@bot.event
async def on_command_error(ctx: commands.Context, error: commands.CommandError):
    if isinstance(error, commands.CommandNotFound):
        return
    if isinstance(error, commands.MissingPermissions):
        msg = "You need the **Manage Server** permission to use this."
    elif isinstance(error, (commands.MissingRequiredArgument, commands.BadArgument)):
        msg = f"Usage: `!form @user` or `!setup #results-channel [category] [block message]`\n({error})"
    elif isinstance(error, commands.NoPrivateMessage):
        msg = "This only works in a server."
    else:
        log.exception("Kommandofel", exc_info=error)
        msg = "Something went wrong."
    await ctx.reply(msg)


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("Sätt DISCORD_TOKEN i .env")
    bot.run(TOKEN)
