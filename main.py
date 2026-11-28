import asyncio
import os
import sqlite3
import hmac, hashlib, json, time
from urllib.parse import parse_qsl
from aiohttp import web
from datetime import datetime
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    Message, CallbackQuery, ReplyKeyboardMarkup, KeyboardButton,
    InlineKeyboardMarkup, InlineKeyboardButton, ReplyKeyboardRemove
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

TOKEN = os.getenv("BOT_TOKEN", "")
# Главный администратор УК. Дополнительно можно указать других администраторов
# через переменную окружения ADMIN_IDS в Railway.
ADMIN_IDS = {7582308681}
ADMIN_IDS.update(int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit())
DB_PATH = os.getenv("DB_PATH", "tui_tepa.db")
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

async def main():
    if not TOKEN:
        raise RuntimeError("Укажите BOT_TOKEN в переменных окружения.")
    init_db()
    await dp.start_polling(bot)

# ===== ВЕБ-ПРИЛОЖЕНИЕ: работает с той же SQLite-базой, что и Telegram-бот =====
BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"


def verify_init_data(init_data):
    if not TOKEN or not init_data:
        return None
    try:
        values = dict(parse_qsl(init_data, keep_blank_values=True))
        received = values.pop("hash", None)
        if not received:
            return None
        check = "\n".join(f"{k}={v}" for k, v in sorted(values.items()))
        secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
        expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, received):
            return None
        if time.time() - int(values.get("auth_date", "0")) > 86400:
            return None
        user = json.loads(values.get("user", "{}"))
        return user if user.get("id") else None
    except Exception:
        return None


def web_auth(request):
    user = verify_init_data(request.headers.get("X-Telegram-Init-Data", ""))
    if not user:
        raise web.HTTPUnauthorized(text="Откройте систему через Telegram-бота")
    uid = int(user["id"])
    role = user_role(uid)
    if role == "unregistered":
        raise web.HTTPForbidden(text="Нет доступа. Попросите руководителя добавить вас в сотрудники.")
    return uid, role, user


def as_dict(row):
    return {k: row[k] for k in row.keys()}


async def web_home(request):
    return web.FileResponse(STATIC_DIR / "index.html")


async def web_me(request):
    uid, role, user = web_auth(request)
    with db() as c:
        r = c.execute("SELECT full_name FROM users WHERE tg_id=?", (uid,)).fetchone()
    name = (r["full_name"] if r else "") or " ".join(x for x in [user.get("first_name"), user.get("last_name")] if x)
    return web.json_response({"ok": True, "id": uid, "role": role, "name": name})


async def web_tickets(request):
    uid, role, _ = web_auth(request)
    with db() as c:
        if role == "admin":
            rows = c.execute("SELECT t.*,u.full_name employee_name FROM tickets t LEFT JOIN users u ON u.tg_id=t.assigned_to ORDER BY t.id DESC LIMIT 200").fetchall()
        else:
            rows = c.execute("SELECT t.*,u.full_name employee_name FROM tickets t LEFT JOIN users u ON u.tg_id=t.assigned_to WHERE t.assigned_to=? ORDER BY t.id DESC LIMIT 100", (uid,)).fetchall()
    return web.json_response({"ok": True, "tickets": [as_dict(r) for r in rows]})


async def web_create_ticket(request):
    uid, role, _ = web_auth(request)
    d = await request.json()
    address, apartment = str(d.get("address", "")).strip(), str(d.get("apartment", "Общее")).strip()
    category, desc = str(d.get("category", "Другое")).strip(), str(d.get("description", "")).strip()
    if not address or not desc:
        raise web.HTTPBadRequest(text="Заполните адрес и описание")
    with db() as c:
        cur = c.execute("INSERT INTO tickets(address,apartment,category,description,created_by,created_at) VALUES(?,?,?,?,?,?)",
                        (address, apartment, category, desc, uid, datetime.now().isoformat(timespec="seconds")))
        tid = cur.lastrowid
    log_event(tid, uid, "Заявка создана через веб-приложение")
    for aid in ADMIN_IDS:
        try:
            await bot.send_message(aid, f"🆕 Новая заявка №{tid}\n{address}, {apartment}\n{category}\n{desc}")
        except Exception:
            pass
    return web.json_response({"ok": True, "ticket_id": tid})


async def web_employees(request):
    _, role, _ = web_auth(request)
    if role != "admin": raise web.HTTPForbidden(text="Только руководитель")
    with db() as c:
        rows = c.execute("SELECT tg_id,full_name FROM users WHERE role='employee' ORDER BY full_name").fetchall()
    return web.json_response({"ok": True, "employees": [as_dict(r) for r in rows]})


async def web_add_employee(request):
    _, role, _ = web_auth(request)
    if role != "admin": raise web.HTTPForbidden(text="Только руководитель")
    d = await request.json()
    try: emp_id = int(d.get("telegram_id"))
    except (TypeError, ValueError): raise web.HTTPBadRequest(text="Telegram ID должен быть числом")
    name = str(d.get("full_name", "")).strip()
    if not name: raise web.HTTPBadRequest(text="Укажите ФИО")
    with db() as c:
        c.execute("INSERT OR REPLACE INTO users(tg_id,full_name,role) VALUES(?,?,'employee')", (emp_id, name))
    try: await bot.send_message(emp_id, "Вас добавили в систему УК «Туй-Тепа 24/7». Нажмите /start.")
    except Exception: pass
    return web.json_response({"ok": True})


async def web_assign(request):
    uid, role, _ = web_auth(request)
    if role != "admin": raise web.HTTPForbidden(text="Только руководитель")
    tid = int(request.match_info["tid"]); d = await request.json(); emp_id = int(d.get("employee_id", 0))
    with db() as c:
        emp = c.execute("SELECT full_name FROM users WHERE tg_id=? AND role='employee'", (emp_id,)).fetchone()
        t = c.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
        if not emp or not t: raise web.HTTPNotFound(text="Заявка или сотрудник не найдены")
        c.execute("UPDATE tickets SET assigned_to=?,status='assigned' WHERE id=?", (emp_id, tid))
    log_event(tid, uid, f"Назначен исполнитель {emp_id} через сайт")
    try: await bot.send_message(emp_id, f"Вам назначена заявка №{tid}\n{t['address']}, {t['apartment']}\n{t['category']}\n{t['description']}")
    except Exception: pass
    return web.json_response({"ok": True})


async def web_status(request):
    uid, role, _ = web_auth(request)
    tid = int(request.match_info["tid"]); d = await request.json(); status = d.get("status")
    if status not in ("in_progress", "completed"): raise web.HTTPBadRequest(text="Неверный статус")
    with db() as c:
        t = c.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
        if not t: raise web.HTTPNotFound(text="Заявка не найдена")
        if role != "admin" and t["assigned_to"] != uid: raise web.HTTPForbidden(text="Заявка вам не назначена")
        if status == "completed":
            signature = str(d.get("signature_name", "")).strip()
            if len(signature) < 5: raise web.HTTPBadRequest(text="Введите ФИО для подтверждения")
            now = datetime.now().isoformat(timespec="seconds")
            c.execute("UPDATE tickets SET status='completed',completed_at=?,signature_name=?,signature_at=?,latitude=?,longitude=? WHERE id=?",
                      (now, signature, now, d.get("latitude"), d.get("longitude"), tid))
            event = f"Выполнено через сайт: {signature}"
        else:
            c.execute("UPDATE tickets SET status='in_progress' WHERE id=?", (tid,))
            event = "Работа начата через сайт"
    log_event(tid, uid, event)
    if status == "completed":
        for aid in ADMIN_IDS:
            try: await bot.send_message(aid, f"✅ Заявка №{tid} выполнена. Подтверждение: {signature}")
            except Exception: pass
    return web.json_response({"ok": True})


async def web_report(request):
    _, role, _ = web_auth(request)
    if role != "admin": raise web.HTTPForbidden(text="Только руководитель")
    with db() as c:
        values = {k: c.execute(q).fetchone()["n"] for k, q in {
            "total": "SELECT COUNT(*) n FROM tickets",
            "new": "SELECT COUNT(*) n FROM tickets WHERE status='new'",
            "active": "SELECT COUNT(*) n FROM tickets WHERE status IN ('assigned','in_progress')",
            "done": "SELECT COUNT(*) n FROM tickets WHERE status='completed'"}.items()}
    return web.json_response({"ok": True, **values})


@web.middleware
async def web_error_handler(request, handler):
    try: return await handler(request)
    except web.HTTPException: raise
    except Exception as e:
        print(f"WEB ERROR: {type(e).__name__}: {e}")
        return web.json_response({"ok": False, "error": "Ошибка сервера"}, status=500)


def create_web_app():
    app = web.Application(middlewares=[web_error_handler])
    app.router.add_get("/", web_home)
    app.router.add_get("/api/me", web_me)
    app.router.add_get("/api/tickets", web_tickets)
    app.router.add_post("/api/tickets", web_create_ticket)
    app.router.add_get("/api/employees", web_employees)
    app.router.add_post("/api/employees", web_add_employee)
    app.router.add_post("/api/tickets/{tid}/assign", web_assign)
    app.router.add_post("/api/tickets/{tid}/status", web_status)
    app.router.add_get("/api/report", web_report)
    app.router.add_static("/static/", STATIC_DIR, show_index=False)
    return app


# Новая точка запуска: одновременно запускает сайт и старого Telegram-бота.
async def main():
    if not TOKEN:
        raise RuntimeError("Добавьте BOT_TOKEN в Railway Variables")
    init_db()  # создаёт таблицы users, tickets, ticket_events до первого запроса сайта
    port = int(os.getenv("PORT", "8080"))
    runner = web.AppRunner(create_web_app())
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    print(f"WEB APP listening on 0.0.0.0:{port}")
    try:
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()
        await bot.session.close()

if __name__ == "__main__":
    asyncio.run(main())
