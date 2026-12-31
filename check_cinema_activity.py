# -*- coding: utf-8 -*-
"""Проверка кино-активити (Night Cat Cinema) без Discord и без сети."""

import asyncio
import os
import re
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

TMP = tempfile.mkdtemp(prefix="cinema_activity_check_")
sys.path.insert(0, r"C:\Users\tomoe\Downloads\bot-rooms")

import storage

storage.DATA_DIR = os.path.join(TMP, "data")
os.makedirs(storage.DATA_DIR, exist_ok=True)

from cogs import cinema_activity as ca

fails = []


def check(name, cond, extra=""):
    print(("OK   " if cond else "FAIL ") + name + (f"  {extra}" if extra else ""))
    if not cond:
        fails.append(name)


# ── Библиотека и таймлайн ─────────────────────────────────────────────────────

check("5 movies", len(ca.MOVIES) == 5)
for i, mv in enumerate(ca.MOVIES):
    check(f"movie {i} fields", bool(mv["key"]) and bool(mv["title"]) and mv["duration"] > 60)
check("keys unique", len({m["key"] for m in ca.MOVIES}) == len(ca.MOVIES))
total = ca.total_duration(ca.MOVIES)
check("total ~9h", abs(total - 32400) < 600, f"{total:.1f}s")

start = ca.marathon_start_ts()
check("start = 2026-12-31 12:00 UTC", start == 1798718400, str(start))
from datetime import datetime, timezone
check("start MSK 15:00", datetime.fromtimestamp(start, ca.MSK).strftime("%d.%m %H:%M") == "31.12 15:00")

check("fmt_duration h", ca.fmt_duration(11052) == "3 ч 04 мин", ca.fmt_duration(11052))
check("fmt_duration m", ca.fmt_duration(300) == "5 мин")
check("fmt_hms short", ca.fmt_hms(75) == "01:15")
check("fmt_hms long", ca.fmt_hms(3661) == "1:01:01")
check("fmt_left h", "ч" in ca.fmt_left(3725))
check("fmt_left m", "мин" in ca.fmt_left(125))
check("fmt_left s", ca.fmt_left(42) == "42 с")
check("fmt_left zero", ca.fmt_left(-10) == "0 с")

lines = ca.schedule_lines(ca.MOVIES, start)
check("schedule 6 lines", len(lines) == 6, str(len(lines)))
check("schedule starts 15:00", lines[0].startswith("`15:00`"), lines[0])
check("schedule has Ivan at 18:04", "`18:04`" in lines[1] and "Иван Васильевич" in lines[1], lines[1])
check("schedule ends 00:00 final", lines[-1].startswith("`00:00`") and "финал" in lines[-1], lines[-1])

payload = ca.marathon_payload()
check("payload playing", payload["playing"] is True)
check("payload start", payload["start_at"] == start)
check("payload items copy", len(payload["items"]) == 5 and payload["items"][0] is not ca.MOVIES[0])
check("payload custom start", ca.marathon_payload(123456)["start_at"] == 123456)

# ── Статус эфира ─────────────────────────────────────────────────────────────

check("status none", "ничего не идёт" in ca.state_status_text(None))
check("status not playing", "ничего не идёт" in ca.state_status_text({"playing": False, "items": []}))
st = {"playing": True, "title": "T", "start_at": start, "items": [dict(m) for m in ca.MOVIES]}
check("status future", "Старт" in ca.state_status_text(st, now=start - 3600) and "1 ч" in ca.state_status_text(st, now=start - 3600))
t1 = ca.state_status_text(st, now=start + 10)
check("status first movie", "Ирония судьбы" in t1 and "Сейчас идёт" in t1, t1)
t2 = ca.state_status_text(st, now=start + ca.MOVIES[0]["duration"] + 10)
check("status second movie", "Иван Васильевич" in t2, t2)
t3 = ca.state_status_text(st, now=start + total + 10)
check("status ended", "завершён" in t3, t3)
nxt = ca.next_movie_after(st, now=start + 10)
check("next after first", "Иван Васильевич" in nxt, nxt)
check("next after second", "Один дома" in ca.next_movie_after(st, now=start + ca.MOVIES[0]["duration"] + 1))
last_start = start + total - ca.MOVIES[-1]["duration"] + 5
check("next at last empty 2", ca.next_movie_after(st, now=last_start) == "")
check("next not playing empty", ca.next_movie_after({"playing": False}, now=start) == "")

# ── Эмбеды и кнопка ──────────────────────────────────────────────────────────

emb = ca.build_marathon_embed(start, 555, "https://discord.gg/x")
check("marathon embed title", "марафон" in emb.title.lower())
text = emb.description + "\n".join(f"{f.name}\n{f.value}" for f in emb.fields)
check("embed has schedule", "15:00" in text and "Карнавальная ночь" in text)
check("embed has voice mention", "<#555>" in text)
check("embed size ok", len(emb) <= 6000, str(len(emb)))

af = ca.build_afisha_embed(st, "https://discord.gg/x")
af_text = af.description + "\n".join(f"{f.name}\n{f.value}" for f in af.fields)
check("afisha embed has schedule", "Расписание" in af_text and "Ирония" in af_text)
check("afisha idle", "ничего не идёт" in ca.build_afisha_embed(None).description)

view = ca.build_link_view("https://discord.gg/x")
check("link view button", view is not None and len(view.children) == 1 and view.children[0].url == "https://discord.gg/x")
check("link view empty", ca.build_link_view("") is None)

# ── Секрет из файла ──────────────────────────────────────────────────────────

ca.SECRET_FILE = os.path.join(storage.DATA_DIR, "cinema_worker_secret.txt")
os.environ.pop("CINEMA_WORKER_SECRET", None)
with open(ca.SECRET_FILE, "w", encoding="utf-8") as f:
    f.write("  test-secret-123 \n")
check("secret from file", ca.worker_secret() == "test-secret-123", ca.worker_secret())
os.environ["CINEMA_WORKER_SECRET"] = "env-secret"
check("secret env wins", ca.worker_secret() == "env-secret")
os.environ.pop("CINEMA_WORKER_SECRET", None)
os.remove(ca.SECRET_FILE)
check("secret missing empty", ca.worker_secret() == "")

check("app id default", ca.activity_app_id() == 1574088452377415701)
check("worker url default", ca.worker_url() == "https://nightcat-cinema.tomoethespirit.workers.dev")

storage.save("cinema.json", {"guilds": {"123": {"voice_channel_id": 777, "text_channel_id": 888}}})
check("channels from cinema.json", ca._cinema_channels(123) == (777, 888))
check("channels missing", ca._cinema_channels(999) == (0, 0))

# ── Исходник ─────────────────────────────────────────────────────────────────

src = open(r"C:\Users\tomoe\Downloads\bot-rooms\cogs\cinema_activity.py", encoding="utf-8").read()
check("no CJK", len(re.findall(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]", src)) == 0)
check("no ffmpeg", "ffmpeg" not in src.lower())
check("uses embedded_application", "discord.InviteTarget.embedded_application" in src)
check("uses activity_app_id", "target_application_id=activity_app_id()" in src)


async def load_cog():
    import discord
    from discord.ext import commands

    bt = commands.Bot(command_prefix="!", intents=discord.Intents.default())
    await bt.load_extension("cogs.cinema_activity")
    return bt


bt = asyncio.run(load_cog())
names = {c.name for c in bt.tree.get_commands()}
check("commands registered", {"афиша", "киноссылка", "марафон", "киностоп"} <= names, str(sorted(names)))
check("setup callable", callable(ca.setup))

bot_src = open(r"C:\Users\tomoe\Downloads\bot-rooms\bot.py", encoding="utf-8").read()
check("bot loads cinema_activity", 'load_extension("cogs.cinema_activity")' in bot_src)

print(f"\nПровалов: {len(fails)}")
if fails:
    print("Провалено: " + ", ".join(fails))
sys.exit(1 if fails else 0)
