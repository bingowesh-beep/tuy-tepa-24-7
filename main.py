import asyncio
import os
import sqlite3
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

if __name__ == "__main__":
    asyncio.run(main())
