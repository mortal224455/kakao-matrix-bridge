"""Gotify / Telegram / 웹훅 알림을 Matrix 방(카톡 포털 방)으로 전달하는 작은 중계기."""
import asyncio
import json
import logging
import os
import uuid
from urllib.parse import quote

import aiohttp
from aiohttp import web

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("relay")

HS = os.environ.get("MATRIX_HOMESERVER", "http://synapse:8008").rstrip("/")
TOKEN = os.environ.get("MATRIX_ACCESS_TOKEN", "")
ROOM = os.environ.get("MATRIX_ROOM_ID", "")
MSGTYPE = os.environ.get("MATRIX_MSGTYPE", "m.text")

GOTIFY_URL = os.environ.get("GOTIFY_URL", "").rstrip("/")
GOTIFY_TOKEN = os.environ.get("GOTIFY_CLIENT_TOKEN", "")
GOTIFY_MIN_PRIORITY = int(os.environ.get("GOTIFY_MIN_PRIORITY", "0") or 0)

TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TG_ALLOWED = {
    s.strip() for s in os.environ.get("TELEGRAM_ALLOWED_CHAT_IDS", "").split(",") if s.strip()
}

WEBHOOK_TOKEN = os.environ.get("RELAY_WEBHOOK_TOKEN", "")


async def send_matrix(session: aiohttp.ClientSession, text: str) -> bool:
    url = f"{HS}/_matrix/client/v3/rooms/{quote(ROOM, safe='')}/send/m.room.message/{uuid.uuid4().hex}"
    headers = {"Authorization": f"Bearer {TOKEN}"}
    body = {"msgtype": MSGTYPE, "body": text}
    for attempt in range(5):
        try:
            async with session.put(url, headers=headers, json=body) as r:
                if r.status == 429:
                    data = await r.json(content_type=None)
                    await asyncio.sleep(data.get("retry_after_ms", 2000) / 1000)
                    continue
                if r.status >= 500:
                    await asyncio.sleep(2 ** attempt)
                    continue
                if r.status >= 400:
                    log.error("Matrix 전송 실패 %s: %s", r.status, await r.text())
                    return False
                return True
        except aiohttp.ClientError as e:
            log.warning("Matrix 연결 오류(%s), 재시도", e)
            await asyncio.sleep(2 ** attempt)
    return False


async def gotify_loop(session):
    ws_url = GOTIFY_URL.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
    ws_url += f"/stream?token={GOTIFY_TOKEN}"
    while True:
        try:
            async with session.ws_connect(ws_url, heartbeat=30) as ws:
                log.info("Gotify 스트림 연결됨")
                async for msg in ws:
                    if msg.type != aiohttp.WSMsgType.TEXT:
                        continue
                    m = json.loads(msg.data)
                    if int(m.get("priority", 0)) < GOTIFY_MIN_PRIORITY:
                        continue
                    title = m.get("title") or ""
                    text = f"[{title}] {m.get('message', '')}" if title else m.get("message", "")
                    await send_matrix(session, text)
        except Exception as e:
            log.warning("Gotify 연결 끊김(%s), 5초 후 재연결", e)
        await asyncio.sleep(5)


async def telegram_loop(session):
    api = f"https://api.telegram.org/bot{TG_TOKEN}/getUpdates"
    offset = 0
    while True:
        try:
            async with session.get(
                api,
                params={"timeout": 30, "offset": offset,
                        "allowed_updates": json.dumps(["message", "channel_post"])},
                timeout=aiohttp.ClientTimeout(total=45),
            ) as r:
                data = await r.json()
            for upd in data.get("result", []):
                offset = upd["update_id"] + 1
                msg = upd.get("message") or upd.get("channel_post")
                if not msg:
                    continue
                chat = msg["chat"]
                cid = str(chat["id"])
                if cid not in TG_ALLOWED:
                    log.warning("허용되지 않은 chat id=%s (TELEGRAM_ALLOWED_CHAT_IDS 에 추가하세요)", cid)
                    continue
                text = msg.get("text") or msg.get("caption")
                if not text:
                    continue
                name = chat.get("title") or chat.get("username") or cid
                await send_matrix(session, f"[Telegram {name}] {text}")
        except Exception as e:
            log.warning("Telegram 폴링 오류(%s), 5초 후 재시도", e)
            await asyncio.sleep(5)


async def run_webhook(session):
    async def notify(request: web.Request):
        if request.headers.get("X-Relay-Token") != WEBHOOK_TOKEN:
            return web.Response(status=401, text="unauthorized")
        ctype = request.headers.get("Content-Type", "")
        if "json" in ctype:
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
        ok = await send_matrix(session, text)
        return web.Response(status=200 if ok else 502, text="ok" if ok else "matrix error")

    async def health(_):
        return web.Response(text="ok")

    app = web.Application()
    app.add_routes([web.post("/notify", notify), web.get("/health", health)])
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", 8090).start()
    log.info("웹훅 수신 대기: POST :8090/notify")
    await asyncio.Event().wait()


async def main():
    if not (TOKEN and ROOM):
        raise SystemExit("MATRIX_ACCESS_TOKEN / MATRIX_ROOM_ID 가 설정되지 않았습니다 (.env 확인)")
    async with aiohttp.ClientSession() as session:
        tasks = []
        if GOTIFY_URL and GOTIFY_TOKEN:
            tasks.append(gotify_loop(session))
        if TG_TOKEN:
            tasks.append(telegram_loop(session))
        if WEBHOOK_TOKEN:
            tasks.append(run_webhook(session))
        if not tasks:
            raise SystemExit("입력원이 없습니다: GOTIFY / TELEGRAM / 웹훅 중 하나 이상 설정하세요")
        await asyncio.gather(*tasks)


if __name__ == "__main__":
    asyncio.run(main())
