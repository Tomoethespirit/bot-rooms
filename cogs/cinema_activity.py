# -*- coding: utf-8 -*-
"""Кинотеатр Night Cat (Discord Activity): синхронный показ без ведущего.

Плеер живёт на Cloudflare Worker (nightcat-cinema.tomoethespirit.workers.dev)
и в Discord Activity «rooms». Состояние эфира (что и когда идёт) хранится
в Worker KV; бот умеет его читать (афиша), обновлять (старт/стоп марафона
по секрету) и создавать ссылку-приглашение в активити для голосового канала.
"""

from __future__ import annotations

import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

from storage import DATA_DIR, load, save
from version import BUILD

log = logging.getLogger(__name__)

ACTIVITY_FILE = "cinema_activity.json"
CINEMA_FILE = "cinema.json"
SECRET_FILE = os.path.join(DATA_DIR, "cinema_worker_secret.txt")

DEFAULT_ACTIVITY_APP_ID = 1574088452377415701  # приложение rooms
DEFAULT_WORKER_URL = "https://nightcat-cinema.tomoethespirit.workers.dev"
UA = "NightCatCinemaBot/1.0"
COLOR = 0xA9C9FF
MSK = timezone(timedelta(hours=3))

MARATHON_TITLE = "Новогодний кино-марафон Night Cat"
# старт марафона: 31 декабря, 15:00 МСК
MARATHON_START = (2026, 12, 31, 15, 0)

# Библиотека фильмов: key = имя файла в GitHub-релизе v1 (nightcat-cinema-media)
MOVIES = [
    {"key": "ironiya_sudby.mp4", "title": "Ирония судьбы, или С лёгким паром! (1975)", "duration": 11052.0},
    {"key": "ivan_vasilievich.mp4", "title": "Иван Васильевич меняет профессию (1973)", "duration": 5499.14},
    {"key": "odin_doma.mp4", "title": "Один дома (1990)", "duration": 6173.64},
    {"key": "grinch_2018.mp4", "title": "Гринч (2018)", "duration": 5149.19},
    {"key": "karnavalnaya_noch.mp4", "title": "Карнавальная ночь (1956)", "duration": 4531.17},
]


# ── Настройки ────────────────────────────────────────────────────────────────

def _config() -> dict:
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(base, "config.json")
    try:
        import json
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def activity_app_id() -> int:
    raw = (os.environ.get("CINEMA_ACTIVITY_ID") or "").strip() or str(_config().get("cinema_activity_id") or "")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = 0
    return value or DEFAULT_ACTIVITY_APP_ID


def worker_url() -> str:
    raw = (os.environ.get("CINEMA_WORKER_URL") or "").strip() or str(_config().get("cinema_worker_url") or "")
    return (raw or DEFAULT_WORKER_URL).rstrip("/")


def worker_secret() -> str:
    for name in ("CINEMA_WORKER_SECRET",):
        val = (os.environ.get(name) or "").strip()
        if val:
            return val
    try:
        if os.path.exists(SECRET_FILE):
            val = open(SECRET_FILE, encoding="utf-8").read().strip()
            if val:
                return val
    except OSError:
        pass
    return str(_config().get("cinema_worker_secret") or "").strip()


def _cinema_channels(guild_id: int) -> tuple[int, int]:
    """(voice_channel_id, text_channel_id) из настроек обычного кинотеатра."""
    data = load(CINEMA_FILE, {})
    g = (data.get("guilds") or {}).get(str(guild_id)) or {}
    try:
        vs = int(g.get("voice_channel_id") or 0)
    except (TypeError, ValueError):
        vs = 0
    try:
        ts = int(g.get("text_channel_id") or 0)
    except (TypeError, ValueError):
        ts = 0
    return vs, ts


# ── Чистые функции: время, таймлайн, статус ─────────────────────────────────

def marathon_start_ts(start=MARATHON_START) -> int:
    y, mo, d, h, mi = start
    return int(datetime(y, mo, d, h, mi, tzinfo=MSK).timestamp())


def fmt_msk_clock(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), MSK).strftime("%H:%M")


def fmt_msk_datetime(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), MSK).strftime("%d.%m %H:%M")


def fmt_duration(sec: float) -> str:
    total = int(round(max(0.0, float(sec))))
    h, m = divmod(total // 60, 60)
    if h:
        return f"{h} ч {m:02d} мин"
    return f"{m} мин"


def fmt_hms(sec: float) -> str:
    total = int(max(0, float(sec)))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def fmt_left(sec: float) -> str:
    total = int(max(0, round(float(sec))))
    d, rem = divmod(total, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    if d:
        return f"{d} д {h} ч"
    if h:
        return f"{h} ч {m} мин"
    if m:
        return f"{m} мин {s} с"
    return f"{s} с"


def total_duration(items) -> float:
    return sum(float(it.get("duration") or 0) for it in (items or []))


def schedule_lines(items, start_at: float) -> list[str]:
    """Строки афиши: «15:00 — Название (3 ч 04 мин)» + финал."""
    out = []
    cum = 0.0
    for it in items or []:
        ts = float(start_at) + cum
        title = str(it.get("title") or it.get("key") or "Фильм")
        dur = float(it.get("duration") or 0)
        out.append(f"`{fmt_msk_clock(ts)}` — {title} ({fmt_duration(dur)})")
        cum += dur
    if out:
        out.append(f"`{fmt_msk_clock(float(start_at) + cum)}` — финал 🎄")
    return out


def state_status_text(state: dict | None, now: float | None = None) -> str:
    """Короткая строка: что сейчас/скоро по состоянию из Worker."""
    now = time.time() if now is None else float(now)
    if not isinstance(state, dict) or not state.get("playing"):
        return "Сейчас ничего не идёт — ждём следующий сеанс."
    items = state.get("items") or []
    if not items:
        return "Сейчас ничего не идёт — ждём следующий сеанс."
    try:
        start = float(state.get("start_at") or 0)
    except (TypeError, ValueError):
        start = 0.0
    total = total_duration(items)
    elapsed = now - start
    if elapsed < 0:
        return f"Старт: **{fmt_msk_datetime(start)} МСК** — через {fmt_left(-elapsed)}."
    if elapsed >= total:
        return "Показ завершён 🎬 Спасибо за просмотр!"
    cum = 0.0
    for it in items:
        dur = float(it.get("duration") or 0)
        if elapsed < cum + dur:
            title = str(it.get("title") or it.get("key") or "Фильм")
            pos = elapsed - cum
            left = dur - pos
            return (
                f"Сейчас идёт: **{title}**\n"
                f"⏱ {fmt_hms(pos)} из {fmt_hms(dur)} · до конца {fmt_left(left)}"
            )
        cum += dur
    return "Показ завершён 🎬 Спасибо за просмотр!"


def next_movie_after(state: dict | None, now: float | None = None) -> str:
    """Строка «дальше: …» или пустая."""
    now = time.time() if now is None else float(now)
    if not isinstance(state, dict) or not state.get("playing"):
        return ""
    items = state.get("items") or []
    try:
        start = float(state.get("start_at") or 0)
    except (TypeError, ValueError):
        return ""
    elapsed = now - start
    cum = 0.0
    for i, it in enumerate(items):
        dur = float(it.get("duration") or 0)
        if elapsed < cum + dur:
            nxt = items[i + 1] if i + 1 < len(items) else None
            if nxt:
                return f"Дальше: **{nxt.get('title') or nxt.get('key')}** в {fmt_msk_clock(start + cum + dur)} МСК."
            return ""
        cum += dur
    return ""


def marathon_payload(start_at: int | None = None) -> dict:
    """Тело для POST /api/state на весь марафон."""
    start = marathon_start_ts() if start_at is None else int(start_at)
    return {
        "playing": True,
        "title": MARATHON_TITLE,
        "start_at": start,
        "items": [dict(m) for m in MOVIES],
    }


def build_marathon_embed(start_at: int, voice_id: int = 0, invite_url: str = "") -> discord.Embed:
    items = [dict(m) for m in MOVIES]
    total = total_duration(items)
    end_ts = float(start_at) + total
    embed = discord.Embed(
        title="🎄 " + MARATHON_TITLE,
        color=COLOR,
        description=(
            f"Старт **{fmt_msk_datetime(start_at)} МСК** · финал в **{fmt_msk_clock(end_ts)}**\n"
            "Смотрим вместе в голосовом канале через активити: видео само стартует "
            "и у всех синхронно — опаздывать и заходить позже можно, плеер догонит эфир."
        ),
    )
    embed.add_field(name="Афиша (МСК)", value="\n".join(schedule_lines(items, start_at))[:1024], inline=False)
    how = (
        f"1. Зайди в войс{(' ' + f'<#{voice_id}>') if voice_id else ''}.\n"
        "2. Нажми кнопку **🍿 Войти в кинотеатр** (или ссылку в чате) — откроется плеер.\n"
        "3. Если звук не включился сам — жми «🔊 Включить звук» (правило браузера)."
    )
    embed.add_field(name="Как смотреть", value=how[:1024], inline=False)
    embed.set_footer(text=f"Night Cat Cinema · сборка {BUILD}")
    return embed


def build_afisha_embed(state: dict | None, invite_url: str = "") -> discord.Embed:
    embed = discord.Embed(title="🎬 Кинотеатр Night Cat — афиша", color=COLOR)
    embed.description = state_status_text(state)
    if isinstance(state, dict) and state.get("playing"):
        items = state.get("items") or []
        try:
            start = float(state.get("start_at") or 0)
        except (TypeError, ValueError):
            start = 0.0
        title = str(state.get("title") or "").strip()
        if title:
            embed.add_field(name="Событие", value=title[:256], inline=False)
        if items:
            embed.add_field(name="Расписание (МСК)", value="\n".join(schedule_lines(items, start))[:1024], inline=False)
        nxt = next_movie_after(state)
        if nxt:
            embed.add_field(name="Дальше", value=nxt[:256], inline=False)
    embed.add_field(
        name="Как подключиться",
        value=(
            "Зайди в голосовой канал кинотеатра и нажми **🍿 Войти в кинотеатр**.\n"
            "Плеер сам выставит текущий момент — можно заходить в любой момент."
        ),
        inline=False,
    )
    embed.set_footer(text=f"Night Cat Cinema · сборка {BUILD}")
    return embed


def build_link_view(invite_url: str) -> discord.ui.View | None:
    if not invite_url:
        return None
    view = discord.ui.View(timeout=None)
    view.add_item(
        discord.ui.Button(
            label="🍿 Войти в кинотеатр",
            style=discord.ButtonStyle.link,
            url=invite_url,
            emoji="🎬",
        )
    )
    return view


# ── Сеть: Worker API ─────────────────────────────────────────────────────────

async def worker_get_state(timeout: float = 10.0) -> dict | None:
    url = worker_url() + "/api/state"
    try:
        async with aiohttp.ClientSession(headers={"User-Agent": UA}) as sess:
            async with sess.get(url, timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json(content_type=None)
                return data if isinstance(data, dict) else None
    except Exception as e:
        log.warning("cinema worker GET state failed: %s", e)
        return None


async def worker_post_state(payload: dict, timeout: float = 15.0) -> tuple[bool, str]:
    secret = worker_secret()
    if not secret:
        return False, "не задан секрет воркера (CINEMA_WORKER_SECRET / config.json → cinema_worker_secret)"
    url = worker_url() + "/api/state"
    headers = {"Authorization": f"Bearer {secret}", "User-Agent": UA}
    try:
        async with aiohttp.ClientSession(headers=headers) as sess:
            async with sess.post(url, json=payload, timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
                text = await resp.text()
                if resp.status == 200:
                    return True, "ok"
                return False, f"HTTP {resp.status}: {text[:200]}"
    except Exception as e:
        log.warning("cinema worker POST state failed: %s", e)
        return False, str(e)


# ── Инвайт в активити ────────────────────────────────────────────────────────

async def make_activity_invite(vc) -> str:
    invite = await vc.create_invite(
        target_type=discord.InviteTarget.embedded_application,
        target_application_id=activity_app_id(),
        max_age=604800,
        max_uses=0,
        unique=True,
    )
    return invite.url


# ── Ког ──────────────────────────────────────────────────────────────────────

class CinemaActivity(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_app_command_error(self, interaction: discord.Interaction, error):
        if isinstance(error, app_commands.MissingPermissions):
            msg = "Нужны права администратора."
        else:
            log.error("Ошибка команды кино-активити", exc_info=error)
            msg = "Что-то пошло не так — попробуй ещё раз."
        if interaction.response.is_done():
            try:
                await interaction.followup.send(msg, ephemeral=True)
            except Exception:
                pass
        else:
            await interaction.response.send_message(msg, ephemeral=True)

    async def _invite_for_guild(self, guild, voice_id: int) -> tuple[str, str]:
        """(invite_url, ошибка)."""
        vc = guild.get_channel(int(voice_id or 0))
        if vc is None or not isinstance(vc, discord.VoiceChannel):
            return "", "Голосовой канал кинотеатра не найден — проверь `/setup_cinema`."
        try:
            return await make_activity_invite(vc), ""
        except discord.HTTPException as e:
            log.warning("activity invite failed: %s", e)
            return "", "Не смог создать приглашение в активити — проверь права бота «Создавать приглашения»."

    @app_commands.command(name="афиша", description="Кинотеатр Night Cat: что идёт сейчас и расписание 🎬")
    async def afisha(self, interaction: discord.Interaction):
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message("Только на сервере.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        state = await worker_get_state()
        voice_id, _ = _cinema_channels(guild.id)
        invite_url = ""
        if voice_id:
            invite_url, _err = await self._invite_for_guild(guild, voice_id)
        embed = build_afisha_embed(state, invite_url)
        view = build_link_view(invite_url)
        if state is None:
            embed.color = discord.Color.orange()
            embed.description = "Не получилось связаться с сервером кинотеатра — попробуй чуть позже."
        await interaction.followup.send(embed=embed, view=view, ephemeral=True)

    @app_commands.command(name="киноссылка", description="Получить ссылку-приглашение в кинотеатр (активити) 🍿")
    async def kinosssylka(self, interaction: discord.Interaction):
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message("Только на сервере.", ephemeral=True)
            return
        voice_id, _ = _cinema_channels(guild.id)
        if not voice_id:
            await interaction.response.send_message(
                "Кинотеатр ещё не настроен — пусть админ вызовет `/setup_cinema`.", ephemeral=True
            )
            return
        invite_url, err = await self._invite_for_guild(guild, voice_id)
        if err:
            await interaction.response.send_message("❌ " + err, ephemeral=True)
            return
        await interaction.response.send_message(
            f"🍿 [Войти в кинотеатр]({invite_url})\n"
            f"Сначала зайди в голосовой канал <#{voice_id}>, потом жми ссылку — плеер сам догонит эфир.",
            ephemeral=True,
        )

    @app_commands.command(name="марафон", description="Анонс марафона: ссылка в активити и расписание 🎄 (админ)")
    @app_commands.describe(
        channel="Текстовый канал для анонса (по умолчанию — канал кинотеатра)",
        voice="Голосовой канал (по умолчанию — зал кинотеатра)",
        start="Когда старт: сейчас / 15:00 / 15:00:30 (МСК). Пусто = 31.12 15:00",
        ping="Кого пингануть (роль или @everyone) — по желанию",
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def marathon(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel = None,
        voice: discord.VoiceChannel = None,
        start: str = "",
        ping: discord.Role = None,
    ):
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message("Только на сервере.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        cfg_voice, cfg_text = _cinema_channels(guild.id)
        vc = voice or guild.get_channel(cfg_voice)
        ch = channel or guild.get_channel(cfg_text)
        if not isinstance(vc, discord.VoiceChannel):
            await interaction.followup.send("Не найден голосовой канал — укажи `voice:#...` или настрой `/setup_cinema`.", ephemeral=True)
            return
        if not isinstance(ch, discord.TextChannel):
            await interaction.followup.send("Не найден текстовый канал — укажи `channel:#...` или настрой `/setup_cinema`.", ephemeral=True)
            return

        start_ts = marathon_start_ts()
        raw = (start or "").strip()
        if raw:
            if raw.lower() in ("сейчас", "now"):
                start_ts = int(time.time()) + 60
            else:
                m = re.match(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$", raw)
                if m:
                    now_msk = datetime.now(MSK)
                    hh, mm, ss = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
                    target = now_msk.replace(hour=hh, minute=mm, second=ss, microsecond=0)
                    if target < now_msk - timedelta(seconds=5):
                        target += timedelta(days=1)
                    start_ts = int(target.timestamp())
        if start_ts < int(time.time()) - 60:
            await interaction.followup.send("Время старта уже прошло — соберу новый марафон с 31.12 15:00 или укажи `start:сейчас`.", ephemeral=True)
            return

        invite_url, err = await self._invite_for_guild(guild, vc.id)
        if err:
            await interaction.followup.send("❌ " + err, ephemeral=True)
            return

        payload = marathon_payload(start_ts)
        ok, msg = await worker_post_state(payload)
        if not ok:
            # без секрета всё равно можем объявить, если в воркере уже стоит этот марафон
            cur = await worker_get_state()
            cur_start = int((cur or {}).get("start_at") or 0)
            same = bool(cur and cur.get("playing") and abs(cur_start - start_ts) <= 120 and len(cur.get("items") or []) == len(MOVIES))
            if not same:
                await interaction.followup.send(f"❌ Не смог обновить состояние эфира: {msg}", ephemeral=True)
                return

        embed = build_marathon_embed(start_ts, vc.id, invite_url)
        view = build_link_view(invite_url)
        content = ""
        if ping is not None:
            content = f"{ping.mention} 🎬"
        try:
            sent = await ch.send(content=content or None, embed=embed, view=view)
        except discord.HTTPException as e:
            await interaction.followup.send(f"❌ Не смог отправить анонс в {ch.mention}: {e}", ephemeral=True)
            return

        st = _load_file()
        st["marathon"] = {
            "message_id": sent.id,
            "channel_id": ch.id,
            "voice_id": vc.id,
            "start_at": start_ts,
            "invite_url": invite_url,
        }
        _save_file(st)
        await interaction.followup.send(
            f"🎄 Анонс отправлен в {ch.mention}: старт {fmt_msk_datetime(start_ts)} МСК.\n"
            f"[🍿 Ссылка на кинотеатр]({invite_url})",
            ephemeral=True,
        )

    @app_commands.command(name="киностоп", description="Остановить эфир кинотеатра (админ) ⏹")
    @app_commands.checks.has_permissions(administrator=True)
    async def kinostop(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        ok, msg = await worker_post_state(
            {"playing": False, "title": MARATHON_TITLE, "start_at": 0, "items": []}
        )
        if not ok:
            await interaction.followup.send(f"❌ Не смог остановить эфир: {msg}", ephemeral=True)
            return
        await interaction.followup.send("⏹ Эфир остановлен — у зрителей плеер покажет «показ завершён».", ephemeral=True)


def _load_file() -> dict:
    data = load(ACTIVITY_FILE, {})
    return data if isinstance(data, dict) else {}


def _save_file(data: dict):
    save(ACTIVITY_FILE, data)


async def setup(bot: commands.Bot):
    await bot.add_cog(CinemaActivity(bot))
