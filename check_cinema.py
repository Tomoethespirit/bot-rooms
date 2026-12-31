# -*- coding: utf-8 -*-
"""Проверка кинотеатра bot-rooms без Discord: очередь, сбор, запуск, панель."""

import asyncio
import os
import re
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

TMP = tempfile.mkdtemp(prefix="cinema_check_")
sys.path.insert(0, r"C:\Users\tomoe\Downloads\bot-rooms")

import storage

storage.DATA_DIR = os.path.join(TMP, "data")

from cogs import cinema as cc

fails = []


def check(name, cond, extra=""):
    print(("OK   " if cond else "FAIL ") + name + (f"  {extra}" if extra else ""))
    if not cond:
        fails.append(name)


class FakePerms:
    def __init__(self, admin=False, manage_channels=False):
        self.administrator = admin
        self.manage_channels = manage_channels


class FakeMember:
    def __init__(self, uid, admin=False, manage_channels=False):
        self.id = uid
        self.guild_permissions = FakePerms(admin, manage_channels)


# ── Ссылки и названия ────────────────────────────────────────────────────────

check("url https kept", cc.clean_url(" https://youtu.be/abc ") == "https://youtu.be/abc")
check("url http kept", cc.clean_url("http://example.com/film") == "http://example.com/film")
check("url auto https", cc.clean_url("youtube.com/watch?v=1") == "https://youtube.com/watch?v=1")
check("url port kept", cc.clean_url("example.com:8080/film") == "https://example.com:8080/film")
check("url javascript blocked", cc.clean_url("javascript:alert(1)") == "")
check("url ftp blocked", cc.clean_url("ftp://example.com/film") == "")
check("url spaces blocked", cc.clean_url("https://example.com/a b") == "")
check("title spaces collapsed", cc.clean_title("  Один   дома  ") == "Один дома")
check("title trimmed", len(cc.clean_title("я" * 500)) == cc.MAX_TITLE)

# ── Очередь ──────────────────────────────────────────────────────────────────

st = cc._state(777)
check("fresh queue empty", st["queue"] == [] and st["current"] is None and st["going"] == [])

ok, msg, item = cc.add_movie(st, "Один дома", "https://example.com/1", 10, "Вася")
check("add ok", ok and item and item["id"] == 1, msg)
check("add stores title", item["title"] == "Один дома" and item["url"] == "https://example.com/1")
check("add stores author", item["added_by"] == 10 and item["added_name"] == "Вася")

ok, msg, _ = cc.add_movie(st, "Дубль", "https://example.com/1", 11)
check("duplicate url blocked", not ok and "уже" in msg, msg)

ok, msg, _ = cc.add_movie(st, "", "https://example.com/2", 10)
check("empty title blocked", not ok, msg)

ok, msg, _ = cc.add_movie(st, "Плохая ссылка", "ftp://x", 10)
check("bad url blocked", not ok, msg)

# Очередь до максимума
while len(st["queue"]) < cc.MAX_QUEUE:
    i = len(st["queue"])
    ok, msg, _ = cc.add_movie(st, f"Фильм {i}", f"https://example.com/f{i}", 10)
    if not ok:
        break
check("queue reaches max", len(st["queue"]) == cc.MAX_QUEUE, str(len(st["queue"])))
ok, msg, _ = cc.add_movie(st, "Лишний", "https://example.com/last", 10)
check("queue full blocked", not ok and "полная" in msg, msg)

# ── Сбор «иду» ───────────────────────────────────────────────────────────────

st2 = cc._state(778)
check("going add", cc.toggle_going(st2, 10) is True)
check("going add second", cc.toggle_going(st2, 11) is True)
check("going remove", cc.toggle_going(st2, 10) is False)
check("going list", st2["going"] == [11], str(st2["going"]))

st_full = cc._state(779)
st_full["going"] = list(range(1, cc.MAX_GOING + 1))
check("going full blocked", cc.toggle_going(st_full, 999) is None)

# ── Запуск и завершение ──────────────────────────────────────────────────────

st3 = cc._state(780)
ok, msg, _ = cc.add_movie(st3, "Первый", "https://example.com/a", 10)
ok2, msg2, _ = cc.add_movie(st3, "Второй", "https://example.com/b", 11)
check("queue has two", ok and ok2 and len(st3["queue"]) == 2, msg + " / " + msg2)

check("start allowed when idle", cc.next_block(st3, only_if_idle=True) == "")
cur = cc.pop_next(st3, 12, "Петя")
cur["invite_url"] = "https://discord.gg/watch"
check("pop returns first", cur["title"] == "Первый" and cur["url"] == "https://example.com/a")
check("pop sets starter", cur["started_by"] == 12 and cur["started_name"] == "Петя")
check("pop leaves second", len(st3["queue"]) == 1 and st3["queue"][0]["title"] == "Второй")

check("start blocked while current", "идёт" in cc.next_block(st3, only_if_idle=True))
check("next allowed while current", cc.next_block(st3, only_if_idle=False) == "")

admin = FakeMember(99, admin=True)
manager = FakeMember(98, manage_channels=True)
starter = FakeMember(12)
stranger = FakeMember(13)

check("admin can stop", cc.can_stop(admin, cur) is True)
check("manager can stop", cc.can_stop(manager, cur) is True)
check("starter can stop", cc.can_stop(starter, cur) is True)
check("stranger cannot stop", cc.can_stop(stranger, cur) is False)

ok, msg = cc.stop_screening(st3, stranger)
check("stranger stop blocked", not ok and st3["current"] is cur, msg)

st3["going"] = [12, 13]
ok, msg = cc.stop_screening(st3, starter)
check("starter stop ok", ok and st3["current"] is None and st3["going"] == [], msg)
check("stop message has title", "Первый" in msg, msg)

ok, msg = cc.stop_screening(st3, admin)
check("stop when idle refused", not ok and "не идёт" in msg, msg)

# Следующий после завершения: очередь не пуста
check("next with queue", cc.next_block(st3, only_if_idle=True) == "")
cur2 = cc.pop_next(st3, 13, "Аня")
check("pop second", cur2["title"] == "Второй" and st3["queue"] == [])
check("empty queue blocked", "пуста" in cc.next_block(st3, only_if_idle=False))

# Очистка очереди
st3["queue"] = list(range(5))
check("clear queue count", cc.clear_queue(st3) == 5 and st3["queue"] == [])

# ── Персистентность ──────────────────────────────────────────────────────────

st4 = cc._state(781)
cc.add_movie(st4, "Хранимый", "https://example.com/save", 7, "Ира")
cc.toggle_going(st4, 7)
st4["voice_channel_id"] = 555
cc._save_state(781, st4)

st4b = cc._state(781)
check("persist queue", len(st4b["queue"]) == 1 and st4b["queue"][0]["title"] == "Хранимый")
check("persist going", st4b["going"] == [7], str(st4b["going"]))
check("persist voice", st4b["voice_channel_id"] == 555)

# ── Эмбед панели ─────────────────────────────────────────────────────────────

st5 = cc._state(782)
st5["voice_channel_id"] = 555
emb_idle = cc.build_embed(782, st5)
check("idle embed title", "Кинотеатр" in emb_idle.title, emb_idle.title)
check("idle embed has hall", "<#555>" in emb_idle.description, emb_idle.description)
fields = {f.name: f.value for f in emb_idle.fields}
check("idle embed queue empty", "Очередь" in fields and "пусто" in fields["Очередь"])
check("idle embed going empty", "Сбор" in fields and "никого" in fields["Сбор"])

cc.add_movie(st5, "Один дома", "https://example.com/home", 42, "Маша")
cc.toggle_going(st5, 42)
cc.toggle_going(st5, 43)
cur5 = cc.pop_next(st5, 42, "Маша")
cur5["invite_url"] = "https://discord.gg/watch"
emb_active = cc.build_embed(782, st5)
check("active embed title", "Один дома" in emb_active.title, emb_active.title)
check("active embed open link", "https://example.com/home" in emb_active.description)
check("active embed watch link", "https://discord.gg/watch" in emb_active.description)
fields2 = {f.name: f.value for f in emb_active.fields}
check("active embed queue empty after pop", "пусто" in fields2["Очередь"], fields2["Очередь"])
check("active embed going mentions", "<@42>" in fields2["Сбор"] and "<@43>" in fields2["Сбор"], fields2["Сбор"])
check("embed footer build", cc.BUILD in emb_active.footer.text, emb_active.footer.text)

# Длинная очередь не ломает лимит поля 1024
st6 = cc._state(783)
for i in range(cc.MAX_QUEUE):
    cc.add_movie(st6, f"Очень длинный фильм номер {i}", f"https://example.com/long/{i}", 1)
emb6 = cc.build_embed(783, st6)
for f in emb6.fields:
    check(f"embed field {f.name} fits", len(f.value) <= 1024, str(len(f.value)))

# ── View: кнопки и id ────────────────────────────────────────────────────────

view = cc.CinemaPanel()
ids = [b.custom_id for b in view.children]
check("view has 8 buttons", len(view.children) == 8, str(len(view.children)))
for cid in (
    "cinema_going",
    "cinema_add",
    "cinema_link",
    "cinema_start",
    "cinema_next",
    "cinema_pause",
    "cinema_stop",
    "cinema_clear",
):
    check(f"button {cid}", cid in ids)
labels = {b.custom_id: b.label for b in view.children}
check("label going", "Иду" in labels["cinema_going"], labels["cinema_going"])
check("label add", "Предложить фильм" in labels["cinema_add"], labels["cinema_add"])
check("label link", "Ссылка" in labels["cinema_link"], labels["cinema_link"])
check("label start", "Запустить" in labels["cinema_start"], labels["cinema_start"])
check("label next", "Дальше" in labels["cinema_next"], labels["cinema_next"])
check("label stop", "Завершить" in labels["cinema_stop"], labels["cinema_stop"])
check("label clear", "Очистить" in labels["cinema_clear"], labels["cinema_clear"])
check("label pause", "Отрваться" in labels["cinema_pause"], labels["cinema_pause"])

check("watch together app id", cc.WATCH_TOGETHER_APP_ID == 880218394199220334)
check("modal exists", callable(cc.CinemaAddModal))

# ── Ког и команды ────────────────────────────────────────────────────────────

src = open(r"C:\Users\tomoe\Downloads\bot-rooms\cogs\cinema.py", encoding="utf-8").read()
check("no CJK", len(re.findall(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]", src)) == 0)
check("cinema setup command", 'name="setup_cinema"' in src)
check("cinema add command", 'name="cinema_add"' in src)
check("actual watch invite", "target_type=discord.InviteTarget.embedded_application" in src)
check("actual watch app id const", "target_application_id=WATCH_TOGETHER_APP_ID" in src)
check("no fake video streaming", "ffmpeg" not in src.lower())


async def load_cog():
    import discord
    from discord.ext import commands

    bt = commands.Bot(command_prefix="!", intents=discord.Intents.default())
    await bt.load_extension("cogs.cinema")
    return bt


bt = asyncio.run(load_cog())
names = {c.name for c in bt.tree.get_commands()}
check("commands registered", {"setup_cinema", "cinema", "cinema_add"} <= names, str(sorted(names)))
check("setup callable", callable(cc.setup))

# bot.py загружает ког
bot_src = open(r"C:\Users\tomoe\Downloads\bot-rooms\bot.py", encoding="utf-8").read()
check("bot loads cinema", 'load_extension("cogs.cinema")' in bot_src)

print(f"\nВсего провалов: {len(fails)}")
if fails:
    print("Провалились: " + ", ".join(fails))
sys.exit(1 if fails else 0)
