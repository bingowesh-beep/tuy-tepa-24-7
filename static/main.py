import asyncio
import os
import sqlite3
import hmac
import hashlib
import json
from urllib.parse import parse_qsl
from datetime import datetime
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    Message, CallbackQuery, ReplyKeyboardMarkup, KeyboardButton, WebAppInfo,
    InlineKeyboardMarkup, InlineKeyboardButton, ReplyKeyboardRemove
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import uvicorn

TOKEN = os.getenv("BOT_TOKEN", "")
# Главный администратор УК. Дополнительно можно указать других администраторов
# через переменную окружения ADMIN_IDS в Railway.
ADMIN_IDS = {7582308681}
ADMIN_IDS.update(int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit())
DB_PATH = os.getenv("DB_PATH", "tui_tepa.db")
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip().rstrip("/")
UPLOADS = Path("uploads")
UPLOADS.mkdir(exist_ok=True)

bot = Bot(TOKEN)
dp = Dispatcher()

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS users(
            tg_id INTEGER PRIMARY KEY, full_name TEXT, role TEXT DEFAULT 'employee'
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS tickets(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            address TEXT NOT NULL, apartment TEXT, category TEXT, description TEXT,
            status TEXT DEFAULT 'new', assigned_to INTEGER, created_by INTEGER,
            created_at TEXT, before_photo TEXT, after_photo TEXT,
            latitude REAL, longitude REAL, completed_at TEXT,
            signature_name TEXT, signature_at TEXT
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS ticket_events(
            id INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id INTEGER,
            actor_id INTEGER, event TEXT, created_at TEXT
        )""")
        # Дополнительные поля для Mini App; безопасно добавляются и к существующей базе.
        cols = {r[1] for r in c.execute("PRAGMA table_info(tickets)").fetchall()}
        if "entrance" not in cols: c.execute("ALTER TABLE tickets ADD COLUMN entrance TEXT")
        if "phone" not in cols: c.execute("ALTER TABLE tickets ADD COLUMN phone TEXT")

def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS

def user_role(user_id: int) -> str:
    if is_admin(user_id):
        return "admin"
    with db() as c:
        row = c.execute("SELECT role FROM users WHERE tg_id=?", (user_id,)).fetchone()
    return row["role"] if row else "unregistered"

def log_event(ticket_id, actor_id, event):
    with db() as c:
        c.execute("INSERT INTO ticket_events(ticket_id,actor_id,event,created_at) VALUES(?,?,?,?)",
                  (ticket_id, actor_id, event, datetime.now().isoformat(timespec="seconds")))

def main_menu(role):
    rows = [[KeyboardButton(text="➕ Новая заявка")]]
    if WEBAPP_URL:
        rows.append([KeyboardButton(text="📱 Открыть систему заявок", web_app=WebAppInfo(url=WEBAPP_URL))])
    if role == "admin":
        rows += [[KeyboardButton(text="📋 Все заявки"), KeyboardButton(text="👷 Сотрудники")],
                 [KeyboardButton(text="📊 Отчёт")]]
    else:
        rows += [[KeyboardButton(text="🧰 Мои заявки")]]
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)

class NewTicket(StatesGroup):
    address = State()
    apartment = State()
    category = State()
    description = State()

class AssignTicket(StatesGroup):
    employee_id = State()

class CompleteTicket(StatesGroup):
    location = State()
    photo_after = State()
    signature = State()

@dp.message(CommandStart())
async def start(message: Message):
    uid = message.from_user.id
    role = user_role(uid)
    if role == "unregistered":
        await message.answer(
            "Здравствуйте! Это система заявок УК «Туй-Тепа 24/7».\n"
            "Ваш Telegram ID: <code>{}</code>\n"
            "Попросите администратора добавить вас в список сотрудников.".format(uid),
            parse_mode="HTML"
        )
        return
    await message.answer("Главное меню УК «Туй-Тепа 24/7».", reply_markup=main_menu(role))

@dp.message(Command("admin"))
async def admin_panel(message: Message):
    if not is_admin(message.from_user.id):
        return await message.answer("Команда доступна только руководителю.")
    await message.answer(
        "Панель руководителя УК «Туй-Тепа 24/7».\n"
        "Вы можете просматривать заявки, добавлять сотрудников и формировать отчёты.\n\n"
        "Добавить сотрудника: /add_employee TELEGRAM_ID Фамилия Имя\n"
        "Список сотрудников: /employees",
        reply_markup=main_menu("admin")
    )

@dp.message(Command("employees"))
@dp.message(F.text == "👷 Сотрудники")
async def list_employees(message: Message):
    if not is_admin(message.from_user.id):
        return await message.answer("Раздел доступен только руководителю.")
    with db() as c:
        rows = c.execute("SELECT tg_id, full_name FROM users WHERE role='employee' ORDER BY full_name").fetchall()
    lines = [f"{i}. {row['full_name']} — ID: {row['tg_id']}" for i, row in enumerate(rows, 1)]
    listing = "\n".join(lines) if lines else "Пока сотрудников нет."
    await message.answer(
        "👷 Сотрудники УК «Туй-Тепа 24/7»\n" + listing +
        "\n\nЧтобы добавить сотрудника, отправьте команду:\n"
        "/add_employee TELEGRAM_ID Фамилия Имя\n\n"
        "Сотрудник должен сначала открыть бота и отправить /start, затем сообщить вам свой Telegram ID."
    )

@dp.message(Command("id"))
async def show_id(message: Message):
    await message.answer(f"Ваш Telegram ID: <code>{message.from_user.id}</code>", parse_mode="HTML")

@dp.message(Command("add_employee"))
async def add_employee(message: Message):
    if not is_admin(message.from_user.id):
        return await message.answer("Команда доступна только руководителю.")
    parts = message.text.split(maxsplit=2)
    if len(parts) < 3 or not parts[1].isdigit():
        return await message.answer("Формат: /add_employee TELEGRAM_ID Фамилия Имя")
    uid, name = int(parts[1]), parts[2]
    with db() as c:
        c.execute("INSERT OR REPLACE INTO users(tg_id,full_name,role) VALUES(?,?,'employee')", (uid, name))
    await message.answer(f"Сотрудник добавлен: {name} (ID {uid})")

@dp.message(F.text == "➕ Новая заявка")
async def new_ticket(message: Message, state: FSMContext):
    if user_role(message.from_user.id) == "unregistered":
        return await message.answer("Сначала попросите администратора зарегистрировать вас.")
    await state.set_state(NewTicket.address)
    await message.answer("Укажите адрес дома/подъезда (например: ул. ..., дом 15):")

@dp.message(NewTicket.address)
async def ticket_address(message: Message, state: FSMContext):
    await state.update_data(address=message.text.strip())
    await state.set_state(NewTicket.apartment)
    await message.answer("Укажите квартиру/подъезд или напишите «Общее»:")

@dp.message(NewTicket.apartment)
async def ticket_apartment(message: Message, state: FSMContext):
    await state.update_data(apartment=message.text.strip())
    await state.set_state(NewTicket.category)
    await message.answer("Укажите категорию: электрика, сантехника, лифт, уборка или другое.")

@dp.message(NewTicket.category)
async def ticket_category(message: Message, state: FSMContext):
    await state.update_data(category=message.text.strip())
    await state.set_state(NewTicket.description)
    await message.answer("Опишите проблему и что нужно сделать:")

@dp.message(NewTicket.description)
async def ticket_description(message: Message, state: FSMContext):
    data = await state.get_data()
    with db() as c:
        cur = c.execute("""INSERT INTO tickets(address,apartment,category,description,created_by,created_at)
            VALUES(?,?,?,?,?,?)""",
            (data["address"], data["apartment"], data["category"], message.text.strip(),
             message.from_user.id, datetime.now().isoformat(timespec="seconds")))
        tid = cur.lastrowid
    await state.clear()
    log_event(tid, message.from_user.id, "Заявка создана")
    await message.answer(f"Заявка №{tid} создана.", reply_markup=main_menu(user_role(message.from_user.id)))
    for admin_id in ADMIN_IDS:
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="👷 Назначить сотрудника", callback_data=f"assign:{tid}")
        ]])
        await bot.send_message(admin_id,
            f"Новая заявка №{tid}\nАдрес: {data['address']}, {data['apartment']}\n"
            f"Категория: {data['category']}\nОписание: {message.text}", reply_markup=kb)

@dp.callback_query(F.data.startswith("assign:"))
async def assign_start(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        return await call.answer("Недостаточно прав", show_alert=True)
    tid = int(call.data.split(":")[1])
    with db() as c:
        employees = c.execute("SELECT tg_id,full_name FROM users WHERE role='employee'").fetchall()
    if not employees:
        return await call.message.answer("Сначала добавьте сотрудников командой /add_employee.")
    builder = InlineKeyboardBuilder()
    for e in employees:
        builder.button(text=e["full_name"], callback_data=f"setassignee:{tid}:{e['tg_id']}")
    builder.adjust(1)
    await call.message.answer(f"Выберите исполнителя для заявки №{tid}:", reply_markup=builder.as_markup())
    await call.answer()

@dp.callback_query(F.data.startswith("setassignee:"))
async def assign_save(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        return await call.answer("Недостаточно прав", show_alert=True)
    _, tid, uid = call.data.split(":")
    with db() as c:
        c.execute("UPDATE tickets SET assigned_to=?,status='assigned' WHERE id=?", (int(uid), int(tid)))
        emp = c.execute("SELECT full_name FROM users WHERE tg_id=?", (int(uid),)).fetchone()
        ticket = c.execute("SELECT address,apartment,category,description FROM tickets WHERE id=?", (int(tid),)).fetchone()
    log_event(int(tid), call.from_user.id, f"Назначен исполнитель {uid}")
    await bot.send_message(int(uid),
        f"Вам назначена заявка №{tid}\nАдрес: {ticket['address']}, {ticket['apartment']}\n"
        f"Категория: {ticket['category']}\nОписание: {ticket['description']}\n"
        "Нажмите /my для просмотра своих заявок.")
    await call.message.answer(f"Заявка №{tid} назначена: {emp['full_name']}.")
    await call.answer("Назначено")

@dp.message(Command("my"))
@dp.message(F.text == "🧰 Мои заявки")
async def my_tickets(message: Message):
    with db() as c:
        rows = c.execute("SELECT * FROM tickets WHERE assigned_to=? ORDER BY id DESC LIMIT 20",
                         (message.from_user.id,)).fetchall()
    if not rows:
        return await message.answer("У вас пока нет назначенных заявок.")
    for r in rows:
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="▶️ Приступить", callback_data=f"startjob:{r['id']}")],
            [InlineKeyboardButton(text="✅ Завершить", callback_data=f"finishjob:{r['id']}")]
        ])
        await message.answer(
            f"Заявка №{r['id']}\n{r['address']}, {r['apartment']}\n{r['category']}\n"
            f"{r['description']}\nСтатус: {r['status']}", reply_markup=kb)

@dp.callback_query(F.data.startswith("startjob:"))
async def start_job(call: CallbackQuery):
    tid = int(call.data.split(":")[1])
    with db() as c:
        c.execute("UPDATE tickets SET status='in_progress' WHERE id=? AND assigned_to=?",
                  (tid, call.from_user.id))
    log_event(tid, call.from_user.id, "Работа начата")
    await call.answer("Отмечено: в работе", show_alert=True)

@dp.callback_query(F.data.startswith("finishjob:"))
async def finish_start(call: CallbackQuery, state: FSMContext):
    tid = int(call.data.split(":")[1])
    with db() as c:
        row = c.execute("SELECT id FROM tickets WHERE id=? AND assigned_to=?",
                        (tid, call.from_user.id)).fetchone()
    if not row:
        return await call.answer("Эта заявка вам не назначена", show_alert=True)
    await state.update_data(ticket_id=tid)
    await state.set_state(CompleteTicket.location)
    kb = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="📍 Отправить геолокацию", request_location=True)]],
                             resize_keyboard=True, one_time_keyboard=True)
    await call.message.answer("Отправьте геолокацию с места выполнения работы:", reply_markup=kb)
    await call.answer()

@dp.message(CompleteTicket.location, F.location)
async def finish_location(message: Message, state: FSMContext):
    await state.update_data(latitude=message.location.latitude, longitude=message.location.longitude)
    await state.set_state(CompleteTicket.photo_after)
    await message.answer("Отправьте фото после выполнения работы:", reply_markup=ReplyKeyboardRemove())

@dp.message(CompleteTicket.photo_after, F.photo)
async def finish_photo(message: Message, state: FSMContext):
    data = await state.get_data()
    photo = message.photo[-1]
    file = await bot.get_file(photo.file_id)
    path = UPLOADS / f"ticket_{data['ticket_id']}_after_{datetime.now().timestamp()}.jpg"
    await bot.download_file(file.file_path, destination=path)
    await state.update_data(after_photo=str(path))
    await state.set_state(CompleteTicket.signature)
    await message.answer("Введите ФИО для подтверждения выполнения заявки (электронная отметка):")

@dp.message(CompleteTicket.signature)
async def finish_signature(message: Message, state: FSMContext):
    data = await state.get_data()
    name = message.text.strip()
    if len(name) < 5:
        return await message.answer("Введите полное ФИО.")
    tid = data["ticket_id"]
    with db() as c:
        c.execute("""UPDATE tickets SET status='completed',after_photo=?,latitude=?,longitude=?,
            completed_at=?,signature_name=?,signature_at=? WHERE id=?""",
            (data["after_photo"], data["latitude"], data["longitude"],
             datetime.now().isoformat(timespec="seconds"), name,
             datetime.now().isoformat(timespec="seconds"), tid))
    log_event(tid, message.from_user.id, f"Выполнено, подтверждение: {name}")
    await state.clear()
    await message.answer(f"Заявка №{tid} отмечена как выполненная.\nПодтверждение: {name}",
                         reply_markup=main_menu(user_role(message.from_user.id)))
    for admin_id in ADMIN_IDS:
        await bot.send_message(admin_id, f"✅ Заявка №{tid} выполнена.\nИсполнитель: {name}\n"
                               f"Геолокация: {data['latitude']}, {data['longitude']}")

@dp.message(F.text == "📋 Все заявки")
async def all_tickets(message: Message):
    if not is_admin(message.from_user.id):
        return
    with db() as c:
        rows = c.execute("SELECT * FROM tickets ORDER BY id DESC LIMIT 30").fetchall()
    if not rows:
        return await message.answer("Заявок пока нет.")
    for r in rows:
        await message.answer(f"№{r['id']} | {r['status']}\n{r['address']}, {r['apartment']}\n"
                             f"{r['category']}: {r['description']}\nИсполнитель: {r['assigned_to']}")

@dp.message(F.text == "📊 Отчёт")
async def report(message: Message):
    if not is_admin(message.from_user.id):
        return
    with db() as c:
        total = c.execute("SELECT COUNT(*) n FROM tickets").fetchone()["n"]
        done = c.execute("SELECT COUNT(*) n FROM tickets WHERE status='completed'").fetchone()["n"]
        active = c.execute("SELECT COUNT(*) n FROM tickets WHERE status IN ('assigned','in_progress')").fetchone()["n"]
        new = c.execute("SELECT COUNT(*) n FROM tickets WHERE status='new'").fetchone()["n"]
    await message.answer(f"📊 Отчёт УК «Туй-Тепа 24/7»\nВсего: {total}\nНовые: {new}\n"
                         f"В работе: {active}\nВыполнено: {done}")

# ---------------- Telegram Mini App API ----------------
app = FastAPI(title="УК Туй-Тепа 24/7")
app.mount("/static", StaticFiles(directory="static"), name="static")

@app.get("/")
def miniapp_home():
    return FileResponse("static/index.html")

@app.get("/api/health")
def health():
    return {"status": "ok", "service": "УК Туй-Тепа 24/7"}

def verify_init_data(init_data: str):
    if not TOKEN or not init_data:
        raise HTTPException(401, "Откройте приложение через Telegram-бота.")
    vals = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = vals.pop("hash", None)
    if not received_hash:
        raise HTTPException(401, "Не удалось проверить Telegram.")
    check = "\n".join(f"{k}={v}" for k, v in sorted(vals.items()))
    secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received_hash):
        raise HTTPException(401, "Проверка Telegram не пройдена. Закройте и снова откройте приложение.")
    try:
        user = json.loads(vals.get("user", "{}"))
        uid = int(user["id"])
    except Exception:
        raise HTTPException(401, "Не удалось определить Telegram ID.")
    role = user_role(uid)
    if role == "unregistered":
        raise HTTPException(403, "Вы не зарегистрированы. Попросите руководителя добавить вас в сотрудники.")
    return {"id": uid, "name": (user.get("first_name", "") + " " + user.get("last_name", "")).strip(), "role": role}

def api_user(x_telegram_init_data: str = Header(default="")):
    return verify_init_data(x_telegram_init_data)

@app.get("/api/me")
def api_me(user=__import__("fastapi").Depends(api_user)):
    return user

@app.get("/api/staff")
def api_staff(user=__import__("fastapi").Depends(api_user)):
    if user["role"] != "admin": raise HTTPException(403, "Нет доступа")
    with db() as c:
        rows = c.execute("SELECT tg_id, full_name FROM users WHERE role='employee' ORDER BY full_name").fetchall()
    return [{"id": r["tg_id"], "name": r["full_name"]} for r in rows]

class StaffIn(BaseModel):
    telegram_id: int
    full_name: str

@app.post("/api/staff")
def api_add_staff(data: StaffIn, user=__import__("fastapi").Depends(api_user)):
    if user["role"] != "admin": raise HTTPException(403, "Нет доступа")
    if data.telegram_id <= 0 or len(data.full_name.strip()) < 3: raise HTTPException(400, "Проверьте ID и ФИО")
    with db() as c:
        c.execute("INSERT OR REPLACE INTO users(tg_id,full_name,role) VALUES(?,?,'employee')", (data.telegram_id, data.full_name.strip()))
    return {"ok": True}

@app.get("/api/tickets")
def api_tickets(user=__import__("fastapi").Depends(api_user)):
    with db() as c:
        if user["role"] == "admin": rows = c.execute("SELECT * FROM tickets ORDER BY id DESC LIMIT 200").fetchall()
        else: rows = c.execute("SELECT * FROM tickets WHERE created_by=? OR assigned_to=? ORDER BY id DESC LIMIT 200", (user["id"], user["id"])).fetchall()
    def status(s): return {"new":"Новая", "assigned":"Назначена", "in_progress":"В работе", "completed":"Выполнена"}.get(s, s or "Новая")
    return [{"id":r["id"],"address":r["address"],"entrance":r["entrance"] or "","flat":r["apartment"] or "","category":r["category"],"description":r["description"],"phone":r["phone"] or "","status":status(r["status"]),"assignee":r["assigned_to"],"date":r["created_at"] or ""} for r in rows]

class TicketIn(BaseModel):
    address: str
    entrance: str = ""
    flat: str = ""
    category: str
    description: str
    phone: str = ""

@app.post("/api/tickets")
def api_create_ticket(data: TicketIn, user=__import__("fastapi").Depends(api_user)):
    if not data.address.strip() or not data.description.strip(): raise HTTPException(400, "Заполните адрес и описание")
    with db() as c:
        cur = c.execute("INSERT INTO tickets(address,apartment,category,description,created_by,created_at,entrance,phone) VALUES(?,?,?,?,?,?,?,?)", (data.address.strip(), data.flat.strip() or data.entrance.strip() or "Общее", data.category, data.description.strip(), user["id"], datetime.now().isoformat(timespec="seconds"), data.entrance.strip(), data.phone.strip()))
        tid = cur.lastrowid
    log_event(tid, user["id"], "Заявка создана через Mini App")
    for admin_id in ADMIN_IDS:
        try: asyncio.create_task(bot.send_message(admin_id, f"Новая заявка №{tid}\nАдрес: {data.address}\nКатегория: {data.category}\n{data.description}"))
        except Exception: pass
    return {"id": tid, "status": "Новая"}

class AssignIn(BaseModel):
    telegram_id: int

@app.post("/api/tickets/{ticket_id}/assign")
def api_assign(ticket_id: int, data: AssignIn, user=__import__("fastapi").Depends(api_user)):
    if user["role"] != "admin": raise HTTPException(403, "Нет доступа")
    with db() as c:
        emp = c.execute("SELECT full_name FROM users WHERE tg_id=? AND role='employee'", (data.telegram_id,)).fetchone()
        if not emp: raise HTTPException(404, "Сотрудник не найден")
        cur = c.execute("UPDATE tickets SET assigned_to=?,status='assigned' WHERE id=?", (data.telegram_id, ticket_id))
        if not cur.rowcount: raise HTTPException(404, "Заявка не найдена")
    log_event(ticket_id, user["id"], f"Назначен исполнитель {data.telegram_id}")
    try: asyncio.create_task(bot.send_message(data.telegram_id, f"Вам назначена заявка №{ticket_id}. Нажмите /my в боте для подробностей."))
    except Exception: pass
    return {"ok": True, "name": emp["full_name"]}

class StatusIn(BaseModel):
    status: str
    signature_name: str = ""

@app.patch("/api/tickets/{ticket_id}/status")
def api_status(ticket_id: int, data: StatusIn, user=__import__("fastapi").Depends(api_user)):
    allowed = {"В работе":"in_progress", "Выполнена":"completed"}
    if data.status not in allowed: raise HTTPException(400, "Недопустимый статус")
    with db() as c:
        row = c.execute("SELECT assigned_to FROM tickets WHERE id=?", (ticket_id,)).fetchone()
        if not row: raise HTTPException(404, "Заявка не найдена")
        if user["role"] != "admin" and row["assigned_to"] != user["id"]: raise HTTPException(403, "Эта заявка вам не назначена")
        if data.status == "Выполнена" and len(data.signature_name.strip()) < 5: raise HTTPException(400, "Укажите ФИО для подтверждения")
        if data.status == "Выполнена": c.execute("UPDATE tickets SET status='completed',completed_at=?,signature_name=?,signature_at=? WHERE id=?", (datetime.now().isoformat(timespec="seconds"), data.signature_name.strip(), datetime.now().isoformat(timespec="seconds"), ticket_id))
        else: c.execute("UPDATE tickets SET status='in_progress' WHERE id=?", (ticket_id,))
    log_event(ticket_id, user["id"], f"Статус изменён: {data.status}")
    return {"ok": True}

@app.get("/api/report")
def api_report(user=__import__("fastapi").Depends(api_user)):
    if user["role"] != "admin": raise HTTPException(403, "Нет доступа")
    with db() as c:
        total = c.execute("SELECT COUNT(*) n FROM tickets").fetchone()["n"]
        done = c.execute("SELECT COUNT(*) n FROM tickets WHERE status='completed'").fetchone()["n"]
        active = c.execute("SELECT COUNT(*) n FROM tickets WHERE status IN ('assigned','in_progress')").fetchone()["n"]
        new = c.execute("SELECT COUNT(*) n FROM tickets WHERE status='new'").fetchone()["n"]
    return {"total":total,"new":new,"active":active,"done":done}

async def main():
    if not TOKEN: raise RuntimeError("Укажите BOT_TOKEN в переменных окружения.")
    init_db()
    config = uvicorn.Config(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")), log_level="info")
    server = uvicorn.Server(config)
    await asyncio.gather(dp.start_polling(bot), server.serve())

if __name__ == "__main__":
    asyncio.run(main())
