"""ربات فروش پنل نمایندگی PasarGuard
pip install pyTelegramBotAPI requests "qrcode[pil]"
"""
import html
import io
import os
import secrets
import sqlite3
import string
import threading
import time
from datetime import datetime, timedelta, timezone

import requests
import telebot
from telebot.types import InlineKeyboardButton as Btn, InlineKeyboardMarkup, ReplyKeyboardMarkup

try:
    import qrcode
except ImportError:
    qrcode = None

BOT_TOKEN = os.environ["BOT_TOKEN"]
ADMIN_ID = int(os.environ["ADMIN_ID"])
GB = 1024 ** 3

BUY, WALLET, MINE, SUPPORT = "🛒 خرید پنل نمایندگی", "👛 کیف پول", "📂 پنل‌های من", "🎧 پشتیبانی"
SUPER = "👑 سوپر ادمین"
USER_MODE = "👤 حالت کاربر"
TEST = "🧪 اکانت تست"
HELP = "📖 راهنما"
LINE = "━━━━━━━━━━━━━━━━━━━━"
ADMIN_BUTTONS = {
    "📦 پلن‌های نمایندگی": "a_plans", "👛 کیف پول کاربران": "a_wallet",
    "🗂 پنل‌های مشتریان": "a_orders", "🎧 تنظیم پشتیبانی": "a_support",
    "💳 شماره کارت": "a_card", "🔌 اتصال پنل": "a_connect",
    "🧪 مدیریت اکانت تست": "a_tests",
}
MENU = {HELP, TEST, BUY, WALLET, MINE, SUPPORT, SUPER, USER_MODE, *ADMIN_BUTTONS}
bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")
pending = {}  # پنل در حال ساخت


# ---------- صفحه تمیز ----------
current = threading.local()  # چتی که الان در حال پاسخ است
screens, keyboards = {}, {}
notify, notify_photo = bot.send_message, bot.send_photo  # پیام‌هایی که پاک نمی‌شوند


def delete(cid, mid):
    try:
        bot.delete_message(cid, mid)
    except Exception:
        pass


def send(chat_id, *args, **kwargs):
    msg = notify(chat_id, *args, **kwargs)
    if isinstance(kwargs.get("reply_markup"), ReplyKeyboardMarkup):
        # پیام حامل کیبورد پایین فقط وقتی کیبورد جدید می‌آید پاک می‌شود
        if chat_id in keyboards:
            delete(chat_id, keyboards[chat_id])
        keyboards[chat_id] = msg.message_id
    elif chat_id == getattr(current, "cid", None):
        screens.setdefault(chat_id, []).append(msg.message_id)
    return msg


bot.send_message = send


def clear(cid):
    current.cid = cid
    for mid in screens.pop(cid, []):
        delete(cid, mid)


def back(data, text="🔙 بازگشت"):
    return (text, data)


HOME = back("home", "🏠 منوی اصلی")


# ---------- دیتابیس ----------
def q(sql, args=()):
    con = sqlite3.connect("panel_bot.db", timeout=20)
    try:
        with con:
            cur = con.execute(sql, args)
            return cur.fetchall(), cur.lastrowid, cur.rowcount
    finally:
        con.close()


def one(sql, args=()):
    rows = q(sql, args)[0]
    return rows[0] if rows else None


for table in (
    "panels(id INTEGER PRIMARY KEY, name TEXT, role_id INTEGER, per_gb INTEGER)",
    "plans(id INTEGER PRIMARY KEY, panel_id INTEGER, gb INTEGER, price INTEGER)",
    "orders(id INTEGER PRIMARY KEY, user_id INTEGER, panel_id INTEGER, gb INTEGER,"
    " price INTEGER, status TEXT, username TEXT)",
    "settings(key TEXT PRIMARY KEY, value TEXT)",
    "users(id INTEGER PRIMARY KEY, name TEXT, balance INTEGER DEFAULT 0)",
    "topups(id INTEGER PRIMARY KEY, user_id INTEGER, amount INTEGER, status TEXT)",
):
    q("CREATE TABLE IF NOT EXISTS " + table)
if "created" not in [c[1] for c in q("PRAGMA table_info(orders)")[0]]:
    q("ALTER TABLE orders ADD COLUMN created TEXT")


q("CREATE TABLE IF NOT EXISTS servers(id INTEGER PRIMARY KEY, url TEXT, user TEXT, password TEXT)")
for table in ("panels", "orders"):
    if "server_id" not in [c[1] for c in q(f"PRAGMA table_info({table})")[0]]:
        q(f"ALTER TABLE {table} ADD COLUMN server_id INTEGER")
old = dict(q("SELECT key, value FROM settings WHERE key IN ('url','user','password')")[0])
if len(old) == 3:
    sid = q("INSERT INTO servers(url,user,password) VALUES(?,?,?)",
            (old["url"], old["user"], old["password"]))[1]
    q("UPDATE panels SET server_id=?", (sid,))
    q("UPDATE orders SET server_id=?", (sid,))
    q("DELETE FROM settings WHERE key IN ('url','user','password')")


def server(sid):
    return one("SELECT url, user, password FROM servers WHERE id=?", (sid,))


def host(url):
    return url.split("//", 1)[-1]


def size(gb):
    return f"{gb // 1000} ترا" if gb >= 1000 and gb % 1000 == 0 else f"{gb} گیگ"


q("CREATE TABLE IF NOT EXISTS history(id INTEGER PRIMARY KEY, user_id INTEGER,"
  " amount INTEGER, title TEXT, created TEXT)")


def setting(key, default=""):
    row = one("SELECT value FROM settings WHERE key=?", (key,))
    return row[0] if row else default


def set_setting(key, value):
    q("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, value))


def add_user(user):
    q("INSERT OR IGNORE INTO users(id) VALUES(?)", (user.id,))
    q("UPDATE users SET name=? WHERE id=?", (user.username or user.first_name, user.id))


def balance(uid):
    row = one("SELECT balance FROM users WHERE id=?", (uid,))
    return row[0] if row else 0


def style_of(data):
    if data.startswith(("pay:", "m_pay:", "top", "m_vol:", "a_ok:")):
        return "success"
    if data.startswith(("m_del", "m_off:", "a_no:", "a_del", "a_off:", "a_dp:")):
        return "danger"
    if data.startswith(("p:", "b:", "c:", "mine:", "amt:", "t:", "m_new:", "w_name:")):
        return "primary"
    return None


def kb(*buttons):
    m = InlineKeyboardMarkup(row_width=1)
    for row in buttons:
        items = []
        for text, data in (row if isinstance(row, list) else [row]):
            style = style_of(data)
            items.append(Btn(text, callback_data=data, **({"style": style} if style else {})))
        m.row(*items)
    return m


def card(title, body=""):
    # خط جداکننده پیام را پهن می‌کند تا دکمه‌ها هم بزرگ شوند
    return f"<b>{title}</b>\n{LINE}\n" + (f"{body}\n{LINE}" if body else "")


def record(uid, amount, title):
    q("INSERT INTO history(user_id,amount,title,created) VALUES(?,?,?,?)",
      (uid, amount, title, datetime.now().strftime("%m-%d %H:%M")))


def number(text):
    return int((text or "").replace(",", "").replace("٬", "").strip())


# ---------- PasarGuard ----------
def login(url, user, password):
    r = requests.post(f"{url}/api/admin/token",
                      data={"username": user, "password": password}, timeout=20)
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def api(sid, method, path, **kwargs):
    row = server(sid)
    if not row:
        raise RuntimeError("پنل وصل نیست.")
    url, user, password = row
    headers = login(url, user, password)
    r = requests.request(method, url + path, headers=headers, timeout=20, **kwargs)
    if not r.ok:
        raise RuntimeError(f"{r.status_code}: {r.text[:300]}")
    return r.json()


def get_roles(sid):
    data = api(sid, "GET", "/api/admin-roles/simple")
    roles = data if isinstance(data, list) else data["roles"]
    return [x for x in roles
            if x["id"] != 1 and x["name"].lower() not in ("owner", "administrator")]


def make_password():
    groups = [string.ascii_lowercase, string.ascii_uppercase, string.digits, "!@#%*"]
    chars = [secrets.choice(g) for g in groups for _ in range(4)]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def create_admin(sid, username, role_id, gb):
    password = make_password()
    api(sid, "POST", "/api/admin", json={"username": username, "password": password,
                                    "role_id": role_id, "data_limit": gb * GB})
    return password


def usage_text(sid, username):
    try:
        data = api(sid, "GET", "/api/admins", params={"username": username})
        admins = data if isinstance(data, list) else data["admins"]
        a = next(x for x in admins if x["username"] == username)
        used = a["used_traffic"] / GB
        limit = (a.get("data_limit") or 0) / GB
        return f"📊 مصرف: {used:.1f} از {limit:.0f} گیگ\n👥 کاربران: {a.get('total_users', '-')}"
    except Exception:
        return "📊 مصرف: در دسترس نیست"


def connection_status(sid):
    row = server(sid)
    if not row:
        return "🔴 این اتصال وجود ندارد."
    text = f"🌐 {html.escape(row[0])}\n👤 <code>{html.escape(row[1])}</code>\n"
    try:
        me = api(sid, "GET", "/api/admin")
    except Exception as e:
        return text + f"\n🔴 اتصال برقرار نیست:\n{html.escape(str(e))}"
    role = me.get("role") or {}
    admins = (role.get("permissions") or {}).get("admins") or {}
    if role.get("is_owner") or admins.get("create"):
        can = "✅ دارد"
    elif role:
        can = "❌ ندارد (با این حساب نمی‌شود پنل فروخت)"
    else:
        can = "❔ نامشخص"
    return (text + f"\n🟢 وصل است\n🎭 نقش: {html.escape(str(role.get('name', '-')))}"
                   f"\n🛠 اجازه ساخت پنل: {can}")


# ---------- منو و ورودی ----------
def main_menu(uid):
    m = ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    m.add(BUY)
    m.add(TEST, MINE)
    m.add(WALLET)
    m.add(HELP, SUPPORT)
    if uid == ADMIN_ID:
        m.add(SUPER)
    return m


def ask(chat_id, text, handler, *args, to=None):
    msg = bot.send_message(chat_id, text, reply_markup=kb(to) if to else None)
    bot.register_next_step_handler(msg, step, handler, args)


def step(m, handler, args):
    # اگر وسط کار دکمه منو یا /start زده شد، همان اجرا شود
    if m.text and (m.text.startswith("/") or m.text in MENU):
        return on_menu(m)
    clear(m.chat.id)
    handler(m, *args)
    delete(m.chat.id, m.message_id)


@bot.message_handler(func=lambda m: m.chat.type == "private")
def on_menu(m):
    uid, cid, text = m.from_user.id, m.chat.id, m.text
    add_user(m.from_user)
    clear(cid)
    delete(cid, m.message_id)
    if text == BUY:
        buy_menu(cid)
    elif text == TEST:
        make_tests(cid, uid)
    elif text == HELP:
        help_menu(cid)
    elif text == WALLET:
        wallet_menu(cid, uid)
    elif text == MINE:
        order_list(cid, "status='done' AND user_id=?", (uid,), "mine")
    elif text == SUPPORT:
        support = setting("support")
        if not support:
            return bot.send_message(cid, "پشتیبانی هنوز تنظیم نشده.", reply_markup=kb(HOME))
        markup = InlineKeyboardMarkup(row_width=1)
        markup.add(Btn("💬 پیام به پشتیبانی", url=f"https://t.me/{support}"),
                   Btn(HOME[0], callback_data=HOME[1]))
        bot.send_message(cid, "برای ارتباط با پشتیبانی بزن:", reply_markup=markup)
    elif text == SUPER and uid == ADMIN_ID:
        admin_menu(cid)
    elif text in ADMIN_BUTTONS and uid == ADMIN_ID:
        bot.clear_step_handler_by_chat_id(cid)
        admin_click(cid, ADMIN_BUTTONS[text], "")
    elif text == USER_MODE:
        bot.send_message(cid, "حالت کاربر 👤", reply_markup=main_menu(uid))
    else:
        bot.send_message(cid, "سلام 👋 از منو انتخاب کن:", reply_markup=main_menu(uid))


def buy_menu(cid):
    rows = q("SELECT id, name FROM panels")[0]
    bot.send_message(cid, card("🛒 خرید پنل نمایندگی",
                               "⚡ تحویل آنی یوزر و رمز\n👥 ساخت کاربر داخل همین ربات\n\n"
                               "👇 پنل مورد نظرت را انتخاب کن" if rows else "فعلاً پنلی برای فروش نیست."),
                     reply_markup=kb(*[(f"🌩 {n}", f"p:{i}") for i, n in rows], HOME))


def wallet_menu(cid, uid):
    count = one("SELECT COUNT(*) FROM orders WHERE user_id=? AND status='done'", (uid,))[0]
    bot.send_message(cid, card("👛 کیف پول من",
                               f"💰 موجودی: <b>{balance(uid):,}</b> تومان\n"
                               f"📂 پنل‌های فعال: {count}\n🆔 شناسه: <code>{uid}</code>"),
                     reply_markup=kb(("➕ افزایش موجودی", "top"), ("📜 تاریخچه تراکنش‌ها", "hist"), HOME))


def history_menu(cid, uid):
    rows = q("SELECT amount, title, created FROM history WHERE user_id=? ORDER BY id DESC LIMIT 10",
             (uid,))[0]
    lines = [f"{'🟢' if a > 0 else '🔴'} <b>{a:+,}</b> ┃ {t}\n      <i>{d}</i>" for a, t, d in rows]
    bot.send_message(cid, card("📜 ۱۰ تراکنش آخر", "\n".join(lines) or "هنوز تراکنشی نداری."),
                     reply_markup=kb(back("wallet")))


def topup_menu(cid):
    bot.send_message(cid, card("➕ افزایش موجودی", "یکی از مبلغ‌ها را بزن یا مبلغ دلخواه بده."),
                     reply_markup=kb(*[(f"💵 {a:,} تومان", f"amt:{a}") for a in
                                       (100_000, 200_000, 500_000, 1_000_000)],
                                     ("✏️ مبلغ دلخواه", "amt:0"), back("wallet")))


def help_menu(cid):
    bot.send_message(cid, card("📖 راهنمای ربات",
        "1️⃣ <b>شارژ:</b> کیف پول ← افزایش موجودی ← واریز و ارسال رسید\n\n"
        "2️⃣ <b>خرید:</b> خرید پنل نمایندگی ← انتخاب پنل و حجم ← پرداخت\n\n"
        "3️⃣ <b>ورود:</b> پنل‌های من ← یوزر، رمز و دکمه ورود\n\n"
        "4️⃣ <b>ساخت کاربر:</b> داخل پنل ← اسم، حجم و روز\n\n"
        "🧪 قبل از خرید می‌توانی اکانت تست بگیری."), reply_markup=kb(HOME))


def order_list(cid, where, args, key):
    rows = q(f"SELECT id, username, gb FROM orders WHERE {where} ORDER BY id DESC LIMIT 30", args)[0]
    if not rows:
        return bot.send_message(cid, "هنوز پنلی ثبت نشده.", reply_markup=kb(HOME))
    bot.send_message(cid, card("📂 پنل‌های من" if key == "mine" else "🗂 پنل‌های مشتریان",
                               f"تعداد: {len(rows)}\n👇 برای دیدن جزئیات روی پنل بزن"),
                     reply_markup=kb(*[(f"💠 {u} ┃ {size(gb)}", f"{key}:{i}") for i, u, gb in rows],
                                     *([back("home")] if key == "mine" else [])))


def order_detail(cid, oid, owner=None):
    row = one("""SELECT o.user_id, o.username, o.gb, o.price, o.created, p.name, u.name, o.server_id
                 FROM orders o LEFT JOIN panels p ON p.id=o.panel_id
                 LEFT JOIN users u ON u.id=o.user_id
                 WHERE o.id=? AND o.status='done'""", (oid,))
    if not row or (owner and row[0] != owner):
        return
    uid, username, gb, price, created, panel, name, sid = row
    url = (server(sid) or ("-",))[0]
    text = (f"🧾 سفارش #{oid}\n📦 {html.escape(panel or 'حذف شده')} - {gb} گیگ\n"
            f"👤 <code>{username}</code>\n🌐 {html.escape(url)}/dashboard/\n"
            f"💰 {price:,} تومان\n📅 {created or '-'}\n{usage_text(sid, username)}")
    if not owner:
        text += f"\n\nخریدار: {html.escape(name or '-')} (<code>{uid}</code>)"
    bot.send_message(cid, text, reply_markup=None if owner else kb(back("a_orders")))


# ---------- خرید ----------
def show_plans(cid, pid):
    panel = one("SELECT per_gb, name FROM panels WHERE id=?", (pid,))
    if not panel:
        return
    rows = q("SELECT id, gb, price FROM plans WHERE panel_id=? ORDER BY gb", (pid,))[0]
    buttons = [(f"💎 {size(gb)} ┃ {price:,} تومان", f"b:{i}") for i, gb, price in rows]
    if panel[0] > 0:
        buttons.append(("✏️ حجم دلخواه", f"c:{pid}"))
    body = "📦 حجم مورد نظرت را انتخاب کن" if buttons else "هنوز پلنی برای این پنل ثبت نشده."
    bot.send_message(cid, card(f"🌩 {html.escape(panel[1])}", body),
                     reply_markup=kb(*buttons, back("buy")))


def invoice(cid, uid, pid, gb, price):
    oid = q("INSERT INTO orders(user_id,panel_id,gb,price,status) VALUES(?,?,?,?,'new')",
            (uid, pid, gb, price))[1]
    bot.send_message(cid, card("🧾 پیش‌فاکتور", f"📦 حجم: {size(gb)}\n💰 مبلغ: <b>{price:,}</b> تومان\n"
                                                 f"👛 موجودی تو: {balance(uid):,} تومان"),
                     reply_markup=kb(("✅ پرداخت از کیف پول", f"pay:{oid}"), back(f"p:{pid}")))


def custom_gb(m, pid):
    try:
        gb = number(m.text)
        assert 1 <= gb <= 100_000
    except (ValueError, AssertionError):
        return ask(m.chat.id, "فقط عدد بفرست (گیگ).", custom_gb, pid, to=back(f"p:{pid}"))
    row = one("SELECT per_gb FROM panels WHERE id=?", (pid,))
    if row and row[0] > 0:
        invoice(m.chat.id, m.from_user.id, pid, gb, gb * row[0])


def pay(cid, uid, oid):
    row = one("""SELECT o.gb, o.price, p.role_id, p.server_id FROM orders o JOIN panels p ON p.id=o.panel_id
                 WHERE o.id=? AND o.user_id=?""", (oid, uid))
    # قفل سفارش: دو بار زدن، دو پنل نمی‌سازد
    if not row or not q("UPDATE orders SET status='processing' WHERE id=? AND status='new'", (oid,))[2]:
        return
    gb, price, role_id, sid = row
    if not q("UPDATE users SET balance=balance-? WHERE id=? AND balance>=?", (price, uid, price))[2]:
        q("UPDATE orders SET status='new' WHERE id=?", (oid,))
        return bot.send_message(cid, "موجودی کافی نیست. اول کیف پول را شارژ کن.",
                                reply_markup=kb(("➕ افزایش موجودی", "top"), HOME))
    record(uid, -price, f"خرید پنل {size(gb)}")
    username = "rs" + secrets.token_hex(4)
    try:
        password = create_admin(sid, username, role_id, gb)
    except Exception as e:
        q("UPDATE users SET balance=balance+? WHERE id=?", (price, uid))
        q("UPDATE orders SET status='failed' WHERE id=?", (oid,))
        record(uid, price, "برگشت وجه")
        notify(ADMIN_ID, f"خطا در ساخت {username} (سفارش #{oid}):\n{html.escape(str(e))}")
        return bot.send_message(cid, "ساخت پنل انجام نشد و مبلغ به کیف پولت برگشت.")
    q("UPDATE orders SET status='done', username=?, password=?, created=?, server_id=? WHERE id=?",
      (username, password, datetime.now().strftime("%Y-%m-%d %H:%M"), sid, oid))
    bot.send_message(cid, f"✅ پنل شما ساخته شد\n\n🌐 {html.escape(server(sid)[0])}/dashboard/\n"
                          f"👤 <code>{username}</code>\n🔑 <code>{password}</code>\n📦 {gb} گیگ\n\n"
                          "یوزر و رمز همیشه در «پنل‌های من» هست.",
                     reply_markup=kb(("📂 رفتن به پنل", f"mine:{oid}")))
    notify(ADMIN_ID, f"💰 فروش جدید: #{oid} - {gb} گیگ - {price:,} تومان")


# ---------- کیف پول ----------
def topup_amount(m):
    try:
        amount = number(m.text)
        assert 1000 <= amount <= 1_000_000_000
    except (ValueError, AssertionError):
        return ask(m.chat.id, "مبلغ را به تومان و فقط عدد بفرست (حداقل ۱٬۰۰۰).", topup_amount, to=back("wallet"))
    start_topup(m.chat.id, amount)


def start_topup(cid, amount):
    number_text = setting("card", os.environ.get("CARD", "شماره کارت تنظیم نشده (حالت تست)"))
    ask(cid, card("💳 واریز", f"💰 مبلغ: <b>{amount:,}</b> تومان\n\n{html.escape(number_text)}\n\n"
                             "📸 بعد از واریز، عکس رسید را بفرست."),
        topup_receipt, amount, to=back("top"))


def topup_receipt(m, amount):
    if not m.photo:
        return ask(m.chat.id, "فقط عکس رسید را بفرست.", topup_receipt, amount, to=back("top"))
    tid = q("INSERT INTO topups(user_id,amount,status) VALUES(?,?,'review')",
            (m.from_user.id, amount))[1]
    notify_photo(ADMIN_ID, m.photo[-1].file_id,
                   caption=f"شارژ #{tid}\nکاربر: {m.from_user.id}\nمبلغ: {amount:,} تومان",
                   reply_markup=kb(("✅ تایید", f"a_ok:{tid}"), ("❌ رد", f"a_no:{tid}")))
    bot.send_message(m.chat.id, "رسید ثبت شد، منتظر تایید باش ⏳", reply_markup=kb(HOME))


def review(tid, approve):
    status = "done" if approve else "rejected"
    con = sqlite3.connect("panel_bot.db", timeout=20)
    try:
        with con:  # تایید و واریز در یک تراکنش
            if not con.execute("UPDATE topups SET status=? WHERE id=? AND status='review'",
                               (status, tid)).rowcount:
                return
            uid, amount = con.execute("SELECT user_id, amount FROM topups WHERE id=?",
                                      (tid,)).fetchone()
            if approve:
                con.execute("UPDATE users SET balance=balance+? WHERE id=?", (amount, uid))
    finally:
        con.close()
    if approve:
        record(uid, amount, "شارژ کیف پول")
    bot.send_message(uid, f"✅ کیف پولت {amount:,} تومان شارژ شد." if approve
                     else "❌ رسید شارژ تایید نشد.")
    notify(ADMIN_ID, f"شارژ #{tid} {'تایید' if approve else 'رد'} شد.")


# ---------- سوپر ادمین ----------
def admin_menu(cid):
    m = ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    buttons = list(ADMIN_BUTTONS)
    plans, wallet, orders, support, card_no, connect, tests = buttons
    m.add(plans)
    m.add(orders, wallet)
    m.add(tests, support)
    m.add(connect, card_no)
    m.add(USER_MODE)
    bot.send_message(cid, "👑 پنل مدیریت:", reply_markup=m)


def wallet_user(m):
    try:
        uid = number(m.text)
    except ValueError:
        return bot.send_message(m.chat.id, "آیدی عددی معتبر نبود.")
    row = one("SELECT name, balance FROM users WHERE id=?", (uid,))
    if not row:
        return bot.send_message(m.chat.id, "این کاربر هنوز ربات را استارت نکرده.")
    ask(m.chat.id, f"{html.escape(row[0] or '-')}\nموجودی: {row[1]:,} تومان\n\n"
                   "مبلغ تغییر را بفرست (برای کم کردن: ‎-50000):", wallet_change, uid)


def wallet_change(m, uid):
    try:
        amount = number(m.text)
    except ValueError:
        return bot.send_message(m.chat.id, "عدد معتبر نبود.")
    if not q("UPDATE users SET balance=balance+? WHERE id=? AND balance+?>=0",
             (amount, uid, amount))[2]:
        return bot.send_message(m.chat.id, "موجودی نمی‌تواند منفی شود.")
    record(uid, amount, "تغییر توسط مدیریت")
    bot.send_message(m.chat.id, f"✅ موجودی جدید: {balance(uid):,} تومان")


def save_support(m):
    username = (m.text or "").strip().replace("https://t.me/", "").lstrip("@")
    if not (4 <= len(username) <= 32 and username.isascii() and username.replace("_", "").isalnum()):
        return bot.send_message(m.chat.id, "یوزرنیم معتبر نبود. مثال: @MySupport")
    set_setting("support", username)
    bot.send_message(m.chat.id, f"✅ پشتیبانی: @{username}")


def save_card(m):
    if m.text:
        set_setting("card", m.text.strip())
        bot.send_message(m.chat.id, "✅ ذخیره شد.")


def conn_url(m):
    url = (m.text or "").strip().rstrip("/").removesuffix("/dashboard")
    if not url.startswith(("https://", "http://")):
        return bot.send_message(m.chat.id, "آدرس باید با https:// شروع شود.")
    ask(m.chat.id, "یوزرنیم ادمین پنل:", conn_user, url)


def conn_user(m, url):
    ask(m.chat.id, "رمز ادمین پنل:", conn_pass, url, (m.text or "").strip())


def conn_pass(m, url, user):
    try:
        bot.delete_message(m.chat.id, m.message_id)
    except Exception:
        pass
    try:
        login(url, user, m.text)
    except Exception as e:
        return bot.send_message(m.chat.id, f"❌ وصل نشد:\n{html.escape(str(e))}")
    row = one("SELECT id FROM servers WHERE url=? AND user=?", (url, user))
    if row:
        q("UPDATE servers SET password=? WHERE id=?", (m.text, row[0]))
    else:
        q("INSERT INTO servers(url,user,password) VALUES(?,?,?)", (url, user, m.text))
    bot.send_message(m.chat.id, "✅ پنل وصل شد.")


def server_buttons(prefix):
    rows = q("SELECT id, url, user FROM servers")[0]
    return [(f"🌐 {host(url)} ({user})", f"{prefix}:{i}") for i, url, user in rows]


def pick_role(cid):
    try:
        roles = get_roles(pending[cid]["sid"])
        assert roles, "در پنل یک نقش محدود (مثل operator) بساز."
    except Exception as e:
        return bot.send_message(cid, f"❌ دریافت نقش‌ها نشد. {html.escape(str(e))}")
    bot.send_message(cid, "خریدارها چه نقشی بگیرند؟",
                     reply_markup=kb(*[(x["name"], f"a_role:{x['id']}") for x in roles]))


def save_name(m):
    if not m.text or m.chat.id not in pending:
        return bot.send_message(m.chat.id, "لغو شد.")
    pending[m.chat.id]["name"] = m.text.strip()[:40]
    pick_role(m.chat.id)


def panel_screen(cid, pid):
    row = one("SELECT name, per_gb, server_id, test_mb, test_hours FROM panels WHERE id=?", (pid,))
    if not row:
        return
    name, per_gb, sid, mb, hours = row
    count = one("SELECT COUNT(*) FROM plans WHERE panel_id=?", (pid,))[0]
    url = (server(sid) or ("وصل نیست",))[0]
    bot.send_message(cid, card(f"📦 {html.escape(name)}",
                               f"🌐 {html.escape(host(url))}\n💎 تعداد پلن: {count}\n"
                               f"✏️ حجم دلخواه: {f'هر گیگ {per_gb:,} تومان' if per_gb else 'خاموش'}\n"
                               f"🧪 تست: {f'{mb_text(mb)} / {hours} ساعت' if mb else 'خاموش'}"),
                     reply_markup=kb(("💎 پلن‌ها و قیمت‌ها", f"a_list:{pid}"),
                                     [("✏️ حجم دلخواه", f"a_pg:{pid}"), ("🧪 تست", f"a_test:{pid}")],
                                     ("⚙️ تنظیمات", f"a_set:{pid}"), back("a_plans")))


def plans_screen(cid, pid):
    rows = q("SELECT id, gb, price FROM plans WHERE panel_id=? ORDER BY gb", (pid,))[0]
    lines = "\n".join(f"• {size(g)}: <b>{p:,}</b> تومان" for _, g, p in rows) or "هنوز پلنی نیست."
    deletes = [(f"🗑 {size(g)}", f"a_dp:{i}") for i, g, _ in rows]
    bot.send_message(cid, card("💎 پلن‌ها و قیمت‌ها", lines + "\n\nبرای افزودن یا تغییر قیمت بزن:"),
                     reply_markup=kb([(f"➕ {size(g)}", f"a_pl:{pid}-{g}") for g in (200, 500, 1000)],
                                     ("➕ حجم دیگر", f"a_other:{pid}"),
                                     *[deletes[i:i + 2] for i in range(0, len(deletes), 2)],
                                     back(f"a_panel:{pid}")))


def settings_screen(cid, pid):
    bot.send_message(cid, card("⚙️ تنظیمات پنل فروشی"), reply_markup=kb(
        ("✏️ تغییر اسم", f"a_ren:{pid}"), ("🔌 تغییر سرور و نقش", f"a_change:{pid}"),
        ("❌ حذف این پنل", f"a_del:{pid}"), back(f"a_panel:{pid}")))


def save_rename(m, pid):
    if m.text:
        q("UPDATE panels SET name=? WHERE id=?", (m.text.strip()[:40], pid))
    panel_screen(m.chat.id, pid)


def store_plan(cid, pid, gb, price):
    q("DELETE FROM plans WHERE panel_id=? AND gb=?", (pid, gb))
    q("INSERT INTO plans(panel_id,gb,price) VALUES(?,?,?)", (pid, gb, price))
    plans_screen(cid, pid)


def save_price(m, pid, gb):
    try:
        price = number(m.text)
        assert price > 0
    except (ValueError, AssertionError):
        return ask(m.chat.id, "قیمت را فقط عدد و به تومان بفرست.", save_price, pid, gb)
    store_plan(m.chat.id, pid, gb, price)


def save_size(m, pid):
    try:
        gb = number(m.text)
        assert 1 <= gb <= 100_000
    except (ValueError, AssertionError):
        return ask(m.chat.id, "حجم را فقط عدد و به گیگ بفرست.", save_size, pid)
    ask(m.chat.id, f"قیمت {size(gb)} (تومان):", save_price, pid, gb)


def save_per_gb(m, pid):
    try:
        price = number(m.text)
        assert price >= 0
    except (ValueError, AssertionError):
        return bot.send_message(m.chat.id, "عدد معتبر نبود.")
    q("UPDATE panels SET per_gb=? WHERE id=?", (price, pid))
    panel_screen(m.chat.id, pid)


def admin_click(cid, key, val):
    prompts = {
        "a_wallet": ("آیدی عددی کاربر را بفرست:", wallet_user),
        "a_support": ("آیدی پشتیبانی را بفرست (مثال: @MySupport):", save_support),
        "a_card": ("شماره کارت و نام صاحب کارت:", save_card),
        "a_newconn": ("آدرس پنل (مثال: https://panel.example.com:8000):", conn_url),
    }
    if key in prompts:
        ask(cid, *prompts[key])
    elif key == "a_connect":
        bot.send_message(cid, "🔌 پنل‌های وصل‌شده:" if server_buttons("a_server")
                         else "🔴 هیچ پنلی وصل نیست.",
                         reply_markup=kb(*server_buttons("a_server"), ("➕ اتصال پنل", "a_newconn")))
    elif key == "a_server":
        bot.send_message(cid, connection_status(int(val)), reply_markup=kb(
            ("🔍 بررسی دوباره", f"a_server:{val}"), ("⛔ قطع اتصال", f"a_off:{val}"), back("a_connect")))
    elif key == "a_off":
        if one("SELECT 1 FROM panels WHERE server_id=?", (int(val),)):
            return bot.send_message(cid, "اول سرور پنل‌های فروشی که از این استفاده می‌کنند را عوض کن.")
        q("DELETE FROM servers WHERE id=?", (int(val),))
        bot.send_message(cid, "قطع شد.")
    elif key == "a_tests":
        tests_admin(cid)
    elif key == "a_test":
        bot.send_message(cid, "اکانت تست این پنل:", reply_markup=kb(
            ("✏️ تنظیم حجم و مدت", f"a_tset:{val}"), ("⛔ خاموش کردن", f"a_toff:{val}"),
            ("♻️ اجازه دوباره به همه", f"a_treset:{val}"), back(f"a_panel:{val}")))
    elif key == "a_tset":
        ask(cid, "حجم تست؟ (مثال: 500 مگ یا 1 گیگ)", save_test_size, int(val))
    elif key == "a_toff":
        q("UPDATE panels SET test_mb=0 WHERE id=?", (int(val),))
        tests_admin(cid)
    elif key == "a_treset":
        q("DELETE FROM tests WHERE panel_id=?", (int(val),))
        bot.send_message(cid, "✅ همه می‌توانند دوباره تست بگیرند.")
    elif key == "a_plans":
        rows = q("SELECT id, name FROM panels")[0]
        bot.send_message(cid, card("📦 پلن‌های نمایندگی", "پنل فروشی را انتخاب کن:"), reply_markup=kb(
            *[(f"🛠 {n}", f"a_panel:{i}") for i, n in rows], ("➕ پنل فروشی جدید", "a_new")))
    elif key in ("a_new", "a_change"):
        if not server_buttons("a_use"):
            return bot.send_message(cid, "اول از «🔌 اتصال پنل» یک پنل وصل کن.")
        pending[cid] = {"pid": int(val) if val else None}
        bot.send_message(cid, "از کدام پنل استفاده کند؟", reply_markup=kb(*server_buttons("a_use")))
    elif key == "a_use" and cid in pending:
        pending[cid]["sid"] = int(val)
        if pending[cid]["pid"]:
            pick_role(cid)
        else:
            ask(cid, "اسم این پنل فروشی؟ (مثال: مولتی لوکیشن مستقیم)", save_name)
    elif key == "a_role" and cid in pending and "sid" in pending[cid]:
        data = pending.pop(cid)
        pid = data["pid"]
        if pid:
            q("UPDATE panels SET server_id=?, role_id=?, group_id=NULL WHERE id=?", (data["sid"], int(val), pid))
        else:
            pid = q("INSERT INTO panels(name,role_id,per_gb,server_id) VALUES(?,?,0,?)",
                    (data["name"], int(val), data["sid"]))[1]
        panel_screen(cid, pid)
    elif key == "a_panel":
        panel_screen(cid, int(val))
    elif key == "a_list":
        plans_screen(cid, int(val))
    elif key == "a_set":
        settings_screen(cid, int(val))
    elif key == "a_ren":
        ask(cid, "اسم جدید:", save_rename, int(val), to=back(f"a_set:{val}"))
    elif key == "a_pl":
        pid, gb = map(int, val.split("-"))
        ask(cid, f"قیمت {size(gb)} (تومان):", save_price, pid, gb, to=back(f"a_list:{pid}"))
    elif key == "a_other":
        ask(cid, "چند گیگ؟", save_size, int(val), to=back(f"a_list:{val}"))
    elif key == "a_pg":
        ask(cid, "قیمت هر گیگ برای حجم دلخواه (۰ = خاموش):", save_per_gb, int(val), to=back(f"a_panel:{val}"))
    elif key == "a_dp":
        row = one("SELECT panel_id FROM plans WHERE id=?", (int(val),))
        if row:
            q("DELETE FROM plans WHERE id=?", (int(val),))
            plans_screen(cid, row[0])
    elif key == "a_del":
        bot.send_message(cid, "این پنل فروشی و پلن‌هایش حذف شود؟", reply_markup=kb(
            ("🗑 بله، حذف کن", f"a_del2:{val}"), back(f"a_set:{val}")))
    elif key == "a_del2":
        q("DELETE FROM plans WHERE panel_id=?", (int(val),))
        q("DELETE FROM panels WHERE id=?", (int(val),))
        bot.send_message(cid, "حذف شد.", reply_markup=kb(back("a_plans")))
    elif key == "a_orders":
        order_list(cid, "status='done'", (), "a_order")
    elif key == "a_order":
        order_detail(cid, int(val))
    elif key in ("a_ok", "a_no"):
        review(int(val), key == "a_ok")


# ---------- اکانت تست ----------
q("CREATE TABLE IF NOT EXISTS tests(user_id INTEGER, panel_id INTEGER, PRIMARY KEY(user_id, panel_id))")


def mb_text(mb):
    return f"{mb / 1024:g} گیگ" if mb >= 1024 else f"{mb} مگ"


def parse_mb(text):
    t = (text or "").strip().lower().replace("٫", ".").replace(" ", "")
    for suffix, factor in (("گیگ", 1024), ("مگ", 1), ("gb", 1024), ("mb", 1), ("g", 1024), ("m", 1)):
        if t.endswith(suffix):
            mb = int(float(t[:-len(suffix)]) * factor)
            if 1 <= mb <= 100 * 1024:
                return mb
    raise ValueError


def make_tests(cid, uid):
    rows = q("SELECT id, name, server_id, test_mb, test_hours FROM panels WHERE test_mb>0")[0]
    if not rows:
        return bot.send_message(cid, "فعلاً اکانت تست فعال نیست.", reply_markup=kb(back("home")))
    made = failed = 0
    for pid, panel, sid, mb, hours in rows:
        # اول ثبت می‌شود تا با دو بار زدن، دو تست ساخته نشود
        if not q("INSERT OR IGNORE INTO tests VALUES(?,?)", (uid, pid))[2]:
            continue
        try:
            data = api(sid, "GET", "/api/groups/simple")
            groups = data if isinstance(data, list) else data["groups"]
            name = "test" + secrets.token_hex(4)
            user = api(sid, "POST", "/api/user", json={
                "username": name, "data_limit": mb * 1024 ** 2, "status": "active",
                "group_ids": [g["id"] for g in groups],
                "expire": (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()})
        except Exception as e:
            q("DELETE FROM tests WHERE user_id=? AND panel_id=?", (uid, pid))
            notify(ADMIN_ID, f"خطا در اکانت تست:\n{html.escape(str(e)[:500])}")
            failed += 1
            continue
        send_config(cid, sid, user, f"🧪 تست {html.escape(panel)}\n📦 {mb_text(mb)} ┃ ⏳ {hours} ساعت", None)
        made += 1
    if failed:
        note = "❌ ساخت بعضی تست‌ها انجام نشد. بعداً دوباره امتحان کن."
    elif made:
        note = f"✅ {made} اکانت تست ساخته شد."
    else:
        note = "قبلاً اکانت تست گرفته‌ای."
    bot.send_message(cid, note, reply_markup=kb(back("home")))


def send_config(cid, sid, user, title, markup):
    link = user.get("subscription_url", "")
    if link.startswith("/"):
        link = server(sid)[0] + link
    text = f"{title}\n\n🔗 لینک ساب:\n<code>{html.escape(link)}</code>"
    if qrcode and link:
        image = io.BytesIO()
        qrcode.make(link).save(image, "PNG")
        image.seek(0)
        if len(text) <= 1000:
            return notify_photo(cid, image, caption=text, reply_markup=markup)
        notify_photo(cid, image)
    notify(cid, text, reply_markup=markup)


def tests_admin(cid):
    rows = q("SELECT id, name, test_mb, test_hours FROM panels")[0]
    bot.send_message(cid, "🧪 تست کدام پنل؟" if rows else "اول یک پنل فروشی بساز.", reply_markup=kb(
        *[(f"{n} ┃ " + (f"{mb_text(mb)} / {h} ساعت" if mb else "خاموش"), f"a_test:{i}")
          for i, n, mb, h in rows]))


def save_test_size(m, pid):
    try:
        mb = parse_mb(m.text)
    except ValueError:
        return ask(m.chat.id, "مثلاً بنویس: 500 مگ یا 1 گیگ", save_test_size, pid)
    ask(m.chat.id, "مدت تست چند ساعت باشد؟", save_test_hours, pid, mb)


def save_test_hours(m, pid, mb):
    try:
        hours = number(m.text)
        assert 1 <= hours <= 720
    except (ValueError, AssertionError):
        return ask(m.chat.id, "عدد بین ۱ تا ۷۲۰ بفرست.", save_test_hours, pid, mb)
    q("UPDATE panels SET test_mb=?, test_hours=? WHERE id=?", (mb, hours, pid))
    tests_admin(m.chat.id)


# ---------- مدیریت پنل توسط خریدار ----------
lock = threading.Lock()  # جلوگیری از تغییر هم‌زمان حجم
for table, column, kind in (("panels", "group_id", "INTEGER"), ("orders", "password", "TEXT"), ("panels", "test_mb", "INTEGER"),
                            ("panels", "test_hours", "INTEGER"), ("orders", "warned", "INTEGER DEFAULT 0")):
    if column not in [c[1] for c in q(f"PRAGMA table_info({table})")[0]]:
        q(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")


def by_name(sid, method, kind, username, suffix="", **kwargs):
    # نسخه‌های جدید مسیر by-username دارند و قدیمی‌ها مسیر مستقیم
    try:
        return api(sid, method, f"/api/{kind}/by-username/{username}{suffix}", **kwargs)
    except RuntimeError as e:
        if not str(e).startswith(("404", "405")):
            raise
        return api(sid, method, f"/api/{kind}/{username}{suffix}", **kwargs)


def my_order(oid, uid):
    row = one("""SELECT o.username, o.gb, o.server_id, o.panel_id, p.name, o.created, o.password
                 FROM orders o LEFT JOIN panels p ON p.id=o.panel_id
                 WHERE o.id=? AND o.user_id=? AND o.status='done'""", (oid, uid))
    return row and dict(zip(("user", "gb", "sid", "pid", "name", "created", "password"), row))


def admin_info(sid, username):
    data = api(sid, "GET", "/api/admins", params={"username": username})
    admins = data if isinstance(data, list) else data["admins"]
    return next(a for a in admins if a["username"] == username)


def panel_users(sid, username):
    users, offset = [], 0
    while True:
        data = api(sid, "GET", "/api/users",
                   params={"admin": username, "offset": offset, "limit": 500})
        users += data["users"]
        offset += 500
        if offset >= data["total"]:
            return users


def is_online(user):
    if not user.get("online_at"):
        return False
    seen = datetime.fromisoformat(user["online_at"].replace("Z", "+00:00"))
    if not seen.tzinfo:
        seen = seen.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - seen < timedelta(minutes=3)


def panel_view(cid, uid, oid):
    o = my_order(oid, uid)
    if not o:
        return
    a = admin_info(o["sid"], o["user"])
    used = a["used_traffic"] / GB
    limit = (a.get("data_limit") or 0) / GB
    try:
        users = panel_users(o["sid"], o["user"])
        counts = (f"👥 کل: {len(users)} ┃ ✅ فعال: {sum(u['status'] == 'active' for u in users)}"
                  f" ┃ 🟢 آنلاین: {sum(map(is_online, users))}")
    except Exception:
        counts = "👥 آمار کاربران در دسترس نیست"
    state = {"active": "🟢 فعال", "disabled": "🔴 غیرفعال",
             "limited": "🟠 حجم تمام شده"}.get(a.get("status"), "❔ نامشخص")
    url = server(o["sid"])[0]
    text = (f"💠 <b>{html.escape(o['name'] or 'پنل')}</b>\n{LINE}\n"
            f"👤 یوزر: <code>{o['user']}</code>\n"
            + (f"🔑 رمز: <code>{html.escape(o['password'])}</code>\n" if o["password"]
               else "🔑 رمز: با «رمز جدید» ساخته و نمایش داده می‌شود\n")
            + f"📡 وضعیت: {state}\n\n"
            + (f"📊 مصرف: {used:.1f} از {limit:.0f} گیگ\n"
               f"🔋 باقی‌مانده: {max(0, limit - used):.1f} گیگ" if limit else f"📊 مصرف: {used:.1f} گیگ")
            + f"\n\n{counts}\n📅 خرید: {o['created'] or '-'}\n{LINE}")
    m = InlineKeyboardMarkup(row_width=2)
    m.add(Btn("🌐 ورود به پنل", url=f"{url}/dashboard/"))
    m.add(Btn("➕ افزایش حجم", callback_data=f"m_vol:{oid}"))
    m.add(Btn("👤 ساخت کاربر", callback_data=f"m_new:{oid}"),
          Btn("📈 مصرف روزانه", callback_data=f"m_chart:{oid}"))
    m.add(Btn("✅ وصل کاربران", callback_data=f"m_on:{oid}"),
          Btn("⛔ قطع کاربران", callback_data=f"m_off:{oid}"))
    m.add(Btn("🔑 رمز جدید", callback_data=f"m_pass:{oid}"),
          Btn("🔄 بروزرسانی", callback_data=f"mine:{oid}"))
    m.add(Btn("🗑 حذف پنل", callback_data=f"m_del:{oid}"))
    m.add(Btn("🔙 بازگشت", callback_data="list"))
    bot.send_message(cid, text, reply_markup=m)


def usage_chart(cid, o, oid):
    start = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    data = by_name(o["sid"], "GET", "admin", o["user"], "/usage",
                   params={"period": "day", "start": start})
    days = {}

    def walk(x):
        if isinstance(x, list):
            for item in x:
                walk(item)
        elif isinstance(x, dict):
            if "period_start" in x:
                day = x["period_start"][:10]
                days[day] = days.get(day, 0) + x.get("total_traffic", 0) / GB
            for value in x.values():
                walk(value)

    walk(data)
    if not days:
        return bot.send_message(cid, "هنوز مصرفی ثبت نشده.", reply_markup=kb(back(f"mine:{oid}")))
    top = max(days.values()) or 1
    lines = [f"<code>{d[5:]} {'█' * round(v / top * 12):<12}</code> {v:.1f}G"
             for d, v in sorted(days.items())]
    bot.send_message(cid, "📈 مصرف روزانه:\n\n" + "\n".join(lines),
                     reply_markup=kb(back(f"mine:{oid}")))


def volume_menu(cid, o, oid):
    plans = q("SELECT id, gb, price FROM plans WHERE panel_id=? ORDER BY gb", (o["pid"],))[0]
    buttons = [(f"➕ {size(g)} ┃ {p:,} تومان", f"m_add:{oid}-{i}") for i, g, p in plans]
    per = one("SELECT per_gb FROM panels WHERE id=?", (o["pid"],))
    if per and per[0]:
        buttons.append(("✏️ مقدار دلخواه", f"m_custom:{oid}"))
    bot.send_message(cid, "چقدر حجم اضافه شود؟" if buttons else "فعلاً پلنی برای افزایش نیست.",
                     reply_markup=kb(*buttons, back(f"mine:{oid}")))


def confirm_volume(cid, oid, gb, price):
    bot.send_message(cid, f"➕ {size(gb)}\nمبلغ: <b>{price:,}</b> تومان",
                     reply_markup=kb(("✅ پرداخت از کیف پول", f"m_pay:{oid}-{gb}-{price}"), back(f"m_vol:{oid}")))


def custom_volume(m, oid):
    o = my_order(oid, m.from_user.id)
    try:
        gb = number(m.text)
        assert 1 <= gb <= 100_000
    except (ValueError, AssertionError):
        return ask(m.chat.id, "فقط عدد بفرست (گیگ).", custom_volume, oid, to=back(f"m_vol:{oid}"))
    per = o and one("SELECT per_gb FROM panels WHERE id=?", (o["pid"],))
    if per and per[0]:
        confirm_volume(m.chat.id, oid, gb, gb * per[0])


def add_volume(cid, uid, oid, gb, price):
    with lock:
        o = my_order(oid, uid)
        if not o:
            return
        limit = admin_info(o["sid"], o["user"]).get("data_limit")
        if not limit:
            return bot.send_message(cid, "حجم این پنل نامحدود است.")
        if not q("UPDATE users SET balance=balance-? WHERE id=? AND balance>=?", (price, uid, price))[2]:
            return bot.send_message(cid, "موجودی کافی نیست.",
                                    reply_markup=kb(("➕ افزایش موجودی", "top")))
        try:
            by_name(o["sid"], "PUT", "admin", o["user"], json={"data_limit": limit + gb * GB})
        except Exception:
            q("UPDATE users SET balance=balance+? WHERE id=?", (price, uid))
            raise
        q("UPDATE orders SET gb=gb+?, warned=0 WHERE id=?", (gb, oid))
        record(uid, -price, f"افزایش حجم {size(gb)}")
    bot.send_message(cid, f"✅ {size(gb)} اضافه شد.", reply_markup=kb(back(f"mine:{oid}")))
    notify(ADMIN_ID, f"💰 افزایش حجم سفارش #{oid}: {size(gb)} - {price:,} تومان")


wizard = {}  # (چت) -> اطلاعات کاربر در حال ساخت


def ask_name(cid, oid, note=""):
    wizard[cid] = {"oid": oid}
    ask(cid, note + "۱ از ۳ ┃ اسم کاربر را بفرست\n(حروف انگلیسی، عدد یا _ ، حداقل ۳ حرف)",
        got_name, to=back(f"mine:{oid}", "🔙 بازگشت به پنل"))


def got_name(m):
    cid, name = m.chat.id, (m.text or "").strip()
    data = wizard.get(cid)
    if not data:
        return
    if not (3 <= len(name) <= 32 and name.isascii() and name.replace("_", "a").isalnum()):
        return ask_name(cid, data["oid"], "❌ اسم معتبر نیست.\n\n")
    data["name"] = name
    ask_gb(cid)


def ask_gb(cid, note=""):
    data = wizard[cid]
    ask(cid, note + "۲ از ۳ ┃ حجم را به گیگ بفرست (مثال: 30)", got_gb, to=back(f"w_name:{data['oid']}"))


def got_gb(m):
    cid = m.chat.id
    if cid not in wizard:
        return
    try:
        gb = number(m.text)
        assert 1 <= gb <= 100_000
    except (ValueError, AssertionError):
        return ask_gb(cid, "❌ فقط عدد.\n\n")
    wizard[cid]["gb"] = gb
    ask_days(cid)


def ask_days(cid, note=""):
    data = wizard[cid]
    ask(cid, note + "۳ از ۳ ┃ مدت را به روز بفرست (مثال: 30)", got_days, to=back(f"w_gb:{data['oid']}"))


def got_days(m):
    cid = m.chat.id
    if cid not in wizard:
        return
    try:
        days = number(m.text)
        assert 1 <= days <= 3650
    except (ValueError, AssertionError):
        return ask_days(cid, "❌ عدد بین ۱ تا ۳۶۵۰.\n\n")
    make_user(cid, m.from_user.id, days)


def make_user(cid, uid, days):
    data = wizard.get(cid)
    o = data and my_order(data["oid"], uid)
    if not o:
        return
    oid, name, gb = data["oid"], data["name"], data["gb"]
    panel = back(f"mine:{oid}", "🔙 بازگشت به پنل")
    try:
        a = admin_info(o["sid"], o["user"])
        limit = a.get("data_limit")
        if a.get("status") != "active" or (limit and gb * GB > limit - a["used_traffic"]):
            return bot.send_message(cid, "حجم پنل کافی نیست یا پنل غیرفعال است.",
                                    reply_markup=kb(back(f"w_gb:{oid}"), panel))
        data_groups = api(o["sid"], "GET", "/api/groups/simple")
        groups = data_groups if isinstance(data_groups, list) else data_groups["groups"]
        try:
            user = api(o["sid"], "POST", "/api/user", json={
                "username": name, "data_limit": gb * GB, "group_ids": [g["id"] for g in groups], "status": "active",
                "expire": (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()})
        except RuntimeError as e:
            if str(e).startswith("409"):
                return ask_name(cid, oid, "❌ این اسم قبلاً گرفته شده.\n\n")
            raise
        try:
            by_name(o["sid"], "PUT", "user", name, "/set_owner",
                    params={"admin_username": o["user"]})
        except Exception:
            by_name(o["sid"], "DELETE", "user", name)  # کاربر بی‌صاحب نماند
            raise
    except Exception as e:
        return report(cid, oid, e)
    wizard.pop(cid, None)
    send_config(cid, o["sid"], user, f"✅ کاربر <code>{name}</code> ساخته شد\n📦 {gb} گیگ ┃ ⏳ {days} روز",
                kb(("👤 ساخت کاربر بعدی", f"m_new:{oid}"), panel, HOME))


def report(cid, oid, error):
    bot.send_message(cid, "❌ انجام نشد. کمی بعد دوباره امتحان کن.",
                     reply_markup=kb(back(f"mine:{oid}"), HOME))
    notify(ADMIN_ID, f"خطا در سفارش #{oid}:\n{html.escape(str(error)[:500])}")


def manage_click(cid, uid, key, val):
    parts = [int(x) for x in val.split("-")]
    oid = parts[0]
    o = my_order(oid, uid)
    if not o:
        return
    try:
        if key == "mine":
            panel_view(cid, uid, oid)
        elif key == "m_chart":
            usage_chart(cid, o, oid)
        elif key == "m_vol":
            volume_menu(cid, o, oid)
        elif key == "m_add":
            plan = one("SELECT gb, price FROM plans WHERE id=? AND panel_id=?", (parts[1], o["pid"]))
            if plan:
                confirm_volume(cid, oid, *plan)
        elif key == "m_custom":
            ask(cid, "چند گیگ اضافه شود؟", custom_volume, oid, to=back(f"m_vol:{oid}"))
        elif key == "m_pay":
            gb, price = parts[1], parts[2]
            # قیمت دوباره از دیتابیس بررسی می‌شود
            plan = one("SELECT 1 FROM plans WHERE panel_id=? AND gb=? AND price=?", (o["pid"], gb, price))
            per = one("SELECT per_gb FROM panels WHERE id=?", (o["pid"],))
            if plan or (per and per[0] and price == gb * per[0]):
                add_volume(cid, uid, oid, gb, price)
        elif key == "m_new":
            ask_name(cid, oid)
        elif key in ("m_on", "m_off"):
            action = "activate" if key == "m_on" else "disable"
            by_name(o["sid"], "POST", "admin", o["user"], f"/users/{action}")
            bot.send_message(cid, "✅ کاربران وصل شدند." if key == "m_on" else "⛔ کاربران قطع شدند.",
                             reply_markup=kb(back(f"mine:{oid}")))
        elif key == "m_pass":
            bot.send_message(cid, "رمز فعلی باطل شود؟",
                             reply_markup=kb(("بله، رمز جدید بده", f"m_pass2:{oid}"), back(f"mine:{oid}")))
        elif key == "m_pass2":
            password = make_password()
            by_name(o["sid"], "PUT", "admin", o["user"], json={"password": password})
            q("UPDATE orders SET password=? WHERE id=?", (password, oid))
            panel_view(cid, uid, oid)
        elif key == "m_del":
            bot.send_message(cid, "⚠️ پنل و همه کاربرانش حذف می‌شوند و مبلغی برنمی‌گردد.",
                             reply_markup=kb(("ادامه", f"m_del2:{oid}"), ("انصراف", f"mine:{oid}")))
        elif key == "m_del2":
            bot.send_message(cid, "مطمئنی؟ این کار برگشت ندارد.",
                             reply_markup=kb(("🗑 بله، حذف کن", f"m_del3:{oid}"), ("انصراف", f"mine:{oid}")))
        elif key == "m_del3":
            by_name(o["sid"], "DELETE", "admin", o["user"], "/users")
            by_name(o["sid"], "DELETE", "admin", o["user"])
            q("UPDATE orders SET status='deleted', password=NULL WHERE id=?", (oid,))
            bot.send_message(cid, "پنل حذف شد.", reply_markup=kb(HOME))
            notify(ADMIN_ID, f"🗑 خریدار پنل سفارش #{oid} را حذف کرد.")
    except Exception as e:
        report(cid, oid, e)


def check_usage():
    rows = q("SELECT id, user_id, username, server_id, warned FROM orders WHERE status='done'")[0]
    for oid, uid, username, sid, warned in rows:
        try:
            a = admin_info(sid, username)
            if not a.get("data_limit"):
                continue
            ratio = a["used_traffic"] / a["data_limit"]
            level = 95 if ratio >= 0.95 else 80 if ratio >= 0.8 else 0
            if level > (warned or 0):
                bot.send_message(uid, f"⚠️ {level}٪ حجم پنل <code>{username}</code> مصرف شده.",
                                 reply_markup=kb(("➕ افزایش حجم", f"m_vol:{oid}")))
            if level != (warned or 0):
                q("UPDATE orders SET warned=? WHERE id=?", (level, oid))
        except Exception as e:
            print("usage check:", oid, e)


def watcher():
    while True:
        time.sleep(900)
        check_usage()


@bot.callback_query_handler(func=lambda c: True)
def on_click(c):
    bot.answer_callback_query(c.id)
    cid, uid = c.message.chat.id, c.from_user.id
    add_user(c.from_user)
    bot.clear_step_handler_by_chat_id(cid)
    key, _, val = c.data.partition(":")
    clear(cid)
    # رسید پرداخت و کیوآر کاربر پاک نمی‌شوند
    if not getattr(c.message, "photo", None):
        delete(cid, c.message.message_id)
    if key == "home":
        wizard.pop(cid, None)
        bot.send_message(cid, "🏠 منوی اصلی", reply_markup=main_menu(uid))
    elif key == "buy":
        buy_menu(cid)
    elif key == "wallet":
        wallet_menu(cid, uid)
    elif key == "list":
        order_list(cid, "status='done' AND user_id=?", (uid,), "mine")
    elif key == "w_name":
        if my_order(int(val), uid):
            ask_name(cid, int(val))
    elif key == "w_gb" and cid in wizard and "name" in wizard[cid]:
        ask_gb(cid)
    elif key.startswith("a_"):
        if uid == ADMIN_ID:
            admin_click(cid, key, val)
    elif key == "p":
        show_plans(cid, int(val))
    elif key == "c":
        ask(cid, "چند گیگ می‌خوای؟", custom_gb, int(val), to=back(f"p:{val}"))
    elif key == "b":
        row = one("SELECT panel_id, gb, price FROM plans WHERE id=?", (int(val),))
        if row:
            invoice(cid, uid, *row)
    elif key == "pay":
        pay(cid, uid, int(val))
    elif key == "top":
        topup_menu(cid)
    elif key == "hist":
        history_menu(cid, uid)
    elif key == "amt":
        if int(val) >= 1000:
            start_topup(cid, int(val))
        else:
            ask(cid, "چه مبلغی شارژ کنی؟ (تومان)", topup_amount, to=back("top"))
    elif key == "mine" or key.startswith("m_"):
        manage_click(cid, uid, key, val)


threading.Thread(target=watcher, daemon=True).start()
bot.infinity_polling()
