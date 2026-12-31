# -*- coding: utf-8 -*-
"""Кинотеатр: афиша, очередь фильмов, сбор и запуск Watch Together.

Discord не даёт обычному боту стримить видео в войс, поэтому показ идёт
через официальное активити «Watch Together»: плей и пауза у всех
синхронизируются внутри активити. Бот ведёт очередь, сбор «иду»,
кидает ссылку в текстовый канал и запускает/закрывает показ.
"""

import logging
import re
import time

import discord
from discord import app_commands
from discord.ext import commands

from storage import load, save
from version import BUILD

log = logging.getLogger(__name__)

CINEMA_FILE = "cinema.json"
COLOR = 0xA9C9FF

# Официальное активити Discord «Watch Together» (то же, что в RoomPanel → Активити)
WATCH_TOGETHER_APP_ID = 880218394199220334

MAX_QUEUE = 15
MAX_TITLE = 100
MAX_URL = 500
MAX_GOING = 100

ALLOWED_SCHEMES = ("http://", "https://")


# ── Данные ────────────────────────────────────────────────────────────────────

def _guilds() -> dict:
    data = load(CINEMA_FILE, {})
    guilds = data.get("guilds")
    if not isinstance(guilds, dict):
        guilds = {}
        data["guilds"] = guilds
    return guilds


def _state(guild_id: int) -> dict:
    """Состояние кинотеатра гильдии с дефолтами."""
    raw = _guilds().get(str(guild_id))
    st = raw if isinstance(raw, dict) else {}
    st.setdefault("voice_channel_id", 0)
    st.setdefault("text_channel_id", 0)
    st.setdefault("panel_message_id", 0)
    st.setdefault("queue", [])
    st.setdefault("current", None)
    st.setdefault("going", [])
    st.setdefault("announce", {})
    st.setdefault("next_id", 1)
    return st


def _save_state(guild_id: int, st: dict):
    data = load(CINEMA_FILE, {})
    guilds = data.get("guilds")
    if not isinstance(guilds, dict):
        guilds = {}
    guilds[str(guild_id)] = st
    data["guilds"] = guilds
    save(CINEMA_FILE, data)


# ── Чистые функции: фильмы, очередь, сбор ─────────────────────────────────────

def clean_title(title) -> str:
    return re.sub(r"\s+", " ", str(title or "")).strip()[:MAX_TITLE]


def fmt_pause_info(st: dict, guild: discord.Guild | None = None) -> str:
    """Возвращает строку с информацией о паузе, или пустую строку."""
    paused = st.get("paused_users") or {}
    if not paused:
        return ""
    now = time.time()
    lines = []
    for uid, exp in paused.items():
        remaining = max(0, round(exp - now))
        if remaining > 0:
            u = guild.get_member(int(uid)) if guild else None
            name = u.display_name if u else f"User {uid}"
            lines.append(f"{name}: {remaining} с")
    if not lines:
        return ""
    return "Пауза: " + "; ".join(lines)


def clean_url(url) -> str:
    """Пропускаем только http(s)-ссылки. «youtube.com/...» дополняем https://."""
    u = str(url or "").strip()
    if not u:
        return ""
    low = u.lower()
    if not low.startswith(ALLOWED_SCHEMES) and re.match(
        r"^[\w.-]+\.[a-zа-яё]{2,}(?::\d+)?(?:[/?#]|$)", u, re.IGNORECASE
    ):
        u = "https://" + u
    if not u.lower().startswith(ALLOWED_SCHEMES):
        return ""
    if len(u) > MAX_URL or any(ch.isspace() for ch in u):
        return ""
    return u


def add_movie(st: dict, title, url, user_id: int, user_name: str = ""):
    """Добавить фильм в конец очереди. Возвращает (ok, текст, элемент)."""
    title = clean_title(title)
    url = clean_url(url)
    if not title:
        return False, "Название пустое — напиши, что смотрим.", None
    if not url:
        return False, "Нужна ссылка вида https://… (http/https).", None
    queue = st.setdefault("queue", [])
    if not isinstance(queue, list):
        queue = []
        st["queue"] = queue
    if any(item.get("url") == url for item in queue if isinstance(item, dict)):
        return False, "Такой фильм уже стоит в очереди.", None
    current = st.get("current")
    if isinstance(current, dict) and current.get("url") == url:
        return False, "Этот фильм сейчас идёт.", None
    if len(queue) >= MAX_QUEUE:
        return False, f"Очередь уже полная ({MAX_QUEUE} фильмов).", None
    try:
        nid = int(st.get("next_id") or 1)
    except (TypeError, ValueError):
        nid = 1
    st["next_id"] = nid + 1
    item = {
        "id": nid,
        "title": title,
        "url": url,
        "added_by": int(user_id),
        "added_name": str(user_name or "")[:80],
        "added_at": int(time.time()),
    }
    queue.append(item)
    return True, f"«{title}» добавлен в очередь.", item


def toggle_going(st: dict, user_id: int):
    """Переключить «🙋 Иду». True — добавили, False — убрали, None — сбор полон."""
    going = st.setdefault("going", [])
    if not isinstance(going, list):
        going = []
        st["going"] = going
    uid = int(user_id)
    if uid in going:
        going.remove(uid)
        return False
    if len(going) >= MAX_GOING:
        return None
    going.append(uid)
    return True


def next_block(st: dict, only_if_idle: bool = True) -> str:
    """Текст отказа для запуска/следующего. Пустая строка — можно запускать."""
    if only_if_idle and st.get("current"):
        return "Показ уже идёт — жми «⏭ Дальше» или «⏹ Завершить»."
    queue = st.get("queue") or []
    if not queue:
        return "Очередь пуста — добавь фильм кнопкой «➕ Предложить фильм»."
    return ""


def pop_next(st: dict, user_id: int, user_name: str = "") -> dict:
    """Взять первый фильм из очереди и сделать его текущим показом."""
    queue = st.get("queue") or []
    while queue and not isinstance(queue[0], dict):
        queue.pop(0)
    item = queue.pop(0)
    current = {
        "id": item.get("id"),
        "title": item.get("title") or "Фильм",
        "url": item.get("url") or "",
        "added_by": item.get("added_by"),
        "started_by": int(user_id),
        "started_name": str(user_name or "")[:80],
        "started_at": int(time.time()),
        "invite_url": "",
    }
    st["current"] = current
    return current


def is_admin(member) -> bool:
    """Админ или право «Управлять каналами» (стафф с румсами)."""
    perms = getattr(member, "guild_permissions", None)
    if perms is None:
        return False
    return bool(getattr(perms, "administrator", False) or getattr(perms, "manage_channels", False))


def can_stop(member, current: dict) -> bool:
    if not isinstance(current, dict):
        return False
    if is_admin(member):
        return True
    try:
        return int(current.get("started_by") or 0) == int(getattr(member, "id", 0) or 0)
    except (TypeError, ValueError):
        return False


def stop_screening(st: dict, member):
    """Завершить показ. Возвращает (ok, текст)."""
    current = st.get("current")
    if not isinstance(current, dict):
        return False, "Сейчас показ не идёт."
    if not can_stop(member, current):
        return False, "Остановить показ может админ или тот, кто его запустил."
    title = current.get("title") or "фильм"
    st["current"] = None
    st["going"] = []
    st["announce"] = {}
    return True, f"⏹ Показ «{title}» завершён."


def clear_queue(st: dict) -> int:
    """Очистить очередь. Возвращает, сколько фильмов убрали."""
    queue = st.get("queue") or []
    n = len(queue) if isinstance(queue, list) else 0
    st["queue"] = []
    return n


# ── Embed панели ──────────────────────────────────────────────────────────────

def _mentions_text(uids, limit: int = 800) -> str:
    parts = []
    used = 0
    for uid in uids or []:
        try:
            tag = f"<@{int(uid)}>"
        except (TypeError, ValueError):
            continue
        if used + len(tag) + 1 > limit:
            break
        parts.append(tag)
        used += len(tag) + 1
    rest = len([u for u in (uids or []) if str(u).lstrip("-").isdigit()]) - len(parts)
    text = " ".join(parts)
    if rest > 0:
        text = (text + f" и ещё {rest}").strip()
    return text


def build_embed(guild_id: int, st: dict, guild: discord.Guild | None = None) -> discord.Embed:
    current = st.get("current")
    queue = st.get("queue") or []
    going = st.get("going") or []

    if isinstance(current, dict):
        title = f"🎬 Сейчас в кино: {current.get('title') or 'Фильм'}"
        lines = []
        if current.get("url"):
            lines.append(f"[Открыть фильм]({current['url']})")
        if current.get("started_by"):
            lines.append(f"Запустил: <@{int(current['started_by'])}>")
        if current.get("invite_url"):
            lines.append(f"[🍿 Войти в Watch Together]({current['invite_url']})")
        desc = "\n".join(lines) or "Показ идёт."
    else:
        title = "🎬 Кинотеатр"
        desc = (
            "Показ не идёт. Добавь фильм в очередь, нажми «🙋 Иду» — и запускаем!\n"
            "Плей и пауза у всех синхронизируются внутри Watch Together."
        )
    if st.get("voice_channel_id"):
        desc += f"\nЗал: <#{int(st['voice_channel_id'])}>"
    embed = discord.Embed(title=title, description=desc[:4096], color=COLOR)

    # Очередь
    if isinstance(queue, list) and queue:
        lines = []
        shown = 0
        for i, item in enumerate(queue, 1):
            if not isinstance(item, dict):
                continue
            line = f"{i}. **{item.get('title') or 'Фильм'}** — [ссылка]({item.get('url') or '#'})"
            if item.get("added_by"):
                line += f" · <@{int(item['added_by'])}>"
            if sum(len(x) + 1 for x in lines) + len(line) > 950:
                break
            lines.append(line)
            shown += 1
        rest = len(queue) - shown
        if rest > 0:
            lines.append(f"… и ещё {rest}")
        embed.add_field(name=f"Очередь ({len(queue)})", value="\n".join(lines)[:1024], inline=False)
    else:
        embed.add_field(name="Очередь", value="пусто — жми «➕ Предложить фильм»", inline=False)

    # Сбор «иду»
    if going:
        txt = f"({len(going)}) {_mentions_text(going)}".strip()
        embed.add_field(name="Сбор", value=txt[:1024], inline=False)
    else:
        embed.add_field(name="Сбор", value="пока никого — жми «🙋 Иду»", inline=False)

    embed.set_footer(text=f"Плей/пауза — внутри Watch Together · сборка {BUILD}")
    # Добавляем поле про паузу вниз эмбеда
    pause_info = fmt_pause_info(st, guild)
    if pause_info:
        embed.add_field(name="⏸ Пауза", value=pause_info, inline=False)
    return embed


# ── Инвайт Watch Together и панель ────────────────────────────────────────────

async def _watch_invite(vc) -> str:
    invite = await vc.create_invite(
        target_type=discord.InviteTarget.embedded_application,
        target_application_id=WATCH_TOGETHER_APP_ID,
        max_age=3600,
    )
    return invite.url


async def _ensure_panel(guild, st: dict, post_new: bool = False):
    """Обновить эмбед панели в текстовом канале. post_new — запостить, если нет."""
    ch = guild.get_channel(int(st.get("text_channel_id") or 0))
    if ch is None:
        return None
    embed = build_embed(guild.id, st, guild)
    mid = int(st.get("panel_message_id") or 0)
    if mid:
        try:
            msg = await ch.fetch_message(mid)
            await msg.edit(embed=embed, view=CinemaPanel())
            return msg
        except (discord.HTTPException, AttributeError, ValueError):
            pass
    if not post_new:
        return None
    try:
        msg = await ch.send(embed=embed, view=CinemaPanel())
    except (discord.HTTPException, AttributeError):
        return None
    st["panel_message_id"] = msg.id
    _save_state(guild.id, st)
    return msg


async def _refresh_panel(guild, st: dict):
    try:
        await _ensure_panel(guild, st, post_new=False)
    except Exception:
        log.exception("Не смог обновить панель кинотеатра")


async def _close_announce(guild, ann):
    if not isinstance(ann, dict) or not ann:
        return
    ch = guild.get_channel(int(ann.get("channel_id") or 0))
    mid = int(ann.get("message_id") or 0)
    if ch is None or not mid:
        return
    try:
        msg = await ch.fetch_message(mid)
        await msg.edit(
            content=f"🎬 Показ завершён: **{ann.get('title') or 'фильм'}**",
            view=None,
        )
    except (discord.HTTPException, AttributeError, ValueError):
        pass


async def _announce_screening(guild, st: dict, current: dict, invite_url: str):
    """Публичное объявление в текстовом канале кинотеатра."""
    ch = guild.get_channel(int(st.get("text_channel_id") or 0))
    if ch is None:
        return None
    lines = [
        f"🎬 **Начинаем показ: {current.get('title') or 'Фильм'}**",
        current.get("url") or "",
        f"[🍿 Открыть Watch Together]({invite_url}) — зайди в войс <#{int(st.get('voice_channel_id') or 0)}>.",
    ]
    going = [u for u in (st.get("going") or []) if str(u).lstrip("-").isdigit()]
    if going:
        pings = " ".join(f"<@{int(u)}>" for u in going[:20])
        lines.append(f"{pings} — сбор объявлен!")
    try:
        msg = await ch.send(
            content="\n".join(x for x in lines if x),
            allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
        )
    except (discord.HTTPException, AttributeError):
        return None
    st["announce"] = {
        "channel_id": ch.id,
        "message_id": msg.id,
        "title": current.get("title") or "Фильм",
    }
    return msg


# ── Модалка «Предложить фильм» ────────────────────────────────────────────────

class CinemaAddModal(discord.ui.Modal, title="Предложить фильм"):
    movie_title = discord.ui.TextInput(
        label="Название",
        placeholder="Например: Один дома",
        max_length=MAX_TITLE,
    )
    movie_url = discord.ui.TextInput(
        label="Ссылка (http/https)",
        placeholder="https://…",
        max_length=MAX_URL,
    )

    async def on_submit(self, interaction: discord.Interaction):
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message("Только на сервере.", ephemeral=True)
            return
        st = _state(guild.id)
        ok, msg, _item = add_movie(
            st,
            self.movie_title.value,
            self.movie_url.value,
            interaction.user.id,
            getattr(interaction.user, "display_name", "") or str(interaction.user),
        )
        if not ok:
            await interaction.response.send_message(f"❌ {msg}", ephemeral=True)
            return
        _save_state(guild.id, st)
        await interaction.response.send_message(f"✅ {msg}", ephemeral=True)
        await _refresh_panel(guild, st)


# ── Панель управления (persistent view) ───────────────────────────────────────

class CinemaPanel(discord.ui.View):
    """Кнопки кинотеатра. Один общий кинотеатр на гильдию."""

    def __init__(self):
        super().__init__(timeout=None)

    @staticmethod
    def _context(interaction: discord.Interaction, need_voice: bool = False):
        """(guild, state, ошибка). Если ошибка — уже ответили пользователю."""
        guild = interaction.guild
        if guild is None:
            return None, None, "Только на сервере."
        st = _state(guild.id)
        if not st.get("voice_channel_id") or not st.get("text_channel_id"):
            return None, None, "Кинотеатр ещё не настроен — пусть админ вызовет /setup_cinema."
        if need_voice:
            vc = guild.get_channel(int(st.get("voice_channel_id") or 0))
            if vc is None:
                return None, None, "Голосовой канал кинотеатра не найден — проверь /setup_cinema."
        return guild, st, ""

    # 1. 🙋 Иду — сбор участников
    @discord.ui.button(label="🙋 Иду", style=discord.ButtonStyle.success, custom_id="cinema_going", row=0)
    async def going(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild, st, err = self._context(interaction)
        if err:
            await interaction.response.send_message(err, ephemeral=True); return
        result = toggle_going(st, interaction.user.id)
        if result is None:
            await interaction.response.send_message("Сбор уже переполнен 😅", ephemeral=True); return
        _save_state(guild.id, st)
        text = "🙋 Ты в сборе! Когда начнём — пинганём." if result else "Ок, убрал тебя из сбора."
        await interaction.response.send_message(text, ephemeral=True)
        await _refresh_panel(guild, st)

    # 2. ➕ Предложить фильм
    @discord.ui.button(label="➕ Предложить фильм", style=discord.ButtonStyle.primary, custom_id="cinema_add", row=0)
    async def add(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild, _st, err = self._context(interaction)
        if err:
            await interaction.response.send_message(err, ephemeral=True); return
        await interaction.response.send_modal(CinemaAddModal())

    # 3. 🔗 Ссылка на Watch Together
    @discord.ui.button(label="🔗 Ссылка", style=discord.ButtonStyle.secondary, custom_id="cinema_link", row=0)
    async def link(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild, st, err = self._context(interaction, need_voice=True)
        if err:
            await interaction.response.send_message(err, ephemeral=True); return
        vc = guild.get_channel(int(st["voice_channel_id"]))
        try:
            url = await _watch_invite(vc)
        except discord.HTTPException:
            await interaction.response.send_message(
                "Не смог создать ссылку Watch Together — проверь права бота «Создавать приглашения».",
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            f"🍿 [Открыть Watch Together]({url}) — сначала зайди в {vc.mention}, потом жми ссылку.\n"
            "Плей и пауза синхронизируются у всех внутри активити.",
            ephemeral=True,
        )

    # 4. ▶️ Запустить первый фильм из очереди
    @discord.ui.button(label="▶️ Запустить", style=discord.ButtonStyle.success, custom_id="cinema_start", row=1)
    async def start(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild, st, err = self._context(interaction, need_voice=True)
        if err:
            await interaction.response.send_message(err, ephemeral=True); return
        block = next_block(st, only_if_idle=True)
        if block:
            await interaction.response.send_message(block, ephemeral=True); return
        vc = guild.get_channel(int(st["voice_channel_id"]))
        try:
            url = await _watch_invite(vc)
        except discord.HTTPException:
            await interaction.response.send_message(
                "Не смог создать приглашение Watch Together — проверь права бота.", ephemeral=True
            ); return
        await interaction.response.defer(ephemeral=True)
        current = pop_next(st, interaction.user.id, getattr(interaction.user, "display_name", ""))
        current["invite_url"] = url
        _save_state(guild.id, st)
        await _announce_screening(guild, st, current, url)
        _save_state(guild.id, st)
        await _refresh_panel(guild, st)
        await interaction.followup.send(
            f"🎬 Показ запущен: **{current['title']}**. Ссылка и пинг сбора — в текстовом канале.",
            ephemeral=True,
        )

    # 5. ⏭ Дальше — следующий фильм из очереди
    @discord.ui.button(label="⏭ Дальше", style=discord.ButtonStyle.secondary, custom_id="cinema_next", row=1)
    async def next_movie(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild, st, err = self._context(interaction, need_voice=True)
        if err:
            await interaction.response.send_message(err, ephemeral=True); return
        current = st.get("current")
        if isinstance(current, dict) and not can_stop(interaction.user, current):
            await interaction.response.send_message(
                "Следующий фильм может запустить админ или тот, кто запустил текущий.",
                ephemeral=True,
            ); return
        block = next_block(st, only_if_idle=False)
        if block:
            await interaction.response.send_message(block, ephemeral=True); return
        vc = guild.get_channel(int(st["voice_channel_id"]))
        try:
            url = await _watch_invite(vc)
        except discord.HTTPException:
            await interaction.response.send_message(
                "Не смог создать приглашение Watch Together — проверь права бота.", ephemeral=True
            ); return
        await interaction.response.defer(ephemeral=True)
        await _close_announce(guild, st.get("announce") or {})
        current = pop_next(st, interaction.user.id, getattr(interaction.user, "display_name", ""))
        current["invite_url"] = url
        _save_state(guild.id, st)
        await _announce_screening(guild, st, current, url)
        _save_state(guild.id, st)
        await _refresh_panel(guild, st)
        await interaction.followup.send(f"⏭ Следующий: **{current['title']}**.", ephemeral=True)

    # 5. ⏸ Отрваться (на 2 мин) — поставит паузу ТОЛЬКО у тебя, others не заметят
    @discord.ui.button(label="⏸ Отрваться", style=discord.ButtonStyle.secondary, custom_id="cinema_pause", row=1)
    async def pause(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild, st, err = self._context(interaction, need_voice=True)
        if err:
            await interaction.response.send_message(err, ephemeral=True); return
        # toggles pause: если уже Pauzed — разморозим на 2 мин с нуля, иначе — сразу 2 мин
        now = time.time()
        # чистим устаревшие записи перед работой, чтобы KV не росло вечно
        paused = st.get("paused_users") or {}
        paused = {u: e for u, e in paused.items() if e > now}
        uid = str(interaction.user.id)
        if uid in paused and now < paused[uid]:
            # уже Pauzed и время не вышло — разморозим на 2 мин с нуля
            paused[uid] = now + 120
            action = "разморозить"
        else:
            # поставим Pauzed на 2 мин
            paused[uid] = now + 120
            action = "поставить паузу"
        st["paused_users"] = paused
        _save_state(guild.id, st)
        await interaction.response.send_message(f"✅ {action} на 2 мин — через /кино ты вернёшься в эфир автоматически.", ephemeral=True)
        await _refresh_panel(guild, st)

    # 6. ⏹ Завершить показ
    @discord.ui.button(label="⏹ Завершить", style=discord.ButtonStyle.danger, custom_id="cinema_stop", row=1)
    async def stop(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild, st, err = self._context(interaction)
        if err:
            await interaction.response.send_message(err, ephemeral=True); return
        old_ann = st.get("announce") or {}
        ok, msg = stop_screening(st, interaction.user)
        if not ok:
            await interaction.response.send_message(msg, ephemeral=True); return
        _save_state(guild.id, st)
        await interaction.response.send_message(msg, ephemeral=True)
        await _close_announce(guild, old_ann)
        await _refresh_panel(guild, st)

    # 7. 🗑 Очистить очередь (админ)
    @discord.ui.button(label="🗑 Очистить очередь", style=discord.ButtonStyle.danger, custom_id="cinema_clear", row=2)
    async def clear(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild, st, err = self._context(interaction)
        if err:
            await interaction.response.send_message(err, ephemeral=True); return
        if not is_admin(interaction.user):
            await interaction.response.send_message(
                "Очистить очередь может только администратор.", ephemeral=True
            ); return
        n = clear_queue(st)
        _save_state(guild.id, st)
        await interaction.response.send_message(f"🗑 Очередь очищена (убрано: {n}).", ephemeral=True)
        await _refresh_panel(guild, st)


# ── Ког и команды ─────────────────────────────────────────────────────────────

class Cinema(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._view_added = False

    @commands.Cog.listener()
    async def on_ready(self):
        if not self._view_added:
            self._view_added = True
            try:
                self.bot.add_view(CinemaPanel())
            except Exception:
                log.exception("Не смог повесить persistent view кинотеатра")

    async def cog_app_command_error(self, interaction: discord.Interaction, error):
        if isinstance(error, app_commands.MissingPermissions):
            msg = "Нужны права администратора."
        else:
            log.error("Ошибка команды кинотеатра", exc_info=error)
            msg = "Что-то пошло не так — попробуй ещё раз."
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)

    @app_commands.command(name="setup_cinema", description="Настроить кинотеатр: войс-зал и текстовый канал с панелью")
    @app_commands.describe(
        voice="Голосовой канал, где смотрим кино",
        text="Текстовый канал для афиши, очереди и сбора",
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def setup_cinema(
        self,
        interaction: discord.Interaction,
        voice: discord.VoiceChannel = None,
        text: discord.TextChannel = None,
    ):
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message("Только на сервере.", ephemeral=True); return
        await interaction.response.defer(ephemeral=True)
        st = _state(guild.id)
        old_text = int(st.get("text_channel_id") or 0)
        if voice is not None:
            st["voice_channel_id"] = voice.id
        if text is not None:
            if text.id != old_text:
                st["panel_message_id"] = 0
            st["text_channel_id"] = text.id
        if not st.get("voice_channel_id") or not st.get("text_channel_id"):
            await interaction.followup.send(
                "Нужны оба канала: `/setup_cinema voice:#кино text:#кино-афиша`.",
                ephemeral=True,
            )
            return
        _save_state(guild.id, st)
        msg = await _ensure_panel(guild, st, post_new=True)
        vc = guild.get_channel(int(st["voice_channel_id"]))
        ch = guild.get_channel(int(st["text_channel_id"]))
        embed = discord.Embed(
            title="✅ Кинотеатр настроен",
            color=discord.Color.green(),
            description=(
                f"Зал: {vc.mention if vc else 'не найден'}\n"
                f"Афиша: {ch.mention if ch else 'не найден'}\n"
                "Панель с кнопками — в канале афиши. Плей/пауза — внутри Watch Together."
            ),
        )
        if msg is None:
            embed.add_field(
                name="Панель не отправилась",
                value="Проверь права бота в текстовом канале (Писать сообщения + Встраивать ссылки).",
                inline=False,
            )
        embed.set_footer(text=f"сборка {BUILD}")
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="cinema", description="Кинотеатр: что идёт, очередь и сбор")
    async def cinema(self, interaction: discord.Interaction):
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message("Только на сервере.", ephemeral=True); return
        st = _state(guild.id)
        if not st.get("voice_channel_id") or not st.get("text_channel_id"):
            await interaction.response.send_message(
                "Кинотеатр ещё не настроен — админ: `/setup_cinema voice:#... text:#...`.",
                ephemeral=True,
            ); return
        await interaction.response.send_message(
            embed=build_embed(guild.id, st, guild), view=CinemaPanel(), ephemeral=True
        )

    @app_commands.command(name="cinema_add", description="Добавить фильм в очередь кинотеатра")
    @app_commands.describe(title="Название фильма", link="Ссылка http/https")
    async def cinema_add(self, interaction: discord.Interaction, title: str, link: str):
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message("Только на сервере.", ephemeral=True); return
        st = _state(guild.id)
        ok, msg, _item = add_movie(
            st,
            title,
            link,
            interaction.user.id,
            getattr(interaction.user, "display_name", "") or str(interaction.user),
        )
        if not ok:
            await interaction.response.send_message(f"❌ {msg}", ephemeral=True); return
        _save_state(guild.id, st)
        await interaction.response.send_message(f"✅ {msg}", ephemeral=True)
        await _refresh_panel(guild, st)


async def setup(bot: commands.Bot):
    await bot.add_cog(Cinema(bot))
