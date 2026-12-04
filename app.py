import os, math, json, hmac, hashlib, random, re, asyncio, urllib.parse, uuid
from pathlib import Path
from contextlib import asynccontextmanager
import httpx
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from aiogram import Bot, Dispatcher
from aiogram.filters import CommandStart
from aiogram.types import WebAppInfo, InlineKeyboardMarkup, InlineKeyboardButton

TOKEN, KEY, URL = os.environ["BOT_TOKEN"], os.environ["OPENROUTER_KEY"], os.environ["WEBAPP_URL"]
MODELS = [m.strip() for m in os.getenv("MODEL", "deepseek/deepseek-chat-v3-0324:free,deepseek/deepseek-r1-0528:free,meta-llama/llama-3.3-70b-instruct:free").split(",") if m.strip()]
ALLOWED = set(filter(None, os.getenv("ALLOWED_IDS", "").split(",")))
LOCKS = __import__("collections").defaultdict(asyncio.Lock)
ARCH_SK = {"Воин": ["Рукопашный бой", "Владение оружием", "Стойкость"], "Плут": ["Скрытность", "Обращение с ножом", "Обман"], "Маг": ["Магия огня", "Щит маны", "Чтение рун"]}
WORLDS = {w["id"]: w for w in json.load(open("worlds.json", encoding="utf-8"))}
ARCH = {"Воин": dict(Сила=40, Ловкость=25, Выносливость=40, Интеллект=15, Харизма=20),
        "Плут": dict(Сила=20, Ловкость=40, Выносливость=25, Интеллект=25, Харизма=30),
        "Маг": dict(Сила=15, Ловкость=20, Выносливость=25, Интеллект=45, Харизма=25)}
DB = Path(os.getenv("DATA_DIR", "data")); DB.mkdir(parents=True, exist_ok=True)
def W(s): return s.get("wd") or WORLDS[s["world"]]
def mine(u):
    p = DB / f"w_{u}.json"; return json.loads(p.read_text("utf-8")) if p.exists() else []
def find(u, wid):
    for w in [*WORLDS.values(), *mine(u)]:
        if w["id"] == wid: return w
    raise HTTPException(404)
def load(u):
    p = DB / f"{u}.json"; return json.loads(p.read_text("utf-8")) if p.exists() else {}
def save(u, d): (DB / f"{u}.json").write_text(json.dumps(d, ensure_ascii=False), "utf-8")

def auth(init):
    d = dict(urllib.parse.parse_qsl(init)); h = d.pop("hash", "")
    chk = "\n".join(f"{k}={v}" for k, v in sorted(d.items()))
    sec = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(hmac.new(sec, chk.encode(), hashlib.sha256).hexdigest(), h):
        raise HTTPException(401)
    uid = str(json.loads(d["user"])["id"])
    if ALLOWED and uid not in ALLOWED: raise HTTPException(403)
    return uid

def clock(m, w):  # календарь: 12 месяцев по 30 дней, старт 1 марта
    d, t = divmod(m, 1440); y, r = divmod(d + 60, 360); mo, dd = divmod(r, 30)
    return f"{w['year'] + y} {w['era']}, {dd + 1}-й день {mo + 1}-го месяца, {t // 60:02}:{t % 60:02}"

def fix(s):
    w = W(s)
    s.setdefault("loc", w["locs"][0]["n"]); s.setdefault("seen", [s["loc"]]); s.setdefault("summary", "")
    s.setdefault("facts", []); s.setdefault("cut", 0); s["hero"].setdefault("skills", []); s.setdefault("stor", {}); s.setdefault("npcs", {})
    s.setdefault("rep", {f["n"]: 0 for f in w["facs"]})
    s.setdefault("quests", [dict(title=w["quest"]["title"], desc=w["quest"]["desc"], st="active")])

def view(s):
    fix(s); w = W(s)
    return {"hero": s["hero"], "time": clock(s["min"], w), "title": w["title"], "loc": s["loc"], "seen": s["seen"],
            "quests": s["quests"], "rep": s["rep"], "summary": s["summary"], "facts": s["facts"],
            "stor": s["stor"], "npcs": s["npcs"], "w": {"locs": w["locs"], "facs": w["facs"]}, "log": s["log"][-60:]}

def sysprompt(s):
    fix(s); w, h = W(s), s["hero"]
    act = "; ".join(q["title"] for q in s["quests"] if q["st"] == "active") or "нет"
    return f"""Ты гейм-мастер текстовой RPG на русском. Мир: {w['title']} ({w['genre']}). {w['desc']}
Правила мира: {w['rules']} Стиль: {w['gm']}
Время сейчас: {clock(s['min'], w)}. Оцени minutes честно (разговор 5-10, дорога часы).
Герой: {h['name']}, ур.{h['level']}, HP {h['hp']}/{h['maxhp']}, мана {h['mana']}/{h['maxmana']}, {w['gold']}: {h['gold']}, статы {h['stats']}, вещи {h['items']}, навыки {h['skills']}.
Локации мира: {', '.join(l['n'] for l in w['locs'])}. Герой сейчас: {s['loc']}. Дорога между несвязанными локациями занимает дни.
Фракции: {', '.join(f['n'] for f in w['facs'])}. Отношения (-100..100): {s['rep']}.
Активные квесты: {act}.
Склады героя (оставленные вещи по локациям): { {k: v for k, v in s['stor'].items() if v} }.
Известные персонажи (отношение -100..100): {'; '.join(f"{k} ({e['rel']}): {e['note']}" for k, e in sorted(s['npcs'].items(), key=lambda x: -x[1].get('t', 0))[:10]) or 'нет'}.
Память о прошлом: {s['summary'] or 'пока ничего'}. Важные факты: {s['facts'][-15:]}
Не решай за героя. Мир живой, NPC имеют свои цели. Очевидное действие выполняется без проверки. Если исход реально неопределён, верни ТОЛЬКО JSON {{"check":{{"stat":"Сила|Ловкость|Выносливость|Интеллект|Харизма","dc":6|9|12|15|18|22}}}}. Кубик бросит система.
Иначе верни ТОЛЬКО JSON: {{"text":"2-4 абзаца","hp":0,"mana":0,"gold":0,"xp":0,"minutes":5,"items_add":[],"items_del":[],"skills_add":[],"location":null,"quest_add":[{{"title":"","desc":""}}],"quest_done":["название"],"quest_fail":[],"rep":{{"Фракция":5}},"facts":["короткий важный факт"],"npc":[{{"name":"","d":"кто это","rel":0,"note":"что помнит о герое"}}]}}. npc: только именованные персонажи, с которыми герой взаимодействовал, rel это изменение отношения к герою. Числа это изменения. skills_add: только если герой действительно чему-то научился. location: только если герой пришёл в другую локацию из списка. Квесты и факты добавляй редко и по делу. Сексуальные сцены не описывай, затемняй."""

async def raw(msgs):
    async with httpx.AsyncClient(timeout=120) as c:
        for mdl in MODELS:
            for _ in range(2):
                try:
                    r = await c.post("https://openrouter.ai/api/v1/chat/completions",
                                     headers={"Authorization": f"Bearer {KEY}"}, json={"model": mdl, "messages": msgs})
                    t = r.json()["choices"][0]["message"]["content"]
                    if t: return t
                except Exception: await asyncio.sleep(1.5)
    return ""

async def llm(msgs):
    t = await raw(msgs)
    if not t: return {"text": "Мастер задумался и не ответил (лимит модели?). Повтори ход."}
    m = re.search(r"\{.*\}", t, re.S)
    try: return json.loads(m.group(0), strict=False)
    except Exception: return {"text": t}

async def compact(s):
    if len(s["log"]) - s["cut"] > 24:
        old = "\n".join(f"{m['role']}: {m['content']}" for m in s["log"][s["cut"]:-10])
        t = await raw([{"role": "user", "content": f"Прежняя сводка: {s['summary']}\nНовые события:\n{old}\nСожми в сводку до 150 слов: кто, где, что случилось, обещания, враги."}])
        if t: s["summary"] = t.strip(); s["cut"] = len(s["log"]) - 10

def num(r, k):
    try: return int(r.get(k) or 0)
    except Exception: return 0

def apply(s, r):
    fix(s); h, w = s["hero"], W(s)
    h["hp"] = max(0, min(h["maxhp"], h["hp"] + num(r, "hp")))
    h["mana"] = max(0, min(h["maxmana"], h["mana"] + num(r, "mana")))
    h["gold"] = max(0, h["gold"] + num(r, "gold")); h["xp"] += max(0, num(r, "xp"))
    loc = r.get("location")
    if loc in [l["n"] for l in w["locs"]]:
        s["loc"] = loc
        if loc not in s["seen"]: s["seen"].append(loc)
    have = [q["title"] for q in s["quests"]]
    for q in r.get("quest_add") or []:
        if isinstance(q, dict) and q.get("title") and q["title"] not in have:
            s["quests"].append(dict(title=str(q["title"])[:60], desc=str(q.get("desc", ""))[:200], st="active"))
    for key, st in (("quest_done", "done"), ("quest_fail", "failed")):
        for t in r.get(key) or []:
            for q in s["quests"]:
                if q["title"] == t and q["st"] == "active":
                    q["st"] = st; h["xp"] += 50 if st == "done" else 0
    for f, dv in (r.get("rep") or {}).items() if isinstance(r.get("rep"), dict) else []:
        if f in s["rep"]:
            try: s["rep"][f] = max(-100, min(100, s["rep"][f] + int(dv)))
            except Exception: pass
    for f in r.get("facts") or []:
        if str(f) not in s["facts"]: s["facts"].append(str(f)[:160])
    s["facts"] = s["facts"][-40:]
    for n in r.get("npc") or []:
        if isinstance(n, dict) and n.get("name"):
            e = s["npcs"].setdefault(str(n["name"])[:40], dict(d="", rel=0, note=""))
            if n.get("d") and not e["d"]: e["d"] = str(n["d"])[:140]
            if n.get("note"): e["note"] = str(n["note"])[:160]
            try: e["rel"] = max(-100, min(100, e["rel"] + int(n.get("rel") or 0)))
            except Exception: pass
            e["t"] = s["min"]
    while len(s["npcs"]) > 40: s["npcs"].pop(min(s["npcs"], key=lambda k: s["npcs"][k].get("t", 0)))
    while h["xp"] >= h["level"] * 150 - 100 and h["level"] < 100: h["level"] += 1; h["points"] += 2
    for i in r.get("items_add") or []:
        if str(i) not in h["items"]: h["items"].append(str(i))
    h["items"] = [i for i in h["items"] if i not in (r.get("items_del") or [])]
    for k in r.get("skills_add") or []:
        if str(k)[:40] not in h["skills"] and len(h["skills"]) < 20: h["skills"].append(str(k)[:40])
    s["min"] += max(1, num(r, "minutes") or 5)

bot, dp = Bot(TOKEN), Dispatcher()
@dp.message(CommandStart())
async def start(m):
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="📜 Открыть Свиток", web_app=WebAppInfo(url=URL))]])
    await m.answer("Свиток: текстовые RPG с ИИ-мастером. Бесплатно, без лимитов на ходы.", reply_markup=kb)

@asynccontextmanager
async def life(a):
    t = asyncio.create_task(dp.start_polling(bot)); yield; t.cancel()
app = FastAPI(lifespan=life)

@app.get("/health")
def health(): return {"ok": 1}

@app.post("/api/session/del")
def delsess(b: dict, x_init: str = Header()):
    u = auth(x_init); d = load(u); d.pop(b.get("sid"), None); save(u, d); return {"ok": 1}

@app.get("/api/worlds")
def worlds(): return list(WORLDS.values())

@app.get("/api/sessions")
def sessions(x_init: str = Header()):
    d = load(auth(x_init))
    return [{"id": k, "world": W(v)["title"], "hero": v["hero"]["name"], "last": (v["log"] or [{"content": ""}])[-1]["content"][:90]} for k, v in d.items()]

@app.post("/api/start")
def new(b: dict, x_init: str = Header()):
    u = auth(x_init); d = load(u); w = find(u, b["world"])
    st = ARCH[b["arch"]]
    h = dict(name=str(b.get("name") or "Странник")[:30], stats=st, level=1, xp=0, points=0, gold=15, items=["нож", "фляга", "паёк"], skills=list(ARCH_SK[b["arch"]]),
             maxhp=st["Выносливость"] * 5, hp=st["Выносливость"] * 5, maxmana=st["Интеллект"] * 10, mana=st["Интеллект"] * 10)
    sid = uuid.uuid4().hex[:8]
    d[sid] = dict(world=w["id"], hero=h, min=0, log=[{"role": "assistant", "content": w["scene"]}])
    if w["id"].startswith("u_"): d[sid]["wd"] = w
    fix(d[sid]); save(u, d)
    return {"sid": sid}

def lines(t, n):
    out = []
    for ln in str(t or "").splitlines():
        a, _, d = ln.partition("|"); a = a.strip()[:40]
        if a: out.append((a, d.strip()[:140]))
    return out[:n]

@app.get("/api/myworlds")
def myworlds(x_init: str = Header()): return mine(auth(x_init))

@app.post("/api/world")
def mkworld(b: dict, x_init: str = Header()):
    u = auth(x_init); L = lines(b.get("locs"), 8); F = lines(b.get("facs"), 6); lst = mine(u)
    if not str(b.get("title") or "").strip() or len(L) < 2: raise HTTPException(400, "Нужны название и минимум 2 локации (по одной в строке)")
    if len(lst) >= 20: raise HTTPException(400, "Не больше 20 своих миров")
    q = lines(b.get("quest"), 1) or [("Начало пути", "Осмотреться и найти первую цель.")]
    k = len(L) - 1; locs = []
    for i, (n, d) in enumerate(L):
        x, y = (50, 50) if i == 0 else (round(50 + 38 * math.cos(2 * math.pi * (i - 1) / k)), round(50 + 38 * math.sin(2 * math.pi * (i - 1) / k)))
        locs.append(dict(n=n, x=x, y=y, d=d, to=[L[0][0]] if i else [m[0] for m in L[1:]]))
    g = lambda key, n, dflt="": (str(b.get(key) or "").strip()[:n] or dflt)
    w = dict(id="u_" + uuid.uuid4().hex[:6], title=g("title", 60), genre=g("genre", 30, "Свой мир"), tagline=g("tagline", 120),
             year=1, era="", desc=g("desc", 800), rules=g("rules", 1200), gm=g("gm", 200, "Нейтральный рассказчик"),
             scene=g("scene", 600, f"История начинается: {L[0][0]}."), gold=g("gold", 20, "монет"), locs=locs,
             facs=[dict(n=a, d=c) for a, c in F], quest=dict(title=q[0][0], desc=q[0][1]))
    lst.append(w); (DB / f"w_{u}.json").write_text(json.dumps(lst, ensure_ascii=False), "utf-8"); return w

@app.post("/api/world/del")
def delworld(b: dict, x_init: str = Header()):
    u = auth(x_init); (DB / f"w_{u}.json").write_text(json.dumps([w for w in mine(u) if w["id"] != b.get("id")], ensure_ascii=False), "utf-8"); return {"ok": 1}

@app.post("/api/stash")
def stash(b: dict, x_init: str = Header()):
    u = auth(x_init); d = load(u); s = d[b["sid"]]; fix(s); h = s["hero"]; st = s["stor"].setdefault(s["loc"], []); it = b.get("item")
    src, dst = (h["items"], st) if b.get("op") == "put" else (st, h["items"])
    if it not in src or (dst is st and len(st) >= 20): raise HTTPException(400, "Нельзя")
    src.remove(it); dst.append(it); save(u, d); return view(s)

@app.get("/api/session/{sid}")
def get(sid: str, x_init: str = Header()):
    return view(load(auth(x_init))[sid])

@app.post("/api/spend")
def spend(b: dict, x_init: str = Header()):
    u = auth(x_init); d = load(u); s = d[b["sid"]]; h = s["hero"]
    if h["points"] < 1 or b.get("stat") not in h["stats"] or h["stats"][b["stat"]] >= 100: raise HTTPException(400)
    h["stats"][b["stat"]] += 1; h["points"] -= 1
    h["maxhp"] = h["stats"]["Выносливость"] * 5; h["maxmana"] = h["stats"]["Интеллект"] * 10
    save(u, d); return view(s)

@app.post("/api/turn")
async def turn(b: dict, x_init: str = Header()):
    u = auth(x_init)
    async with LOCKS[u]: return await _turn(b, u)

async def _turn(b, u):
    d = load(u); s = d[b["sid"]]; fix(s); h = s["hero"]
    if h["hp"] <= 0: raise HTTPException(400, "Герой погиб. Начни новую игру.")
    s["log"].append({"role": "user", "content": b["text"][:1500]})
    msgs = [{"role": "system", "content": sysprompt(s)}] + s["log"][max(s["cut"], len(s["log"]) - 16):]
    r = await llm(msgs); roll = None
    if r.get("check"):
        c = r["check"]; n = random.randint(1, 20); mod = h["stats"].get(c.get("stat"), 20) // 10
        dc = num(c, "dc") or 12; ok = n == 20 or (n != 1 and n + mod >= dc)
        roll = dict(stat=c.get("stat"), d20=n, mod=mod, dc=dc, ok=ok)
        msgs.append({"role": "user", "content": f"[СИСТЕМА] Бросок: {roll}. Опиши результат ({'крит. успех' if n == 20 else 'крит. провал' if n == 1 else 'успех' if ok else 'провал'}). Новую проверку не запрашивай."})
        r = await llm(msgs)
    apply(s, r); text = r.get("text") or "..."
    s["log"].append({"role": "assistant", "content": text})
    await compact(s); save(u, d)
    return {**view(s), "text": text, "roll": roll, "dead": h["hp"] <= 0}

@app.get("/")
def index(): return FileResponse("index.html")
