import hashlib
import hmac
import json
import logging
import os
import time
from typing import Any, Dict, Tuple
from urllib.parse import parse_qsl

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("cloudix-bot")
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")
SITE_API_URL = os.getenv("SITE_API_URL", "").rstrip("/")
API_SECRET = os.getenv("API_SECRET", "")
SITE_URL = os.getenv("SITE_URL", "https://cloudix-shop.samp.date").rstrip("/")
APP_URL = os.getenv("APP_URL", "").rstrip("/")
FALLBACK_CHANNEL_ID = os.getenv("FALLBACK_CHANNEL_ID", "").strip()
TIMEOUT = httpx.Timeout(15.0, connect=5.0)
app = FastAPI(title="CLOUDIX SHOP Telegram bot")


class SiteApiUnavailable(Exception):
    pass


class SiteApiRejected(Exception):
    pass


async def site_api(payload: Dict[str, Any]) -> Dict[str, Any]:
    if not SITE_API_URL or not API_SECRET:
        raise SiteApiUnavailable()
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            response = await client.post(SITE_API_URL, json=payload, headers={"X-Cloudix-Api-Secret": API_SECRET})
        if response.status_code >= 500:
            raise SiteApiUnavailable()
        if response.status_code >= 400:
            raise SiteApiRejected()
        result = response.json()
        if not isinstance(result, dict) or not result.get("ok"):
            raise SiteApiRejected()
        return result
    except (httpx.TimeoutException, httpx.TransportError, ValueError) as exc:
        logger.warning("Site API unavailable: %s", type(exc).__name__)
        raise SiteApiUnavailable() from exc


async def telegram(method: str, payload: Dict[str, Any]) -> bool:
    if not BOT_TOKEN:
        logger.error("BOT_TOKEN is not configured")
        return False
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            response = await client.post("https://api.telegram.org/bot%s/%s" % (BOT_TOKEN, method), json=payload)
        if response.status_code >= 400:
            logger.warning("Telegram request failed: method=%s status=%s", method, response.status_code)
            return False
        return True
    except httpx.HTTPError as exc:
        logger.warning("Telegram transport failure: %s", type(exc).__name__)
        return False


async def reply(chat_id: int, text: str, markup: Dict[str, Any] = None) -> None:
    payload: Dict[str, Any] = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    if markup:
        payload["reply_markup"] = markup
    await telegram("sendMessage", payload)


async def fallback_to_channel(user: Dict[str, Any], title: str, description: str, price: str, contact: str) -> bool:
    if not FALLBACK_CHANNEL_ID:
        return False
    username = ("@" + str(user.get("username"))) if user.get("username") else "не указан"
    text = ("⚠️ РЕЗЕРВНАЯ АНКЕТА CLOUDIX\n\n" +
            "Название: %s\nОписание: %s\nЦена: %s ₽\nКонтакт: %s\nTelegram: %s\n\n" % (title, description, price, contact or "не указан", username) +
            "Сайт временно не принял объявление. Добавьте его вручную после проверки.")
    return await telegram("sendMessage", {"chat_id": FALLBACK_CHANNEL_ID, "text": text})


def split_command(text: str) -> Tuple[str, str]:
    parts = text.strip().split(None, 1)
    if not parts:
        return "", ""
    return parts[0].split("@", 1)[0].lower(), parts[1].strip() if len(parts) > 1 else ""


def web_app_markup() -> Dict[str, Any]:
    app_url = APP_URL or ("https://" + os.getenv("RENDER_EXTERNAL_HOSTNAME", "") + "/app")
    return {"inline_keyboard": [[{"text": "🧾 Подать объявление", "web_app": {"url": app_url}}], [{"text": "🌐 Открыть каталог", "url": SITE_URL}]]}


def telegram_user_from_init(init_data: str) -> Dict[str, Any]:
    if not BOT_TOKEN or not init_data:
        raise HTTPException(status_code=403, detail="Forbidden")
    values = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = values.pop("hash", "")
    auth_date = int(values.get("auth_date", "0") or 0)
    if not received_hash or auth_date < int(time.time()) - 86400:
        raise HTTPException(status_code=403, detail="Forbidden")
    check_string = "\n".join("%s=%s" % (key, values[key]) for key in sorted(values))
    secret = hmac.new(b"WebAppData", BOT_TOKEN.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(secret, check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected_hash, received_hash):
        raise HTTPException(status_code=403, detail="Forbidden")
    try:
        user = json.loads(values.get("user", "{}"))
    except ValueError:
        raise HTTPException(status_code=400, detail="Bad Request")
    if not isinstance(user, dict) or not isinstance(user.get("id"), int):
        raise HTTPException(status_code=400, detail="Bad Request")
    return user


def validate_listing(data: Dict[str, Any]) -> Tuple[str, str, str, str]:
    title = str(data.get("title", "")).strip()
    description = str(data.get("description", "")).strip()
    price = str(data.get("price", "")).strip().replace(",", ".")
    contact = str(data.get("contact", "")).strip()
    try:
        numeric_price = float(price)
    except ValueError:
        numeric_price = -1
    if not (3 <= len(title) <= 120 and 15 <= len(description) <= 4000 and 0 <= numeric_price <= 999999999):
        raise HTTPException(status_code=422, detail="Проверьте название, описание и цену")
    return title, description, price, contact


@app.get("/health")
async def health() -> Dict[str, bool]:
    return {"ok": True, "configured": bool(BOT_TOKEN and WEBHOOK_SECRET and SITE_API_URL and API_SECRET)}


@app.get("/app", response_class=HTMLResponse)
async def mini_app() -> str:
    return """<!doctype html><html lang=\"ru\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"><script src=\"https://telegram.org/js/telegram-web-app.js\"></script><title>Подать объявление</title><style>body{margin:0;background:var(--tg-theme-bg-color,#101827);color:var(--tg-theme-text-color,#fff);font:16px system-ui;padding:20px}h1{font-size:25px}p{color:var(--tg-theme-hint-color,#aab)}label{display:block;margin:15px 0 6px}input,textarea{width:100%;box-sizing:border-box;border:0;border-radius:12px;padding:13px;background:var(--tg-theme-secondary-bg-color,#1d2939);color:inherit;font:inherit}textarea{min-height:130px;resize:vertical}button{width:100%;margin-top:22px;padding:14px;border:0;border-radius:12px;background:var(--tg-theme-button-color,#47a8ff);color:var(--tg-theme-button-text-color,#fff);font-weight:700;font-size:16px}.note,#result{font-size:13px;margin-top:15px;color:var(--tg-theme-hint-color,#aab)}</style></head><body><h1>Новое объявление</h1><p>Анкета уйдёт на модерацию. Фото можно добавить через сайт.</p><form id=\"form\"><label>Название</label><input name=\"title\" minlength=\"3\" maxlength=\"120\" required><label>Описание</label><textarea name=\"description\" minlength=\"15\" maxlength=\"4000\" required></textarea><label>Цена, ₽</label><input name=\"price\" inputmode=\"decimal\" required><label>Контакт Telegram</label><input name=\"contact\" placeholder=\"@username\"><button>Отправить на модерацию</button></form><div id=\"result\"></div><div class=\"note\">Не публикуйте пароли, коды и платёжные данные.</div><script>const tg=window.Telegram.WebApp;tg.ready();tg.expand();document.getElementById('form').onsubmit=async(e)=>{e.preventDefault();const b=e.target.querySelector('button'),o=Object.fromEntries(new FormData(e.target));b.disabled=true;document.getElementById('result').textContent='Отправляем…';try{const r=await fetch('/miniapp/submit',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({init_data:tg.initData,...o})}),d=await r.json();if(!r.ok)throw Error(d.detail||'Ошибка');document.getElementById('result').textContent=d.fallback?'Сайт временно недоступен: анкета отправлена в резервный канал для проверки.':'Готово! Объявление #'+d.id+' отправлено на модерацию.';if(!d.fallback)setTimeout(()=>tg.close(),1600)}catch(x){document.getElementById('result').textContent=x.message||'Не удалось отправить'}finally{b.disabled=false}};</script></body></html>"""


@app.post("/miniapp/submit")
async def miniapp_submit(request: Request) -> Dict[str, Any]:
    try:
        data = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Bad Request")
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Bad Request")
    user = telegram_user_from_init(str(data.get("init_data", "")))
    title, description, price, contact = validate_listing(data)
    if not contact and user.get("username"):
        contact = "@" + str(user["username"])
    try:
        result = await site_api({"action": "create_listing", "telegram_user_id": user["id"], "title": title, "description": description, "price": price, "contact": contact})
        return {"ok": True, "id": result["id"], "fallback": False}
    except SiteApiUnavailable:
        if await fallback_to_channel(user, title, description, price, contact):
            return {"ok": True, "fallback": True}
        raise HTTPException(status_code=503, detail="Сайт временно недоступен. Повторите позже.")
    except SiteApiRejected:
        raise HTTPException(status_code=422, detail="Сайт отклонил анкету. Проверьте данные.")


@app.post("/webhook")
async def webhook(request: Request, x_telegram_bot_api_secret_token: str = Header(default="")) -> Dict[str, bool]:
    if not WEBHOOK_SECRET or not hmac.compare_digest(WEBHOOK_SECRET, x_telegram_bot_api_secret_token):
        raise HTTPException(status_code=403, detail="Forbidden")
    try:
        update = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Bad Request")
    message = update.get("message") if isinstance(update, dict) else None
    if not isinstance(message, dict) or not isinstance(message.get("text"), str):
        return {"ok": True}
    chat, user = message.get("chat") or {}, message.get("from") or {}
    chat_id, user_id = chat.get("id"), user.get("id")
    if not isinstance(chat_id, int) or not isinstance(user_id, int):
        return {"ok": True}
    command, argument = split_command(message["text"])
    try:
        if command == "/start":
            await reply(chat_id, "Добро пожаловать в CLOUDIX SHOP ✦\nВыберите действие:", web_app_markup())
        elif command == "/help":
            await reply(chat_id, "/catalog — открыть каталог\n/search запрос — поиск\n/create — Mini App-анкета\n/myads — мои объявления\n/archive ID — убрать своё объявление\n/delete ID — удалить свою заявку до публикации\n/profile — профиль Telegram\n/rules — правила\n/contact — связь с продавцом")
        elif command in ("/create", "/sell"):
            await reply(chat_id, "Заполните удобную анкету в Mini App. После отправки она попадёт на модерацию.", web_app_markup())
        elif command == "/catalog":
            await reply(chat_id, "Каталог CLOUDIX SHOP: " + SITE_URL)
        elif command == "/rules":
            await reply(chat_id, "Не размещайте запрещённые товары, не отправляйте предоплату незнакомым людям и не публикуйте личные секреты.")
        elif command == "/contact":
            await reply(chat_id, "Контакт продавца указан в карточке одобренного объявления. Все сделки совершайте с осторожностью.")
        elif command == "/profile":
            profile = (await site_api({"action": "profile", "user": {"id": user_id, "username": user.get("username", ""), "first_name": user.get("first_name", "")}}))["profile"]
            name = ("@" + profile["username"]) if profile["username"] else (profile["first_name"] or "не указано")
            await reply(chat_id, "Профиль CLOUDIX SHOP\nИмя: %s\nTelegram ID: %s" % (name, profile["telegram_id"]))
        elif command == "/search":
            if not argument:
                await reply(chat_id, "Пример: /search телефон")
            else:
                items = (await site_api({"action": "search", "query": argument}))["items"]
                await reply(chat_id, "Ничего не найдено. Каталог: " + SITE_URL if not items else "Результаты:\n" + "\n".join("• %s — %s ₽\n%s" % (x["title"], x["price"], x["url"]) for x in items))
        elif command == "/myads":
            items = (await site_api({"action": "my_ads", "telegram_user_id": user_id}))["items"]
            await reply(chat_id, "Объявлений пока нет. Нажмите /create." if not items else "Мои объявления:\n" + "\n".join("• #%s %s — %s ₽ (%s)" % (x["id"], x["title"], x["price"], x["status"]) for x in items))
        elif command in ("/archive", "/delete"):
            try:
                ad_id = int(argument)
            except ValueError:
                ad_id = 0
            if ad_id <= 0:
                await reply(chat_id, "Укажи ID: %s 123" % command)
            else:
                action = "archive_my_ad" if command == "/archive" else "delete_my_ad"
                await site_api({"action": action, "telegram_user_id": user_id, "id": ad_id})
                await reply(chat_id, "Готово: объявление отправлено в архив." if command == "/archive" else "Готово: заявка удалена.")
    except SiteApiUnavailable:
        await reply(chat_id, "Сайт временно недоступен. Можно отправить анкету через /create: она уйдёт в резервный канал, если он настроен.")
    except SiteApiRejected:
        await reply(chat_id, "Сайт отклонил запрос. Проверьте данные или настройки соединения.")
    return {"ok": True}
