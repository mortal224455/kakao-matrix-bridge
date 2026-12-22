"""알림 중계기 + 웹 관리 화면.
Gotify 알림을 Matrix 방(카톡 포털 방)으로 전달하고, 설정은 웹 UI(포트 8090)에서 관리합니다.

추가 기능
- Gotify 앱별로 다른 카톡방(포털 방)으로 보내기  (/routing 화면 또는 /api/routing)
- 중복 알림 제거, 방별 분당 전송 한도, 중요 알림 반복 전송  (기본값은 모두 꺼짐 = 기존 동작과 동일)
"""
import asyncio, base64, copy, hmac, json, logging, os, time, uuid
from collections import deque
from pathlib import Path
from urllib.parse import quote

import aiohttp
from aiohttp import web

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("relay")

SETTINGS_PATH = Path(os.environ.get("SETTINGS_PATH", "/config/settings.json"))
ADMIN_PW = os.environ.get("RELAY_ADMIN_PASSWORD", "")
UI_HTML = Path(__file__).with_name("ui.html")
MASK = "********"
SCHEMA = {
    "matrix": {"homeserver": str, "token": str, "room_id": str, "msgtype": str},
    "gotify": {"enabled": bool, "url": str, "client_token": str, "min_priority": int},
}
SECRET = {("matrix", "token"), ("gotify", "client_token")}

# 우선순위 규칙의 허용 범위 (최소, 최대). 반복 전송은 카카오 계정 제재 위험을 줄이려고 보수적으로 제한합니다.
RULE_LIMITS = {
    "dedupe_seconds": (0, 86400),       # 0 = 끔
    "rate_per_min": (0, 600),           # 방별 분당 최대 전송 수, 0 = 제한 없음
    "urgent_priority": (0, 10),         # 이 값 이상이면 '중요 알림'
    "urgent_repeat": (1, 5),            # 중요 알림 총 전송 횟수 (1 = 반복 없음)
    "urgent_repeat_interval": (60, 3600),  # 반복 간격(초)
}


EMOJI_MAX_RULES = 20
EMOJI_MAX_LEN = 8   # 이모티콘 하나는 여러 코드 포인트일 수 있어서 글자 수로 넉넉히 제한합니다


def parse_emoji(body, current):
    """우선순위 범위별 이모티콘 설정을 검증합니다. 잘못된 값이면 ValueError."""
    out = {"enabled": bool(body.get("enabled", current.get("enabled", False))), "rules": current.get("rules", [])}
    if "rules" in body:
        items = body["rules"]
        if not isinstance(items, list):
            raise ValueError("이모티콘 규칙은 목록이어야 합니다")
        if len(items) > EMOJI_MAX_RULES:
            raise ValueError(f"이모티콘 규칙은 최대 {EMOJI_MAX_RULES}개입니다")
        rules = []
        for r in items:
            if not isinstance(r, dict):
                raise ValueError("각 이모티콘 규칙은 객체여야 합니다")
            em = str(r.get("emoji") or "").strip()
            lo_raw, hi_raw = r.get("min"), r.get("max")
            if not em and lo_raw in (None, "") and hi_raw in (None, ""):
                continue  # 빈 줄은 무시
            if not em:
                raise ValueError("이모티콘을 입력해 주세요")
            if len(em) > EMOJI_MAX_LEN or any(ord(c) < 32 or ord(c) == 127 for c in em) or "\n" in em:
                raise ValueError("이모티콘은 줄바꿈 없이 짧게 입력해 주세요")
            try:
                lo, hi = int(lo_raw), int(hi_raw)
            except (TypeError, ValueError):
                raise ValueError("우선순위 범위는 0~10 사이 숫자여야 합니다")
            if not (0 <= lo <= 10 and 0 <= hi <= 10):
                raise ValueError("우선순위 범위는 0~10 사이 숫자여야 합니다")
            if lo > hi:
                raise ValueError(f"우선순위 범위가 거꾸로입니다 ({lo}~{hi})")
            rules.append({"min": lo, "max": hi, "emoji": em})
        out["rules"] = rules
    return out


def emoji_for(priority):
    """우선순위에 맞는 이모티콘 접두어('🚨 ')를 돌려줍니다. 꺼져 있거나 맞는 규칙이 없으면 빈 문자열."""
    cfg = R.cfg["emoji"]
    if not cfg.get("enabled"):
        return ""
    for r in cfg.get("rules", []):
        try:
            if r["min"] <= priority <= r["max"]:
                return str(r["emoji"]) + " "
        except (KeyError, TypeError):  # 설정 파일을 손으로 고쳐서 형식이 깨진 경우
            continue
    return ""


def env_defaults():
    e = os.environ.get
    return {
        "matrix": {"homeserver": e("MATRIX_HOMESERVER", "http://synapse:8008"), "token": e("MATRIX_ACCESS_TOKEN", ""),
                   "room_id": e("MATRIX_ROOM_ID", ""), "msgtype": e("MATRIX_MSGTYPE", "m.text")},
        "gotify": {"enabled": bool(e("GOTIFY_URL") and e("GOTIFY_CLIENT_TOKEN")), "url": e("GOTIFY_URL", ""),
                   "client_token": e("GOTIFY_CLIENT_TOKEN", ""), "min_priority": int(e("GOTIFY_MIN_PRIORITY", "0") or 0)},
        "routing": {"gotify_routes": []},
        "rules": {"dedupe_seconds": 0, "rate_per_min": 0, "urgent_priority": 8,
                  "urgent_repeat": 1, "urgent_repeat_interval": 120},
        # 우선순위 범위별 이모티콘. 범위가 겹치면 위에 있는 규칙이 우선합니다.
        "emoji": {"enabled": False, "rules": []},
    }


class Relay:
    def __init__(self):
        self.cfg = env_defaults()
        if SETTINGS_PATH.exists():
            try:
                saved = json.loads(SETTINGS_PATH.read_text())
                if not isinstance(saved, dict):
                    raise ValueError("루트 설정이 객체가 아닙니다")
                for sec in self.cfg:
                    if isinstance(saved.get(sec), dict):
                        self.cfg[sec].update(saved[sec])
            except (json.JSONDecodeError, OSError, ValueError) as e:
                log.error("설정 파일을 읽지 못했습니다. 환경변수 기본값을 사용합니다: %s", e)
                self.save()
        else:
            self.save()
        self.log = deque(maxlen=100)
        self.status = {"gotify": "꺼짐"}
        self.tasks = {}
        self.session = None
        # 전송 규칙용 상태
        self.recent = {}          # (방, 내용) -> 마지막 전송 시각 (중복 제거)
        self.sent_times = {}      # 방 -> 최근 1분간 전송 시각들 (전송 한도)
        self.suppressed = {}      # 방 -> 한도 초과로 생략된 건수
        self.summary_tasks = {}   # 방 -> 생략 요약 전송 예약 작업
        self.bg = set()           # 반복 전송 등 백그라운드 작업 보관
        self.gotify_apps = {}     # Gotify 앱 id -> 이름
        self.gotify_apps_at = 0.0

    def save(self):
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = SETTINGS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.cfg, ensure_ascii=False, indent=2))
        os.replace(tmp, SETTINGS_PATH)
        os.chmod(SETTINGS_PATH, 0o600)

    def record(self, source, text, ok, err=""):
        self.log.append({"t": time.strftime("%m-%d %H:%M:%S"), "source": source, "text": text[:200], "ok": ok, "err": err})

    def masked(self):
        c = copy.deepcopy(self.cfg)
        for sec, k in SECRET:
            if c[sec][k]:
                c[sec][k] = MASK
        return c

    def merge(self, body):
        if not isinstance(body, dict):
            raise ValueError("요청 본문이 JSON 객체가 아닙니다")
        for sec, keys in SCHEMA.items():
            for k, typ in keys.items():
                if k not in (body.get(sec) or {}):
                    continue
                v = body[sec][k]
                if (sec, k) in SECRET and v in (None, MASK):
                    continue
                v = bool(v) if typ is bool else int(v or 0) if typ is int else str(v or "").strip()
                if (sec, k) == ("matrix", "msgtype") and v not in ("m.text", "m.notice"):
                    v = "m.text"
                if (sec, k) == ("gotify", "min_priority"):
                    v = max(0, min(10, v))
                self.cfg[sec][k] = v

    def apply_routing(self, body):
        """앱별 방 지정(routing)과 전송 규칙(rules)을 검증해서 반영합니다."""
        if not isinstance(body, dict):
            raise ValueError("요청 본문이 JSON 객체가 아닙니다")
        routing = body.get("routing")
        if isinstance(routing, dict) and "gotify_routes" in routing:
            items = routing["gotify_routes"]
            if not isinstance(items, list):
                raise ValueError("gotify_routes 는 목록이어야 합니다")
            routes = []
            for r in items[:50]:
                if not isinstance(r, dict):
                    raise ValueError("각 규칙은 객체여야 합니다")
                app, room = str(r.get("app") or "").strip(), str(r.get("room_id") or "").strip()
                if not app and not room:
                    continue
                if not app or not room.startswith("!"):
                    raise ValueError("각 규칙에는 앱 이름(또는 ID)과 방이 필요합니다")
                mp = r.get("min_priority")
                mp = None if mp in (None, "") else max(0, min(10, int(mp)))
                routes.append({"app": app, "room_id": room, "min_priority": mp})
            self.cfg["routing"]["gotify_routes"] = routes
        emoji = body.get("emoji")
        if isinstance(emoji, dict):
            self.cfg["emoji"] = parse_emoji(emoji, self.cfg["emoji"])
        rules = body.get("rules")
        if isinstance(rules, dict):
            for k, (lo, hi) in RULE_LIMITS.items():
                if k in rules:
                    self.cfg["rules"][k] = max(lo, min(hi, int(rules[k] or lo)))

    def restart_sources(self):
        for t in self.tasks.values():
            t.cancel()
        self.tasks = {}
        g = self.cfg["gotify"]
        self.status = {"gotify": "꺼짐"}
        if g["enabled"] and g["url"] and g["client_token"]:
            self.status["gotify"] = "연결 중"
            self.tasks["gotify"] = asyncio.create_task(gotify_loop())


R = Relay()


async def mx(method, path, hs=None, **kw):
    m = R.cfg["matrix"]
    headers = {"Authorization": f"Bearer {m['token']}"}
    async with R.session.request(method, (hs or m["homeserver"]).rstrip("/") + path, headers=headers,
                                 timeout=aiohttp.ClientTimeout(total=15), **kw) as r:
        try:
            data = await r.json(content_type=None)
        except Exception:
            data = {}
        return r.status, data


async def send(text, source, room_id=None):
    """Matrix 방으로 한 건 전송합니다. room_id 가 없으면 기본 방을 씁니다."""
    m = R.cfg["matrix"]
    room = room_id or m["room_id"]
    if not (m["token"] and room):
        R.record(source, text, False, "Matrix 로그인 또는 방 선택이 필요합니다")
        return False
    path = f"/_matrix/client/v3/rooms/{quote(room, safe='')}/send/m.room.message/{uuid.uuid4().hex}"
    err = ""
    for i in range(5):
        try:
            st, d = await mx("PUT", path, json={"msgtype": m["msgtype"], "body": text})
        except Exception as e:
            err = str(e)
            await asyncio.sleep(2 ** i)
            continue
        if st == 429:
            await asyncio.sleep(d.get("retry_after_ms", 2000) / 1000)
        elif st >= 500:
            err = f"HTTP {st}"
            await asyncio.sleep(2 ** i)
        elif st >= 400:
            err = d.get("error", f"HTTP {st}")
            break
        else:
            R.record(source, text, True)
            return True
    R.record(source, text, False, err)
    return False


def spawn(coro):
    t = asyncio.create_task(coro)
    R.bg.add(t)
    t.add_done_callback(R.bg.discard)
    return t


async def summary_later(room):
    try:
        await asyncio.sleep(60)
    finally:
        R.summary_tasks.pop(room, None)
    n = R.suppressed.pop(room, 0)
    if n:
        await send(f"⚠️ 최근 1분간 알림 {n}건이 전송 한도로 생략되었습니다", "summary", room)


async def repeat_send(text, source, room, total, interval, prefix=""):
    for i in range(2, total + 1):
        await asyncio.sleep(interval)
        await send(f"{prefix}🔁 ({i}/{total}) {text}", source, room)


async def deliver(text, source, room_id=None, priority=0):
    """전송 규칙(중복 제거, 전송 한도, 중요 알림 반복)을 적용해서 보냅니다.
    규칙이 모두 꺼져 있으면 send() 와 똑같이 동작합니다."""
    rules = R.cfg["rules"]
    room = room_id or R.cfg["matrix"]["room_id"]
    now = time.monotonic()

    dd = rules["dedupe_seconds"]
    if dd > 0:
        for k, ts in list(R.recent.items()):
            if now - ts >= dd:
                del R.recent[k]
        if (room, text) in R.recent:
            R.record(source, text, True, "중복 알림이라 생략")
            return True
        R.recent[(room, text)] = now

    urgent = priority >= rules["urgent_priority"]
    limit = rules["rate_per_min"]
    if limit > 0 and not urgent:
        dq = R.sent_times.setdefault(room, deque())
        while dq and now - dq[0] > 60:
            dq.popleft()
        if len(dq) >= limit:
            R.suppressed[room] = R.suppressed.get(room, 0) + 1
            R.record(source, text, True, "전송 한도 초과로 생략")
            if room not in R.summary_tasks:
                R.summary_tasks[room] = spawn(summary_later(room))
            return True
        dq.append(now)

    total = rules["urgent_repeat"]
    repeating = urgent and total > 1
    # 반복 전송이 켜져 있으면 첫 알림에도 (1/N) 번호를 붙입니다
    # 이모티콘은 중복 제거 판단이 끝난 뒤에 붙이므로, 원문 기준으로 중복을 걸러냅니다
    pre = emoji_for(priority)
    ok = await send(f"{pre}(1/{total}) {text}" if repeating else f"{pre}{text}", source, room)
    if ok and repeating:
        spawn(repeat_send(text, source, room, total, rules["urgent_repeat_interval"], pre))
    return ok


async def gotify_app_map():
    """Gotify 앱 id -> 이름 목록을 가져옵니다 (클라이언트 토큰으로 조회)."""
    g = R.cfg["gotify"]
    R.gotify_apps_at = time.monotonic()
    if not (g["url"] and g["client_token"]):
        return
    try:
        async with R.session.get(g["url"].rstrip("/") + "/application", headers={"X-Gotify-Key": g["client_token"]},
                                 timeout=aiohttp.ClientTimeout(total=10)) as r:
            if r.status == 200:
                R.gotify_apps = {int(a["id"]): a.get("name", "") for a in await r.json(content_type=None)}
            else:
                log.warning("Gotify 앱 목록을 가져오지 못했습니다: HTTP %s", r.status)
    except Exception as e:
        log.warning("Gotify 앱 목록을 가져오지 못했습니다: %s", e)


def find_route(name, appid):
    for r in R.cfg["routing"]["gotify_routes"]:
        a = str(r.get("app", "")).strip().lower()
        if a and a in (name.lower(), str(appid)):
            return r
    return None


async def gotify_loop():
    while True:
        g = R.cfg["gotify"]
        url = g["url"].rstrip("/").replace("https://", "wss://", 1).replace("http://", "ws://", 1)
        try:
            await gotify_app_map()
            async with R.session.ws_connect(f"{url}/stream?token={g['client_token']}", heartbeat=30) as ws:
                R.status["gotify"] = "연결됨"
                async for msg in ws:
                    if msg.type != aiohttp.WSMsgType.TEXT:
                        continue
                    m = json.loads(msg.data)
                    prio = int(m.get("priority", 0))
                    appid = int(m.get("appid", 0) or 0)
                    if appid not in R.gotify_apps and time.monotonic() - R.gotify_apps_at > 30:
                        await gotify_app_map()
                    route = find_route(R.gotify_apps.get(appid, ""), appid)
                    min_p = R.cfg["gotify"]["min_priority"]
                    if route and route.get("min_priority") is not None:
                        min_p = route["min_priority"]
                    if prio < min_p:
                        continue
                    title = m.get("title") or ""
                    text = f"[{title}] {m.get('message', '')}" if title else m.get("message", "")
                    await deliver(text, "gotify", route["room_id"] if route else None, prio)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            R.status["gotify"] = f"오류: {str(e)[:60]}"
        await asyncio.sleep(5)


# ───────── 웹 ─────────
def jerr(msg, status=400):
    return web.json_response({"error": msg}, status=status)


@web.middleware
async def auth(request, handler):
    if request.path == "/favicon.ico":
        return web.Response(status=204)
    if request.path == "/health":
        return await handler(request)
    h = request.headers.get("Authorization", "")
    if h.startswith("Basic "):
        try:
            u, _, p = base64.b64decode(h[6:]).decode().partition(":")
            if u == "admin" and hmac.compare_digest(p.encode(), ADMIN_PW.encode()):
                return await handler(request)
        except Exception:
            pass
    return web.Response(status=401, text="로그인이 필요합니다 (사용자 admin)", headers={"WWW-Authenticate": 'Basic realm="relay"'})


async def index(_):
    return web.Response(text=UI_HTML.read_text(encoding="utf-8"), content_type="text/html")


async def get_settings(_):
    return web.json_response(R.masked())


async def put_settings(request):
    try:
        body = await request.json()
        R.merge(body)
    except (json.JSONDecodeError, ValueError, TypeError) as e:
        return jerr(str(e))
    R.save()
    R.restart_sources()
    return web.json_response({"ok": True})


async def get_status(_):
    m = R.cfg["matrix"]
    return web.json_response({"status": R.status, "matrix_ready": bool(m["token"] and m["room_id"]),
                              "log": list(reversed(R.log))})


async def get_routing(_):
    if time.monotonic() - R.gotify_apps_at > 10:
        await gotify_app_map()
    return web.json_response({"routing": R.cfg["routing"], "rules": R.cfg["rules"], "emoji": R.cfg["emoji"],
                              "gotify_apps": [{"id": k, "name": v} for k, v in sorted(R.gotify_apps.items())]})


async def put_routing(request):
    try:
        body = await request.json()
        R.apply_routing(body)
    except (json.JSONDecodeError, ValueError, TypeError) as e:
        return jerr(str(e))
    R.save()  # 소스를 다시 연결할 필요는 없고, 다음 알림부터 바로 적용됩니다
    return web.json_response({"ok": True})


ROUTING_HTML = r"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>알림 중계기 - 방 지정 / 전송 규칙</title>
<style>
:root{color-scheme:dark;--bg:#12161b;--card:#1b222b;--line:#2b3440;--fg:#e8edf2;--mute:#8d9aa8;--acc:#fee500}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,"Malgun Gothic",sans-serif}
main{max-width:860px;margin:0 auto;padding:24px 16px 80px}h1{font-size:20px;margin:0 0 4px}h2{font-size:16px;margin:28px 0 8px}
p.s{color:var(--mute);margin:0 0 12px;font-size:13px}a{color:var(--acc)}
table{width:100%;border-collapse:collapse}td,th{padding:6px 4px;text-align:left;vertical-align:middle}th{color:var(--mute);font-size:12px;font-weight:600}
input,select,button{background:var(--card);color:var(--fg);border:1px solid var(--line);border-radius:8px;padding:8px 10px;font:inherit;width:100%}
button{cursor:pointer;width:auto}button.p{background:var(--acc);color:#111;border-color:var(--acc);font-weight:700}
.row{display:grid;grid-template-columns:1fr 1fr;gap:10px 14px}.row label{font-size:13px;color:var(--mute);display:block;margin-bottom:3px}
#msg{margin-left:12px;font-size:13px}.ok{color:#5fd38d}.er{color:#ff7b72}
</style></head><body><main>
<h1>방 지정 / 전송 규칙</h1>
<p class="s"><a href="/">← 메인 설정 화면</a></p>

<h2>Gotify 앱별 카톡방</h2>
<p class="s">Gotify 앱 이름(또는 앱 ID)을 기준으로 알림을 보낼 방을 정합니다. 목록에 없는 앱은 메인 화면에서 고른 기본 방으로 갑니다.
최소 우선순위를 비워두면 메인 화면의 값을 그대로 씁니다.</p>
<table><thead><tr><th>Gotify 앱</th><th>보낼 방</th><th style="width:90px">최소 우선순위</th><th style="width:70px"></th></tr></thead>
<tbody id="routes"></tbody></table>
<datalist id="apps"></datalist>
<p><button onclick="addRow({})">+ 규칙 추가</button></p>

<h2>전송 규칙 (우선순위별 횟수 조절)</h2>
<p class="s">모두 0 또는 1이면 꺼진 상태로, 알림이 오는 대로 전부 보냅니다. 중요 알림은 우선순위가 아래 기준 이상인 알림입니다.</p>
<div class="row">
 <div><label>중복 제거 (초) - 같은 내용이 이 시간 안에 또 오면 생략, 0 = 끔</label><input id="dedupe" type="number" min="0" max="86400"></div>
 <div><label>방별 분당 최대 전송 수 - 초과분은 생략 후 요약 1건, 0 = 제한 없음</label><input id="rate" type="number" min="0" max="600"></div>
 <div><label>중요 알림 기준 우선순위 (이 값 이상) - 전송 한도와 무관하게 전송</label><input id="urg" type="number" min="0" max="10"></div>
 <div><label>중요 알림 총 전송 횟수 (1 = 반복 없음, 최대 5)</label><input id="rep" type="number" min="1" max="5"></div>
 <div><label>반복 간격 (초, 최소 60)</label><input id="int" type="number" min="60" max="3600"></div>
</div>
<p class="s" style="margin-top:12px">반복 전송은 카카오 비공식 연결의 계정 제재 위험을 키울 수 있으니 횟수는 적게, 간격은 길게 두세요.</p>

<p style="margin-top:20px"><button class="p" onclick="save()">저장</button><span id="msg"></span></p>
</main>
<script>
const $=s=>document.querySelector(s);let rooms=[];
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
async function api(p,o){const r=await fetch(p,o);const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.error||("HTTP "+r.status));return d}
function roomOpts(sel){let l=rooms.slice();if(sel&&!l.some(r=>r.id===sel))l.push({id:sel,name:"(목록에 없음)"});
 return '<option value="">방 선택</option>'+l.map(r=>`<option value="${esc(r.id)}"${r.id===sel?" selected":""}>${esc(r.name||"(이름 없음)")}  ${esc(r.id)}</option>`).join("")}
function addRow(r){const tr=document.createElement("tr");
 tr.innerHTML=`<td><input class="app" list="apps" value="${esc(r.app)}" placeholder="앱 이름 또는 ID"></td><td><select class="room">${roomOpts(r.room_id)}</select></td><td><input class="minp" type="number" min="0" max="10" value="${r.min_priority??""}" placeholder="기본"></td><td><button onclick="this.closest('tr').remove()">삭제</button></td>`;
 $("#routes").appendChild(tr)}
function say(t,ok){const m=$("#msg");m.textContent=t;m.className=ok?"ok":"er"}
async function load(){
 try{rooms=await api("/api/matrix/rooms")}catch(e){rooms=[];say("방 목록을 불러오지 못했습니다: "+e.message,false)}
 const d=await api("/api/routing");
 $("#apps").innerHTML=d.gotify_apps.map(a=>`<option value="${esc(a.name)}">ID ${a.id}</option>`).join("");
 $("#routes").innerHTML="";(d.routing.gotify_routes||[]).forEach(addRow);
 const u=d.rules;$("#dedupe").value=u.dedupe_seconds;$("#rate").value=u.rate_per_min;$("#urg").value=u.urgent_priority;$("#rep").value=u.urgent_repeat;$("#int").value=u.urgent_repeat_interval}
async function save(){
 const routes=[...document.querySelectorAll("#routes tr")].map(tr=>({app:tr.querySelector(".app").value,room_id:tr.querySelector(".room").value,min_priority:tr.querySelector(".minp").value}));
 const body={routing:{gotify_routes:routes},rules:{dedupe_seconds:$("#dedupe").value,rate_per_min:$("#rate").value,urgent_priority:$("#urg").value,urgent_repeat:$("#rep").value,urgent_repeat_interval:$("#int").value}};
 try{await api("/api/routing",{method:"PUT",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});say("저장했습니다. 다음 알림부터 적용됩니다.",true);load()}catch(e){say("저장 실패: "+e.message,false)}}
load().catch(e=>say(e.message,false));
</script></body></html>
"""


async def routing_page(_):
    return web.Response(text=ROUTING_HTML, content_type="text/html")


async def matrix_login(request):
    b = await request.json()
    hs = (b.get("homeserver") or R.cfg["matrix"]["homeserver"]).rstrip("/")
    payload = {"type": "m.login.password", "identifier": {"type": "m.id.user", "user": b.get("user", "")},
               "password": b.get("password", ""), "initial_device_display_name": "alert-relay"}
    try:
        async with R.session.post(f"{hs}/_matrix/client/v3/login", json=payload, timeout=aiohttp.ClientTimeout(total=15)) as r:
            d = await r.json(content_type=None)
            if r.status != 200:
                return jerr(d.get("error", f"로그인 실패 (HTTP {r.status})"))
    except Exception as e:
        return jerr(f"홈서버에 연결할 수 없습니다: {e}", 502)
    R.cfg["matrix"].update(homeserver=hs, token=d["access_token"])
    R.save()
    return web.json_response({"ok": True, "user_id": d.get("user_id")})


async def matrix_rooms(_):
    try:
        st, d = await mx("GET", "/_matrix/client/v3/joined_rooms")
    except Exception as e:
        return jerr(f"홈서버에 연결할 수 없습니다: {e}", 502)
    if st != 200:
        return jerr(d.get("error", "방 목록을 불러오지 못했습니다. 먼저 Matrix에 로그인하세요."), st)

    async def name(rid):
        try:
            s, n = await mx("GET", f"/_matrix/client/v3/rooms/{quote(rid, safe='')}/state/m.room.name")
            return {"id": rid, "name": n.get("name", "") if s == 200 else ""}
        except Exception:
            return {"id": rid, "name": ""}

    return web.json_response(await asyncio.gather(*[name(r) for r in d.get("joined_rooms", [])]))


async def test_send(_):
    ok = await send("✅ 알림 중계기 테스트 메시지입니다", "test")
    last = R.log[-1] if R.log else {}
    return web.json_response({"ok": ok, "error": last.get("err", "")}, status=200 if ok else 502)


async def main():
    if not ADMIN_PW:
        raise SystemExit("RELAY_ADMIN_PASSWORD 가 설정되지 않았습니다 (.env 확인)")
    async with aiohttp.ClientSession() as session:
        R.session = session
        R.restart_sources()
        app = web.Application(middlewares=[auth])
        app.add_routes([
            web.get("/", index), web.get("/health", lambda _: web.Response(text="ok")),
            web.get("/api/settings", get_settings), web.put("/api/settings", put_settings),
            web.get("/api/status", get_status), web.post("/api/matrix/login", matrix_login),
            web.get("/api/matrix/rooms", matrix_rooms), web.post("/api/test", test_send),
            web.get("/routing", routing_page), web.get("/api/routing", get_routing), web.put("/api/routing", put_routing),
        ])
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", 8090).start()
        log.info("웹 관리 화면: http://<NAS>:8090  (사용자 admin)")
        await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
