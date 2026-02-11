import os
import sys
import time
import random
import logging
import asyncio
import re
import json
from typing import List, Dict, Optional
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, ContextTypes, MessageHandler, filters
)
import telegram.error

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

# --- CONFIG ---
TELEGRAM_TOKEN = "8591774431:AAGP2p2wIyG6682kKkfcTwsnLuRZFgvDyD4"
CHECK_INTERVAL = 4  # 4 секунды (<5 секунд)
REQUEST_TIMEOUT = 6  # секунд
SEEN_FILE = "seen_ids.txt"
SUBSCRIBED_FILE = "subscribed_users.json"
MAX_AGE_SECONDS = 3 * 24 * 60 * 60  # 3 дня (быстрее обновление)

# Один URL для скорости
SS_LV_URLS = ["https://www.ss.lv/lv/transport/cars/today/sell/filter/"]

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:121.0) Gecko/20100101",
]

logging.basicConfig(
    format="%(asctime)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

subscribed_users = set()
seen_ids = {}
start_time = time.time()
session = requests.Session()

def load_seen_ids():
    global seen_ids
    now = time.time()
    seen_ids = {}

    if not os.path.exists(SEEN_FILE):
        logger.info(f"Seen file {SEEN_FILE} does not exist, starting fresh.")
        return

    try:
        with open(SEEN_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    ad_id, ts = line.split("|")
                    ts = float(ts)
                    if now - ts < MAX_AGE_SECONDS:
                        seen_ids[ad_id] = ts
                except Exception:
                    continue
        logger.info(f"Loaded {len(seen_ids)} seen IDs after cleanup.")
    except Exception as e:
        logger.error(f"Error loading seen IDs: {e}")

def save_seen_ids():
    try:
        with open(SEEN_FILE, "w", encoding="utf-8") as f:
            for ad_id, ts in seen_ids.items():
                f.write(f"{ad_id}|{ts}\n")
    except Exception as e:
        logger.error(f"Error saving seen IDs: {e}")

def load_subscribed_users():
    global subscribed_users
    if os.path.exists(SUBSCRIBED_FILE):
        try:
            with open(SUBSCRIBED_FILE, "r", encoding="utf-8") as f:
                users = json.load(f)
                subscribed_users = set(users)
            logger.info(f"Loaded {len(subscribed_users)} subscribed users.")
        except Exception as e:
            logger.error(f"Error loading subscribed users: {e}")

def save_subscribed_users():
    try:
        with open(SUBSCRIBED_FILE, "w", encoding="utf-8") as f:
            json.dump(list(subscribed_users), f)
    except Exception as e:
        logger.error(f"Error saving subscribed users: {e}")

def add_seen_id(ad_id: str):
    now = time.time()
    seen_ids[ad_id] = now

def get_engine_info_from_ad_page(url: str) -> Dict[str, str]:
    """Быстрый парсинг страницы объявления"""
    try:
        headers = {"User-Agent": random.choice(USER_AGENTS)}
        
        # Минимальная задержка
        time.sleep(0.3)
        
        resp = session.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        
        soup = BeautifulSoup(resp.content, "html.parser")
        
        engine_type = "unknown"
        engine_volume = "unknown"
        
        # Быстрый поиск по тексту
        page_text = soup.get_text().lower()
        
        # Ищем информацию о двигателе
        if "dīzel" in page_text or "дизель" in page_text:
            engine_type = "diesel"
        elif "benz" in page_text or "бензин" in page_text:
            engine_type = "petrol"
        elif "gāze" in page_text or "газ" in page_text:
            engine_type = "gas"
        elif "hibr" in page_text or "гибрид" in page_text:
            engine_type = "hybrid"
        
        # Ищем объем
        volume_match = re.search(r"(\d+\.?\d*)\s*(dīzel|дизель|benz|бензин|gāze|газ)", page_text)
        if volume_match:
            engine_volume = volume_match.group(1)
        else:
            # Альтернативный поиск
            alt_match = re.search(r"motors[^:]*:\s*([^<]+)", str(soup), re.IGNORECASE)
            if alt_match:
                motor_text = alt_match.group(1).lower()
                vol_match = re.search(r"(\d+\.?\d*)", motor_text)
                if vol_match:
                    engine_volume = vol_match.group(1)
        
        return {
            "engine_type": engine_type,
            "engine_volume": engine_volume
        }
        
    except Exception as e:
        logger.error(f"Quick parse error {url}: {e}")
        return {"engine_type": "unknown", "engine_volume": "unknown"}

def scrape_listings() -> Optional[List[Dict[str, str]]]:
    """Быстрый парсинг списка"""
    all_items = []
    
    for url in SS_LV_URLS:
        try:
            headers = {"User-Agent": random.choice(USER_AGENTS)}
            
            # Очень короткая задержка
            time.sleep(0.2)
            
            resp = session.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
            resp.raise_for_status()
            
            soup = BeautifulSoup(resp.content, "html.parser")
            
            # Быстрый поиск таблицы
            table = soup.find("table", id="page_main")
            if not table:
                continue
                
            # Находим строки
            rows = table.find_all("tr", id=lambda x: x and x.startswith("tr_") and x != "head_line")
            
            for row in rows:
                title_el = row.select_one("td.msg2 a.am")
                if not title_el:
                    continue

                title = title_el.get_text(strip=True)
                link = title_el.get("href")
                if link and not link.startswith("http"):
                    link = urljoin("https://www.ss.lv", link)

                listing_id = row.get("id", "").replace("tr_", "")

                # Быстро собираем описание
                desc_parts = []
                for cell in row.select("td.msga2-o.pp6"):
                    text = cell.get_text(strip=True)
                    if text and text != "-":
                        desc_parts.append(text)
                
                # Цена
                price = "N/A"
                for cell in row.select("td"):
                    text = cell.get_text(strip=True)
                    if "€" in text and any(c.isdigit() for c in text):
                        price = text.strip()
                        break
                
                description = " | ".join(desc_parts)

                all_items.append({
                    "id": listing_id,
                    "title": title,
                    "price": price,
                    "link": link,
                    "description": description,
                    "is_defect": False
                })

        except Exception as e:
            logger.error(f"Fast scrape error: {e}")
            time.sleep(1)
    
    return all_items

def filter_toyota(listings: List[Dict[str, str]]) -> List[Dict[str, str]]:
    """Быстрая фильтрация Toyota"""
    if not listings:
        return []
    
    toyota_keywords = ["toyota", "тойота", "тоёта"]
    
    filtered = []
    
    for item in listings:
        full_text = (item["title"] + " " + item["description"]).lower()
        
        # Проверяем Toyota
        if not any(keyword in full_text for keyword in toyota_keywords):
            continue
        
        # Определяем модель
        is_hilux = "hilux" in full_text or "/hilux/" in item["link"].lower()
        is_landcruiser = "land cruiser" in full_text or "land-cruiser" in full_text or "/land-cruiser/" in item["link"].lower()
        
        # Быстрый парсинг страницы
        engine_info = get_engine_info_from_ad_page(item["link"])
        engine_type = engine_info["engine_type"]
        
        # Исключаем гибриды сразу
        if engine_type == "hybrid":
            continue
        
        # Быстрая проверка по тексту если не определили
        if engine_type == "unknown":
            if "dīzel" in full_text or "дизель" in full_text:
                engine_type = "diesel"
            elif "benz" in full_text or "бензин" in full_text:
                engine_type = "petrol"
            elif "gāze" in full_text or "газ" in full_text:
                engine_type = "gas"
        
        # ФИЛЬТРАЦИЯ:
        # 1. Бензин/газ - ВКЛЮЧАЕМ
        # 2. Дизель только Hilux/Land Cruiser - ВКЛЮЧАЕМ
        # 3. Остальное - ИСКЛЮЧАЕМ
        
        include = False
        
        if engine_type in ["petrol", "gas"]:
            include = True
        elif engine_type == "diesel" and (is_hilux or is_landcruiser):
            include = True
        elif engine_type == "unknown":
            # Если неизвестно, но это Hilux/Land Cruiser - включаем
            if is_hilux or is_landcruiser:
                include = True
        
        if include:
            item["engine_type"] = engine_type
            item["is_defect"] = "defekts" in full_text or "crash" in full_text
            filtered.append(item)
    
    return filtered

def format_listing_message(item: Dict[str, str]):
    """Короткое сообщение"""
    engine_display = {
        "petrol": "⛽ Benzin",
        "diesel": "⛽ Dīzelis",
        "gas": "⛽ Benzin/Gāze",
        "unknown": "⛽ ?"
    }.get(item.get("engine_type", "unknown"), "⛽ ?")
    
    if item["is_defect"]:
        msg = "⚠️ <b>DEFEKTS</b>\n"
    else:
        msg = "🚗 <b>TOYOTA</b>\n"
    
    msg += f"<b>{item['title'][:60]}</b>\n"
    msg += f"{engine_display}\n"
    msg += f"💰 {item['price']}"
    
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("🔗 Sludinājums", url=item["link"])]])
    
    return msg, kb

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    subscribed_users.add(user_id)
    await asyncio.to_thread(save_subscribed_users)
    await update.message.reply_text("✅ Abonēts")

async def stop(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    subscribed_users.discard(user_id)
    await asyncio.to_thread(save_subscribed_users)
    await update.message.reply_text("🔕 Apturēts")

async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uptime_sec = time.time() - start_time
    hours, rem = divmod(int(uptime_sec), 3600)
    minutes, seconds = divmod(rem, 60)
    
    await update.message.reply_text(
        f"⏱ {hours}h {minutes}m\n"
        f"👥 {len(subscribed_users)}\n"
        f"👁 {len(seen_ids)}\n"
        f"🔄 {CHECK_INTERVAL}s"
    )

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🔍 Meklē Toyota:\n"
        "• Benzin/Gāze\n"
        "• Dīzelis TIKAI Hilux/Land Cruiser\n"
        "• BEZ hibrīdiem\n\n"
        "📋 Komandas:\n"
        "/start - ieslēgt\n"
        "/stop - izslēgt\n"
        "/status - statuss\n"
        "/all - visi"
    )

async def user_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    subscribed_users.add(user_id)
    await asyncio.to_thread(save_subscribed_users)
    await update.message.reply_text("✅")

async def send_all_listings(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("🔎 Meklēju...")
    
    try:
        raw = await asyncio.to_thread(scrape_listings)
        if not raw:
            await update.message.reply_text("❌")
            return
        
        filtered = await asyncio.to_thread(filter_toyota, raw)
        if not filtered:
            await update.message.reply_text("🚫")
            return
        
        for item in filtered[:3]:  # Только 3
            msg, kb = format_listing_message(item)
            await update.message.reply_text(msg, parse_mode="HTML", reply_markup=kb)
            await asyncio.sleep(0.5)
        
    except Exception as e:
        logger.error(f"/all error: {e}")
        await update.message.reply_text("❌")

def scrape_and_process():
    raw = scrape_listings()
    if not raw:
        return []
    
    filtered = filter_toyota(raw)
    
    new_items = []
    for item in filtered:
        if item["id"] not in seen_ids:
            add_seen_id(item["id"])
            new_items.append(item)
    
    if new_items:
        save_seen_ids()
    
    return new_items

async def monitor(app: Application):
    """Основной цикл - 4 секунды"""
    logger.info(f"🚀 Starting monitor ({CHECK_INTERVAL}s interval)")
    
    while True:
        try:
            new_items = await asyncio.to_thread(scrape_and_process)
            
            if new_items and subscribed_users:
                for item in new_items:
                    msg, kb = format_listing_message(item)
                    
                    users_to_remove = []
                    
                    for user_id in list(subscribed_users):
                        try:
                            await app.bot.send_message(
                                chat_id=user_id,
                                text=msg,
                                parse_mode="HTML",
                                reply_markup=kb
                            )
                            await asyncio.sleep(0.2)  # Очень короткая задержка
                            
                        except telegram.error.Forbidden:
                            users_to_remove.append(user_id)
                            
                        except telegram.error.RetryAfter as e:
                            await asyncio.sleep(e.retry_after)
                            
                        except Exception:
                            pass
                    
                    for user_id in users_to_remove:
                        subscribed_users.discard(user_id)
                    
                    if users_to_remove:
                        await asyncio.to_thread(save_subscribed_users)
            
            # Спим 4 секунды
            await asyncio.sleep(CHECK_INTERVAL)
            
        except Exception as e:
            logger.error(f"Monitor error: {e}")
            await asyncio.sleep(5)

async def main():
    load_seen_ids()
    load_subscribed_users()
    
    logger.info("🤖 Starting fast bot...")
    
    app = Application.builder().token(TELEGRAM_TOKEN).build()
    
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("stop", stop))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("all", send_all_listings))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, user_message))
    
    monitor_task = asyncio.create_task(monitor(app))
    
    try:
        await app.initialize()
        await app.start()
        await app.updater.start_polling()
        
        await asyncio.Event().wait()
        
    except (KeyboardInterrupt, SystemExit):
        logger.info("🛑 Stopping")
    finally:
        monitor_task.cancel()
        try:
            await monitor_task
        except asyncio.CancelledError:
            pass
        
        await app.updater.stop()
        await app.stop()
        await app.shutdown()

if __name__ == "__main__":
    asyncio.run(main())