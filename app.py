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
    # Mini App is served by the protected website itself. The user's Telegram
    # WebView submits directly to same-origin PHP, so Render does not need to
    # call through the site's anti-DDoS layer for listing creation.
    mini_url = SITE_URL + "/miniapp.php"
    return {"inline_keyboard": [
        [{"text": "🛍 Открыть каталог", "web_app": {"url": mini_url}}],
        [{"text": "＋ Создать объявление", "web_app": {"url": mini_url + "?tab=create"}}]
    ]}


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


@app.get("/")
async def home() -> Dict[str, Any]:
    return {"ok": True, "service": "CLOUDIX SHOP Telegram bot", "health": "/health", "mini_app": SITE_URL + "/miniapp.php"}


@app.get("/favicon.ico")
async def favicon():
    return HTMLResponse(content="", status_code=204)


@app.get("/health")
async def health() -> Dict[str, bool]:
    return {"ok": True, "configured": bool(BOT_TOKEN and WEBHOOK_SECRET)}


@app.get("/app", response_class=HTMLResponse)
async def mini_app() -> str:
    return r'''<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><script src="https://telegram.org/js/telegram-web-app.js"></script><title>CLOUDIX SHOP</title><style>
:root{color-scheme:dark;--bg:#07111f;--panel:#101f33;--line:#1e4264;--cyan:#39c5ff;--muted:#91a9c2}*{box-sizing:border-box}body{margin:0;padding:20px;background:radial-gradient(ellipse at 10% 0%,#123b5e 0,transparent 42%),var(--bg);color:#eff8ff;font:15px system-ui}.brand{font-weight:900;letter-spacing:1.5px;font-size:21px}.brand span{color:var(--cyan)}.sub{color:var(--muted);font-size:12px;margin:4px 0 18px}.tabs{display:flex;gap:8px;margin:16px 0}.tab,button{border:1px solid var(--line);border-radius:12px;padding:12px;background:#10243a;color:#dff5ff;font-weight:700}.tab{flex:1}.tab.active,button.primary{background:linear-gradient(110deg,#087db8,#48caff);color:#041522;border:0}.card{background:linear-gradient(145deg,#10233a,#0c192a);border:1px solid var(--line);border-radius:17px;padding:16px;margin:12px 0}label{display:block;color:#a9c1d9;font-size:12px;margin:13px 0 6px}input,textarea{width:100%;border:1px solid #284965;border-radius:11px;padding:13px;background:#071522;color:white;font:inherit}textarea{min-height:110px;resize:vertical}button{width:100%;margin-top:12px}.row{display:flex;gap:8px}.row button{flex:1}.muted{color:var(--muted);font-size:12px}.ad-title{font-weight:800}.status{font-size:11px;color:#8fdcff}.danger{background:#46202b;border-color:#79394a;color:#ffb8c5}.hidden{display:none}#result{padding:10px;color:#8ce4ff;font-size:13px;white-space:pre-wrap}
</style></head><body><div class="brand">CLOUDIX <span>SHOP</span></div><div class="sub">MARKETPLACE · TELEGRAM MINI APP</div><div class="tabs"><button class="tab active" data-tab="create">＋ Объявление</button><button class="tab" data-tab="mine">Мои объявления</button></div><section id="create" class="card"><h2>Новое объявление</h2><p class="muted">Анкета сразу сохранится в базе сайта и попадёт на модерацию.</p><form id="form"><label>Название</label><input name="title" minlength="3" maxlength="120" required placeholder="Что продаёте?"><label>Описание</label><textarea name="description" minlength="15" maxlength="4000" required placeholder="Состояние, характеристики и детали"></textarea><label>Цена, ₽</label><input name="price" inputmode="decimal" required placeholder="0"><label>Контакт Telegram</label><input name="contact" placeholder="@username"><button class="primary">Отправить на модерацию</button></form></section><section id="mine" class="hidden"><div class="card"><h2>Мои объявления</h2><div class="muted">Управляйте своими публикациями. Изменённые объявления снова проходят проверку.</div><div id="ads">Загрузка…</div></div></section><div id="result"></div><script>
const tg=window.Telegram.WebApp;tg.ready();tg.expand();const $=s=>document.querySelector(s);const result=$('#result');const init_data=tg.initData;
function msg(t){result.textContent=t}async function api(url,data){const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({init_data,...data})});const d=await r.json();if(!r.ok)throw Error(d.detail||'Ошибка запроса');return d}
document.querySelectorAll('.tab').forEach(b=>b.onclick=()=>{document.querySelectorAll('.tab').forEach(x=>x.classList.toggle('active',x===b));$('#create').classList.toggle('hidden',b.dataset.tab!=='create');$('#mine').classList.toggle('hidden',b.dataset.tab!=='mine');if(b.dataset.tab==='mine')loadAds()});
$('#form').onsubmit=async e=>{e.preventDefault();const b=e.target.querySelector('button');b.disabled=true;msg('Сохраняем анкету…');try{const d=await api('/miniapp/submit',Object.fromEntries(new FormData(e.target)));msg(d.fallback?'Сайт временно недоступен: анкета отправлена в резервный канал модерации.':'✓ Объявление #'+d.id+' сохранено в базе и отправлено на модерацию.');e.target.reset()}catch(x){msg(x.message)}finally{b.disabled=false}};
async function loadAds(){const box=$('#ads');box.textContent='Загрузка…';try{const d=await api('/miniapp/myads',{});box.innerHTML='';if(!d.items.length){box.textContent='Объявлений пока нет.';return}d.items.forEach(a=>{const el=document.createElement('div');el.className='card';const title=document.createElement('div');title.className='ad-title';title.textContent='#'+a.id+' · '+a.title;const status=document.createElement('div');status.className='status';status.textContent={pending:'На модерации',approved:'Опубликовано',rejected:'Отклонено'}[a.status]||a.status;const price=document.createElement('p');price.className='muted';price.textContent=a.price+' ₽';const row=document.createElement('div');row.className='row';const edit=document.createElement('button');edit.textContent='Редактировать';edit.onclick=()=>editAd(a);const del=document.createElement('button');del.className='danger';del.textContent='Удалить';del.onclick=()=>deleteAd(a.id);row.append(edit,del);el.append(title,status,price,row);box.append(el)})}catch(e){box.textContent=e.message}}
async function editAd(a){const title=prompt('Новое название',a.title);if(title===null)return;const description=prompt('Новое описание (минимум 15 символов)',a.description);if(description===null)return;const price=prompt('Цена, ₽',a.price);if(price===null)return;try{await api('/miniapp/manage',{action:'edit',listing_id:a.id,title,description,price});msg('Изменения сохранены. Объявление отправлено на повторную модерацию.');loadAds()}catch(e){msg(e.message)}}
async function deleteAd(id){if(!confirm('Удалить объявление #'+id+'?'))return;try{await api('/miniapp/manage',{action:'delete',listing_id:id});msg('Объявление удалено.');loadAds()}catch(e){msg(e.message)}}
</script></body></html>'''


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


@app.post("/miniapp/myads")
async def miniapp_myads(request: Request) -> Dict[str, Any]:
    data=await request.json(); user=telegram_user_from_init(str(data.get("init_data", "")))
    try:
        return await site_api({"action":"my_ads","telegram_user_id":user["id"]})
    except SiteApiUnavailable: raise HTTPException(status_code=503,detail="Сайт временно недоступен")
    except SiteApiRejected: raise HTTPException(status_code=502,detail="Не удалось получить объявления")

@app.post("/miniapp/manage")
async def miniapp_manage(request: Request) -> Dict[str, Any]:
    data=await request.json(); user=telegram_user_from_init(str(data.get("init_data", "")))
    action=str(data.get("action", "")); listing_id=int(data.get("listing_id",0))
    if action not in ("edit","delete") or listing_id<=0: raise HTTPException(status_code=422,detail="Некорректный запрос")
    payload={"action":"edit_listing" if action=="edit" else "delete_listing","telegram_user_id":user["id"],"listing_id":listing_id}
    if action=="edit": payload.update({"title":data.get("title",""),"description":data.get("description",""),"price":data.get("price","")})
    try: return await site_api(payload)
    except SiteApiUnavailable: raise HTTPException(status_code=503,detail="Сайт временно недоступен")
    except SiteApiRejected: raise HTTPException(status_code=404,detail="Объявление не найдено или нет прав")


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
        elif command == "/link":
            linked = await site_api({"action":"issue_link_code", "telegram_user_id":user_id, "username":user.get("username", ""), "first_name":user.get("first_name", "")})
            await reply(chat_id, "🔐 Код входа в CLOUDIX SHOP\n\nКод: %s\n\nВведите его на сайте: %s/login.php\n\nКод действует 5 минут и одноразовый." % (linked["code"], SITE_URL))
        elif command == "/help":
            await reply(chat_id, "/catalog — открыть каталог Mini App\n/create — создать анкету в Mini App\n/link — код входа на сайт (если API доступен)\n/search запрос — поиск\n/myads — мои объявления\n/profile — профиль Telegram\n/rules — правила\n/contact — связь с продавцом")
        elif command in ("/create", "/sell", "create"):
            await reply(chat_id, "📝 Создание объявления CLOUDIX SHOP\n\nОткройте каталог и вкладку «Создать». Анкета отправится из Telegram Mini App прямо в базу сайта — без серверного запроса Render к защищённому API.", web_app_markup())
        elif command == "/account":
            await reply(chat_id, "Личный кабинет CLOUDIX SHOP: " + SITE_URL + "/login.php\nДля входа сначала запросите код командой /link.")
        elif command in ("/catalog", "catalog"):
            await reply(chat_id, "🛍 Каталог CLOUDIX SHOP — откройте Mini App:", web_app_markup())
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
    except SiteApiUnavailable:
        await reply(chat_id, "Сайт временно недоступен. Можно отправить анкету через /create: она уйдёт в резервный канал, если он настроен.")
    except SiteApiRejected:
        await reply(chat_id, "Сайт отклонил запрос. Проверьте данные или настройки соединения.")
    return {"ok": True}
