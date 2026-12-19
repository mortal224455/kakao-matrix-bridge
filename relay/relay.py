"""알림 중계기 + 웹 관리 화면.
Gotify / Telegram / 웹훅 알림을 Matrix 방(카톡 포털 방)으로 전달하고, 설정은 웹 UI(포트 8090)에서 관리합니다."""
import asyncio, base64, copy, hmac, json, logging, os, secrets, time, uuid
from collections import deque
from pathlib import Path
from urllib.parse import quote

import aiohttp
from aiohttp import web

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("relay")

SETTINGS_PATH = Path(os.environ.get("SETTINGS_PATH", "/config/settings.json"))
TELEGRAM_OFFSET_PATH = SETTINGS_PATH.with_name("telegram.offset")
ADMIN_PW = os.environ.get("RELAY_ADMIN_PASSWORD", "")
UI_HTML = Path(__file__).with_name("ui.html")
MASK = "********"
SCHEMA = {
    "matrix": {"homeserver": str, "token": str, "room_id": str, "msgtype": str},
    "gotify": {"enabled": bool, "url": str, "client_token": str, "min_priority": int},
    "telegram": {"enabled": bool, "bot_token": str, "allowed_chat_ids": str},
    "webhook": {"enabled": bool, "token": str},
}
SECRET = {("matrix", "token"), ("gotify", "client_token"), ("telegram", "bot_token"), ("webhook", "token")}


def env_defaults():
    e = os.environ.get
    return {
        "matrix": {"homeserver": e("MATRIX_HOMESERVER", "http://synapse:8008"), "token": e("MATRIX_ACCESS_TOKEN", ""),
                   "room_id": e("MATRIX_ROOM_ID", ""), "msgtype": e("MATRIX_MSGTYPE", "m.text")},
        "gotify": {"enabled": bool(e("GOTIFY_URL") and e("GOTIFY_CLIENT_TOKEN")), "url": e("GOTIFY_URL", ""),
                   "client_token": e("GOTIFY_CLIENT_TOKEN", ""), "min_priority": int(e("GOTIFY_MIN_PRIORITY", "0") or 0)},
        "telegram": {"enabled": bool(e("TELEGRAM_BOT_TOKEN")), "bot_token": e("TELEGRAM_BOT_TOKEN", ""),
                     "allowed_chat_ids": e("TELEGRAM_ALLOWED_CHAT_IDS", "")},
        "webhook": {"enabled": True, "token": e("RELAY_WEBHOOK_TOKEN") or secrets.token_urlsafe(24)},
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
        self.status = {"gotify": "꺼짐", "telegram": "꺼짐"}
        self.pending = {}  # 허용 목록에 없는 텔레그램 chat id -> 이름
        self.tasks = {}
        self.session = None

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

    def restart_sources(self):
        for t in self.tasks.values():
            t.cancel()
        self.tasks = {}
        g, t = self.cfg["gotify"], self.cfg["telegram"]
        self.status = {"gotify": "꺼짐", "telegram": "꺼짐"}
        if g["enabled"] and g["url"] and g["client_token"]:
            self.status["gotify"] = "연결 중"
            self.tasks["gotify"] = asyncio.create_task(gotify_loop())
        if t["enabled"] and t["bot_token"]:
            self.status["telegram"] = "연결 중"
            self.tasks["telegram"] = asyncio.create_task(telegram_loop())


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


async def send(text, source):
    m = R.cfg["matrix"]
    if not (m["token"] and m["room_id"]):
        R.record(source, text, False, "Matrix 로그인 또는 방 선택이 필요합니다")
        return False
    path = f"/_matrix/client/v3/rooms/{quote(m['room_id'], safe='')}/send/m.room.message/{uuid.uuid4().hex}"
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


async def gotify_loop():
    while True:
        g = R.cfg["gotify"]
        url = g["url"].rstrip("/").replace("https://", "wss://", 1).replace("http://", "ws://", 1)
        try:
            async with R.session.ws_connect(f"{url}/stream?token={g['client_token']}", heartbeat=30) as ws:
                R.status["gotify"] = "연결됨"
                async for msg in ws:
                    if msg.type != aiohttp.WSMsgType.TEXT:
                        continue
                    m = json.loads(msg.data)
                    if int(m.get("priority", 0)) < R.cfg["gotify"]["min_priority"]:
                        continue
                    title = m.get("title") or ""
                    await send(f"[{title}] {m.get('message', '')}" if title else m.get("message", ""), "gotify")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            R.status["gotify"] = f"오류: {str(e)[:60]}"
        await asyncio.sleep(5)


async def telegram_loop():
    offset = 0
    try:
        if TELEGRAM_OFFSET_PATH.exists():
            offset = int(TELEGRAM_OFFSET_PATH.read_text().strip())
    except (OSError, ValueError):
        offset = 0
    while True:
        t = R.cfg["telegram"]
        allowed = {s.strip() for s in t["allowed_chat_ids"].split(",") if s.strip()}
        try:
            async with R.session.get(f"https://api.telegram.org/bot{t['bot_token']}/getUpdates",
                                     params={"timeout": 30, "offset": offset,
                                             "allowed_updates": json.dumps(["message", "channel_post"])},
                                     timeout=aiohttp.ClientTimeout(total=45)) as r:
                data = await r.json()
            if not data.get("ok"):
                R.status["telegram"] = f"오류: {data.get('description', 'unknown')[:60]}"
                await asyncio.sleep(10)
                continue
            R.status["telegram"] = "연결됨"
            for upd in data.get("result", []):
                offset = upd["update_id"] + 1
                TELEGRAM_OFFSET_PATH.parent.mkdir(parents=True, exist_ok=True)
                TELEGRAM_OFFSET_PATH.write_text(str(offset))
                os.chmod(TELEGRAM_OFFSET_PATH, 0o600)
                msg = upd.get("message") or upd.get("channel_post")
                if not msg:
                    continue
                chat = msg["chat"]
                cid, name = str(chat["id"]), chat.get("title") or chat.get("username") or chat.get("first_name") or ""
                if cid not in allowed:
                    R.pending[cid] = name
                    continue
                text = msg.get("text") or msg.get("caption")
                if text:
                    await send(f"[Telegram {name or cid}] {text}", "telegram")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            R.status["telegram"] = f"오류: {str(e)[:60]}"
            await asyncio.sleep(5)


# ───────── 웹 ─────────
def jerr(msg, status=400):
    return web.json_response({"error": msg}, status=status)


@web.middleware
async def auth(request, handler):
    # 브라우저가 인증 없이 요청하는 favicon 이 401 이 되면 로그인 창이 반복해서 뜬다
    if request.path == "/favicon.ico":
        return web.Response(status=204)
    if request.path in ("/notify", "/health"):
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
                              "webhook": R.cfg["webhook"]["enabled"],
                              "pending": [{"id": k, "name": v} for k, v in R.pending.items()],
                              "log": list(reversed(R.log))})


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


async def notify(request):
    w = R.cfg["webhook"]
    if not w["enabled"]:
        return web.Response(status=404, text="disabled")
    if not w["token"] or not hmac.compare_digest(request.headers.get("X-Relay-Token", "").encode(), w["token"].encode()):
        return web.Response(status=401, text="unauthorized")
    if "json" in request.headers.get("Content-Type", ""):
        try:
            d = await request.json()
        except Exception:
            return web.Response(status=400, text="bad json")
        title, message = d.get("title", ""), d.get("message", "")
        text = f"[{title}] {message}" if title else message
    else:
        text = (await request.text()).strip()
    if not text:
        return web.Response(status=400, text="empty")
    ok = await send(text, "webhook")
    return web.Response(status=200 if ok else 502, text="ok" if ok else "matrix error")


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
            web.post("/notify", notify),
        ])
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", 8090).start()
        log.info("웹 관리 화면: http://<NAS>:8090  (사용자 admin)")
        await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
