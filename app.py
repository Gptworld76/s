import hmac
import logging
import os
from typing import Any, Dict

import httpx
from fastapi import FastAPI, Header, HTTPException, Request

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("cloudix-bot")
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")
SITE_API_URL = os.getenv("SITE_API_URL", "").rstrip("/")
API_SECRET = os.getenv("API_SECRET", "")
SITE_URL = os.getenv("SITE_URL", "https://cloudix-shop.samp.date").rstrip("/")
TIMEOUT = httpx.Timeout(15.0, connect=5.0)
app = FastAPI(title="CLOUDIX SHOP Telegram bot")


async def site_api(payload: Dict[str, Any]) -> Dict[str, Any]:
    if not SITE_API_URL or not API_SECRET:
        raise RuntimeError("not configured")
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            response = await client.post(SITE_API_URL, json=payload, headers={"X-Cloudix-Api-Secret": API_SECRET})
        response.raise_for_status()
        result = response.json()
        if not isinstance(result, dict) or not result.get("ok"):
            raise RuntimeError("API error")
        return result
    except (httpx.HTTPError, ValueError, RuntimeError) as exc:
        logger.warning("Site API failed: %s", type(exc).__name__)
        raise RuntimeError("site unavailable") from exc


async def reply(chat_id: int, text: str) -> None:
    if not BOT_TOKEN:
        logger.error("BOT_TOKEN is not configured")
        return
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            response = await client.post("https://api.telegram.org/bot%s/sendMessage" % BOT_TOKEN, json={"chat_id": chat_id, "text": text, "disable_web_page_preview": True})
        if response.status_code >= 400:
            logger.warning("Telegram send failed: status=%s", response.status_code)
    except httpx.HTTPError as exc:
        logger.warning("Telegram transport failure: %s", type(exc).__name__)


def split_command(text: str) -> tuple:
    parts = text.strip().split(None, 1)
    if not parts:
        return "", ""
    return parts[0].split("@", 1)[0].lower(), parts[1].strip() if len(parts) > 1 else ""


@app.get("/health")
async def health() -> Dict[str, bool]:
    return {"ok": True, "configured": bool(BOT_TOKEN and WEBHOOK_SECRET and SITE_API_URL and API_SECRET)}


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
            await reply(chat_id, "Добро пожаловать в CLOUDIX SHOP ✦\nКаталог: %s\nКоманды: /help" % SITE_URL)
        elif command == "/help":
            await reply(chat_id, "Команды:\n/profile — профиль Telegram\n/search запрос — поиск объявлений\n/create — создание объявления\n/myads — мои объявления\n\nСайт: %s" % SITE_URL)
        elif command == "/profile":
            profile = (await site_api({"action": "profile", "user": {"id": user_id, "username": user.get("username", ""), "first_name": user.get("first_name", "")}}))["profile"]
            name = ("@" + profile["username"]) if profile["username"] else (profile["first_name"] or "не указано")
            await reply(chat_id, "Профиль CLOUDIX SHOP\nИмя: %s\nTelegram ID: %s\nСайт: %s" % (name, profile["telegram_id"], profile["site_url"]))
        elif command == "/search":
            if not argument:
                await reply(chat_id, "Укажи запрос: /search название товара")
            else:
                items = (await site_api({"action": "search", "query": argument}))["items"]
                if not items:
                    await reply(chat_id, "По этому запросу ничего не найдено. Каталог: %s" % SITE_URL)
                else:
                    await reply(chat_id, "Результаты поиска:\n" + "\n".join("• %s — %s ₽\n%s" % (item["title"], item["price"], item["url"]) for item in items))
        elif command == "/create":
            if not argument:
                await reply(chat_id, "Через бота: /create Название | Описание (от 15 символов) | Цена | @username\n\nС фото — на сайте: %s/create.php" % SITE_URL)
            else:
                fields = [value.strip() for value in argument.split("|")]
                if len(fields) not in (3, 4):
                    await reply(chat_id, "Неверный формат. Пример:\n/create Наушники | Новые, полный комплект | 2500 | @username")
                else:
                    result = await site_api({"action": "create_listing", "telegram_user_id": user_id, "title": fields[0], "description": fields[1], "price": fields[2], "contact": fields[3] if len(fields) == 4 else ("@" + user["username"] if user.get("username") else "")})
                    await reply(chat_id, "Объявление #%s отправлено на модерацию. Статус: /myads" % result["id"])
        elif command == "/myads":
            items = (await site_api({"action": "my_ads", "telegram_user_id": user_id}))["items"]
            await reply(chat_id, "Пока нет объявлений, созданных через бота. Используй /create." if not items else "Мои объявления:\n" + "\n".join("• #%s %s — %s ₽ (%s)" % (item["id"], item["title"], item["price"], item["status"]) for item in items))
    except RuntimeError:
        await reply(chat_id, "Сайт временно недоступен. Попробуй позже.")
    return {"ok": True}
