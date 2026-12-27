"""ربات فروش پنل نمایندگی PasarGuard
pip install pyTelegramBotAPI requests "qrcode[pil]"
"""
import hashlib
import hmac
import html
import io
import os
import re
import secrets
import socket
import sqlite3
import string
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import requests
import telebot
from telebot.types import CopyTextButton, InlineKeyboardButton as Btn, InlineKeyboardMarkup, ReplyKeyboardMarkup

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
ACCOUNT = "👤 حساب کاربری"
LINE = "━━━━━━━━━━━━━━━━━━━━"
ADMIN_BUTTONS = {
    "📦 پلن‌های نمایندگی": "a_plans",
    "👥 کاربران و کیف پول": "a_users", "🗂 پنل‌های مشتریان": "a_orders",
    "📊 آمار": "a_stats", "💰 مدیریت پرداختی‌ها": "a_payments",
    "📣 پیام همگانی": "a_broadcast", "🎧 تنظیم پشتیبانی": "a_support",
    "🤖 تایید خودکار": "a_sms", "🎁 کد تخفیف": "a_codes", "💳 شماره کارت": "a_card", "🔌 اتصال پنل": "a_connect",
    "📢 عضویت اجباری": "a_join", "💾 بک‌آپ": "a_bk",
}
MENU = {ACCOUNT, HELP, TEST, BUY, WALLET, MINE, SUPPORT, SUPER, USER_MODE, *ADMIN_BUTTONS}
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


ADMIN_ROOTS = {"a_plans", "a_users", "a_orders", "a_stats", "a_payments", "a_broadcast",
               "a_support", "a_card", "a_connect", "a_bk", "a_send", "a_cancel", "a_join", "a_btn", "a_sms", "a_codes"}


def admin_parent(key, val):
    if key in ADMIN_ROOTS:
        return "a_home"
    first = val.split("-")[0]
    for keys, target in (
        (("a_panel", "a_new", "a_use", "a_role", "a_del2"), "a_plans"),
        (("a_list", "a_set", "a_pg", "a_test"), f"a_panel:{first}"),
        (("a_pl", "a_other", "a_dp"), f"a_list:{first}"),
        (("a_tset", "a_toff", "a_treset"), f"a_test:{first}"),
        (("a_ren", "a_del", "a_change"), f"a_set:{first}"),
        (("a_cadd", "a_cdel"), "a_codes"), (("a_amt",), "a_payments"),
        (("a_smstoggle", "a_smskey"), "a_sms"), (("a_jadd", "a_jdel"), "a_join"), (("a_newcard",), "a_card"), (("a_user", "a_find"), "a_users:0"),
        (("a_bal", "a_hist", "a_msg", "a_block"), f"a_user:{first}"),
        (("a_order",), "a_orders"), (("a_server", "a_newconn", "a_off"), "a_connect"),
        (("a_backup", "a_auto", "a_restore", "a_dorestore"), "a_bk"),
        (("a_pays", "a_receipt", "a_ok", "a_no"), "a_payments"),
    ):
        if key in keys:
            return target
    return "a_home"


def with_back(markup, target):
    markup = markup or InlineKeyboardMarkup()
    rows = getattr(markup, "keyboard", [])
    if not any("بازگشت" in b.text or "منوی" in b.text for row in rows for b in row):
        label = "🏠 منوی مدیریت" if target == "a_home" else "🔙 بازگشت"
        markup.row(Btn(label, callback_data=target))
    return markup


def send(chat_id, *args, **kwargs):
    target = getattr(current, "admin_back", None)
    if (target and chat_id == current.cid
            and not isinstance(kwargs.get("reply_markup"), ReplyKeyboardMarkup)):
        kwargs["reply_markup"] = with_back(kwargs.get("reply_markup"), target)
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
    current.admin_back = None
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


if "file_id" not in [c[1] for c in q("PRAGMA table_info(topups)")[0]]:
    q("ALTER TABLE topups ADD COLUMN file_id TEXT")


if "order_id" not in [c[1] for c in q("PRAGMA table_info(topups)")[0]]:
    q("ALTER TABLE topups ADD COLUMN order_id INTEGER")


if "created" not in [c[1] for c in q("PRAGMA table_info(topups)")[0]]:
    q("ALTER TABLE topups ADD COLUMN created INTEGER")


def setting(key, default=""):
    row = one("SELECT value FROM settings WHERE key=?", (key,))
    return row[0] if row else default


def set_setting(key, value):
    q("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, value))


if "joined" not in [c[1] for c in q("PRAGMA table_info(users)")[0]]:
    q("ALTER TABLE users ADD COLUMN joined TEXT")


def add_user(user):
    q("INSERT OR IGNORE INTO users(id,joined) VALUES(?,?)",
      (user.id, datetime.now().strftime("%Y-%m-%d")))
    q("UPDATE users SET name=? WHERE id=?", (user.username or user.first_name, user.id))


def balance(uid):
    row = one("SELECT balance FROM users WHERE id=?", (uid,))
    return row[0] if row else 0


def style_of(data):
    if data.startswith(("pay:", "m_pay:", "top", "m_vol:", "a_ok:")):
        return "success"
    if data.startswith(("m_del", "m_off:", "a_no:", "a_del", "a_off:", "a_dp:")):
        return "danger"
    if data.startswith(("card:", "p:", "b:", "c:", "mine:", "amt:", "t:", "m_new:", "w_name:")):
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
    m.add(ACCOUNT)
    m.add(HELP, SUPPORT)
    if uid == ADMIN_ID:
        m.add(SUPER)
    return m


def ask(chat_id, text, handler, *args, to=None, copy=None):
    markup = kb(to) if to else None
    if copy:
        markup = InlineKeyboardMarkup()
        markup.row(Btn("📋 کپی شماره کارت", copy_text=CopyTextButton(text=copy), style="primary"))
        if to:
            markup.row(Btn(to[0], callback_data=to[1]))
    msg = bot.send_message(chat_id, text, reply_markup=markup)
    bot.register_next_step_handler(msg, step, handler, args, getattr(current, "admin_back", None))


def step(m, handler, args, admin_back=None):
    # اگر وسط کار دکمه منو یا /start زده شد، همان اجرا شود
    if m.text and (m.text.startswith("/") or m.text in MENU):
        return on_menu(m)
    if is_blocked(m.from_user.id):
        return
    clear(m.chat.id)
    if must_join(m.chat.id, m.from_user.id):
        return
    current.admin_back = admin_back
    handler(m, *args)
    delete(m.chat.id, m.message_id)


@bot.message_handler(func=lambda m: m.chat.type == "private")
def on_menu(m):
    uid, cid, text = m.from_user.id, m.chat.id, m.text
    add_user(m.from_user)
    if is_blocked(uid):
        return bot.send_message(cid, "🚫 دسترسی شما مسدود شده است.")
    clear(cid)
    delete(cid, m.message_id)
    if must_join(cid, uid):
        return
    if text == BUY:
        buy_menu(cid)
    elif text == TEST:
        make_tests(cid, uid)
    elif text == ACCOUNT:
        account_menu(cid, uid)
    elif text == HELP:
        help_menu(cid)
    elif text == WALLET:
        wallet_menu(cid, uid)
    elif text == MINE:
        order_list(cid, "status='done' AND user_id=?", (uid,), "mine")
    elif text == SUPPORT:
        support_menu(cid)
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


def account_menu(cid, uid):
    name, money, joined = one("SELECT name, balance, joined FROM users WHERE id=?", (uid,))
    count, volume, paid = one("""SELECT COUNT(*), COALESCE(SUM(gb),0), COALESCE(SUM(price),0)
                                 FROM orders WHERE user_id=? AND status='done'""", (uid,))
    charged = one("SELECT COALESCE(SUM(amount),0) FROM topups WHERE user_id=? AND status='done'", (uid,))[0]
    waiting = one("SELECT COUNT(*) FROM topups WHERE user_id=? AND status='review'", (uid,))[0]
    level = "💎 ویژه" if count >= 5 else "🥇 فعال" if count >= 1 else "🌱 تازه‌وارد"
    bot.send_message(cid, card("👤 حساب کاربری من",
        f"🙋 نام: <b>{html.escape(name or '-')}</b>\n"
        f"🆔 شناسه: <code>{uid}</code>\n"
        f"🏅 سطح: {level}\n"
        f"📅 عضویت: {joined or '-'}\n\n"
        f"💰 موجودی: <b>{money:,}</b> تومان\n"
        f"➕ مجموع شارژ: {charged:,} تومان\n"
        f"⏳ رسید در انتظار: {waiting}\n\n"
        f"💠 پنل‌های فعال: <b>{count}</b>\n"
        f"📦 مجموع حجم: {size(volume) if volume else '۰ گیگ'}\n"
        f"🛒 ارزش خرید پنل‌ها: {paid:,} تومان"), reply_markup=kb(HOME))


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
        "2️⃣ <b>خرید:</b> خرید پنل ← انتخاب حجم ← کارت به کارت یا کیف پول\n\n"
        "3️⃣ <b>ورود:</b> پنل‌های من ← یوزر، رمز و دکمه ورود\n\n"
        "4️⃣ <b>ساخت کاربر:</b> داخل پنل ← اسم، حجم و روز\n\n"
        "🧪 قبل از خرید می‌توانی اکانت تست بگیری."), reply_markup=kb(HOME))


def order_list(cid, where, args, key):
    rows = q(f"SELECT id, username, gb FROM orders WHERE {where} ORDER BY id DESC LIMIT 30", args)[0]
    if not rows:
        return bot.send_message(cid, "هنوز پنلی ثبت نشده.",
                                reply_markup=kb(HOME) if key == "mine" else None)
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
    order_screen(cid, uid, oid)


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
    code, full = one("SELECT code, full_price FROM orders WHERE id=?", (oid,))
    if code and not claim_coupon(code, uid):
        q("UPDATE orders SET status='new', price=?, code=NULL WHERE id=?", (full, oid))
        bot.send_message(cid, "❌ کد تخفیف دیگر قابل استفاده نیست.")
        return order_screen(cid, uid, oid)
    if not q("UPDATE users SET balance=balance-? WHERE id=? AND balance>=?", (price, uid, price))[2]:
        q("UPDATE orders SET status='new' WHERE id=?", (oid,))
        release_coupon(code, uid)
        return bot.send_message(cid, "موجودی کیف پول کافی نیست. یکی را انتخاب کن 👇",
                                reply_markup=kb(("💳 کارت به کارت", f"card:{oid}"),
                                                ("➕ افزایش موجودی", "top"), HOME))
    record(uid, -price, f"خرید پنل {size(gb)}")
    username = "rs" + secrets.token_hex(4)
    try:
        password = create_admin(sid, username, role_id, gb)
    except Exception as e:
        q("UPDATE users SET balance=balance+? WHERE id=?", (price, uid))
        q("UPDATE orders SET status='failed' WHERE id=?", (oid,))
        release_coupon(code, uid)
        record(uid, price, "برگشت وجه")
        notify(ADMIN_ID, f"خطا در ساخت {username} (سفارش #{oid}):\n{html.escape(str(e))}")
        return bot.send_message(cid, "ساخت پنل انجام نشد و مبلغ به کیف پولت برگشت.")
    q("UPDATE orders SET status='done', username=?, password=?, created=?, server_id=? WHERE id=?",
      (username, password, datetime.now().strftime("%Y-%m-%d %H:%M"), sid, oid))
    try:  # مستقیم به صفحه پنل
        panel_view(cid, uid, oid, note="✅ پنل شما ساخته شد\n\n")
    except Exception as e:
        notify(ADMIN_ID, f"نمایش پنل سفارش #{oid} نشد:\n{html.escape(str(e)[:300])}")
        bot.send_message(cid, f"✅ پنل شما ساخته شد\n\n🌐 {html.escape(server(sid)[0])}/dashboard/\n"
                              f"👤 <code>{username}</code>\n🔑 <code>{html.escape(password)}</code>",
                         reply_markup=kb(("📂 رفتن به پنل", f"mine:{oid}")))


# ---------- کیف پول ----------
def topup_amount(m):
    try:
        amount = number(m.text)
        assert 1000 <= amount <= 1_000_000_000
    except (ValueError, AssertionError):
        return ask(m.chat.id, "مبلغ را به تومان و فقط عدد بفرست (حداقل ۱٬۰۰۰).", topup_amount, to=back("wallet"))
    start_topup(m.chat.id, amount)


def start_topup(cid, amount):
    if not has_coupons():
        return topup_invoice(cid, amount)
    ask_coupon(cid, f"nocp:{amount}", "top", topup_coupon, amount)


def pay_by_card(cid, uid, oid):
    row = one("""SELECT o.gb, o.price, o.panel_id FROM orders o JOIN panels p ON p.id=o.panel_id
                 WHERE o.id=? AND o.user_id=? AND o.status='new'""", (oid, uid))
    if not row:
        return
    gb, price, pid = row
    tid, due = new_payment(uid, price, oid)
    full = one("SELECT full_price FROM orders WHERE id=? AND code IS NOT NULL", (oid,))
    requested = full[0] if full else price
    invoice_screen(cid, tid, due, f"خرید پنل {size(gb)}", requested, requested - price)


def topup_receipt(m, tid):
    if not m.photo:
        return ask(m.chat.id, "فقط عکس رسید را بفرست.", topup_receipt, tid, to=back("wallet"))
    if q("UPDATE topups SET status='review', file_id=? WHERE id=? AND user_id=? AND status='waiting'",
         (m.photo[-1].file_id, tid, m.from_user.id))[2]:
        note = "رسید ثبت شد، منتظر تایید باش ⏳"
    else:
        note = "این پرداخت قبلاً ثبت یا تایید شده است ✅"
    bot.send_message(m.chat.id, note, reply_markup=kb(HOME))


def review(tid, approve, auto=False):
    status = "done" if approve else "rejected"
    con = sqlite3.connect("panel_bot.db", timeout=20)
    try:
        with con:  # تایید و واریز در یک تراکنش
            if not con.execute("UPDATE topups SET status=? WHERE id=? AND status IN ('review', ?)",
                               (status, tid, "waiting" if auto else "review")).rowcount:
                return
            uid, amount, order_id, bonus, code = con.execute(
                "SELECT user_id, amount, order_id, bonus, code FROM topups WHERE id=?", (tid,)).fetchone()
            if approve:
                if code:
                    info = con.execute("SELECT max_uses FROM coupons WHERE code=?", (code,)).fetchone()
                    used = con.execute("SELECT COUNT(*) FROM coupon_uses WHERE code=?", (code,)).fetchone()[0]
                    fresh = info and used < info[0] and con.execute(
                        "INSERT OR IGNORE INTO coupon_uses VALUES(?,?)", (code, uid)).rowcount
                    if fresh:
                        amount += bonus or 0
                con.execute("UPDATE users SET balance=balance+? WHERE id=?", (amount, uid))
    finally:
        con.close()
    if approve:
        record(uid, amount, "شارژ کیف پول")
    mid = one("SELECT msg_id FROM topups WHERE id=?", (tid,))[0]
    if mid:  # فاکتور پرداخت‌شده از صفحه مشتری پاک شود
        if mid in screens.get(uid, []):
            bot.clear_step_handler_by_chat_id(uid)
        delete(uid, mid)
    if approve:
        bot.send_message(uid, card("✅ پرداخت موفق",
                                   f"💵 مبلغ: <b>{amount:,}</b> تومان\n👛 موجودی: <b>{balance(uid):,}</b> تومان"),
                         reply_markup=None if order_id else kb(("🛒 خرید پنل", "buy"), HOME))
    else:
        bot.send_message(uid, "❌ رسید شارژ تایید نشد.", reply_markup=kb(HOME))
    if not auto:
        bot.send_message(ADMIN_ID, f"شارژ #{tid} {'تایید' if approve else 'رد'} شد.")
    if approve and order_id:
        pay(uid, uid, order_id)  # اگر نشد، مبلغ در کیف پول می‌ماند


# ---------- سوپر ادمین ----------
def admin_menu(cid):
    m = ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    buttons = list(ADMIN_BUTTONS)
    m.add(buttons[0])
    for i in range(1, len(buttons), 2):
        m.add(*buttons[i:i + 2])
    m.add(USER_MODE)
    bot.send_message(cid, "👑 پنل مدیریت:", reply_markup=m)


def wallet_change(m, uid):
    try:
        amount = number(m.text)
    except ValueError:
        return ask(m.chat.id, "عدد معتبر نبود. دوباره بفرست:", wallet_change, uid, to=back(f"a_user:{uid}"))
    if not q("UPDATE users SET balance=balance+? WHERE id=? AND balance+?>=0", (amount, uid, amount))[2]:
        return bot.send_message(m.chat.id, "موجودی نمی‌تواند منفی شود.",
                                reply_markup=kb(back(f"a_user:{uid}")))
    record(uid, amount, "تغییر توسط مدیریت")
    user_screen(m.chat.id, uid)


def save_support(m):
    username = (m.text or "").strip().replace("https://t.me/", "").lstrip("@")
    if not (4 <= len(username) <= 32 and username.isascii() and username.replace("_", "").isalnum()):
        return bot.send_message(m.chat.id, "یوزرنیم معتبر نبود. مثال: @MySupport")
    set_setting("support", username)
    bot.send_message(m.chat.id, f"✅ پشتیبانی: @{username}")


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
    plans = q("SELECT gb, price FROM plans WHERE panel_id=? ORDER BY gb", (pid,))[0]
    listed = "\n".join(f"   • {size(g)}: {p:,} تومان" for g, p in plans) or "   هنوز پلنی نیست"
    url = (server(sid) or ("وصل نیست",))[0]
    bot.send_message(cid, card(f"📦 {html.escape(name)}",
                               f"🌐 سرور: {html.escape(host(url))}\n\n💎 <b>پلن‌ها:</b>\n{listed}\n\n"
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
    if key == "a_home":
        current.admin_back = None
        return admin_menu(cid)
    current.admin_back = admin_parent(key, val)
    prompts = {
        "a_support": ("آیدی پشتیبانی را بفرست (مثال: @MySupport):", save_support),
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
    elif key == "a_test":
        test_screen(cid, int(val))
    elif key == "a_tset":
        ask(cid, "حجم تست؟ (مثال: 500 مگ یا 1 گیگ)", save_test_size, int(val))
    elif key == "a_toff":
        q("UPDATE panels SET test_mb=0 WHERE id=?", (int(val),))
        test_screen(cid, int(val))
    elif key == "a_treset":
        q("DELETE FROM tests WHERE panel_id=?", (int(val),))
        bot.send_message(cid, "✅ همه می‌توانند دوباره تست بگیرند.", reply_markup=kb(back(f"a_test:{val}")))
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
    elif key == "a_card":
        card_screen(cid)
    elif key == "a_newcard":
        ask(cid, "۱ از ۲ ┃ شماره کارت ۱۶ رقمی:", save_card_number, to=back("a_card"))
    elif key == "a_users":
        users_screen(cid, int(val or 0))
    elif key == "a_user":
        user_screen(cid, int(val))
    elif key == "a_find":
        ask(cid, "آیدی عددی کاربر:", find_user, to=back("a_users:0"))
    elif key == "a_bal":
        ask(cid, "مبلغ تغییر را بفرست (برای کم کردن: -50000):", wallet_change, int(val),
            to=back(f"a_user:{val}"))
    elif key == "a_hist":
        rows = q("SELECT amount, title, created FROM history WHERE user_id=? ORDER BY id DESC LIMIT 15",
                 (int(val),))[0]
        bot.send_message(cid, card("📜 تراکنش‌ها", "\n".join(f"{a:+,} ┃ {t} ┃ {d}" for a, t, d in rows)
                                   or "تراکنشی نیست."), reply_markup=kb(back(f"a_user:{val}")))
    elif key == "a_msg":
        ask(cid, "متن پیام:", message_user, int(val), to=back(f"a_user:{val}"))
    elif key == "a_block":
        q("UPDATE users SET blocked=1-COALESCE(blocked,0) WHERE id=? AND id<>?", (int(val), ADMIN_ID))
        user_screen(cid, int(val))
    elif key == "a_stats":
        stats_screen(cid)
    elif key == "a_payments":
        payments_screen(cid)
    elif key == "a_pays":
        payments_list(cid, val)
    elif key == "a_receipt":
        receipt_screen(cid, int(val))
    elif key == "a_broadcast":
        ask(cid, "متن پیام همگانی را بفرست:", draft_broadcast)
    elif key == "a_send" and cid in drafts:
        draft = drafts.pop(cid)
        threading.Thread(target=broadcast, args=(draft["text"], draft["buttons"]), daemon=True).start()
        bot.send_message(cid, "⏳ در حال ارسال...")
    elif key == "a_cancel":
        drafts.pop(cid, None)
        bot.send_message(cid, "لغو شد.")
    elif key == "a_btn" and cid in drafts:
        drafts[cid]["buttons"] ^= {val}
        preview(cid)
    elif key == "a_join":
        join_screen(cid)
    elif key == "a_jadd":
        ask(cid, "ربات را ادمین کانال کن، بعد یوزرنیم کانال را بفرست (مثال: @MyChannel):", save_channel)
    elif key == "a_jdel":
        q("DELETE FROM channels WHERE username=?", (val,))
        join_screen(cid)
    elif key == "a_codes":
        codes_screen(cid)
    elif key == "a_cadd":
        ask(cid, "۱ از ۳ ┃ کد را بنویس (حرف، عدد یا ترکیبی):", code_name)
    elif key == "a_cdel":
        q("DELETE FROM coupons WHERE code=?", (val,))
        codes_screen(cid)
    elif key == "a_amt":
        ask(cid, "مبلغ واقعی واریزشده (تومان):", change_amount, int(val), to=back(f"a_receipt:{val}"))
    elif key == "a_sms":
        sms_screen(cid)
    elif key == "a_smstoggle":
        set_setting("sms_on", "0" if auto_on() else "1")
        sms_screen(cid)
    elif key == "a_smskey":
        set_setting("sms_key", secrets.token_urlsafe(24))
        sms_screen(cid)
    elif key == "a_bk":
        backup_screen(cid)
    elif key == "a_backup":
        send_backup()
    elif key == "a_auto":
        set_setting("auto_backup", "0" if setting("auto_backup", "1") == "1" else "1")
        backup_screen(cid)
    elif key == "a_restore":
        ask(cid, "فایل بک‌آپ (.db) را بفرست:", restore_file, to=back("a_bk"))
    elif key == "a_dorestore":
        do_restore(cid)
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
    made, failed = [], 0
    for pid, panel, sid, mb, hours in rows:
        # اول ثبت می‌شود تا با دو بار زدن، دو تست ساخته نشود
        if uid != ADMIN_ID and not q("INSERT OR IGNORE INTO tests VALUES(?,?)", (uid, pid))[2]:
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
        link = user.get("subscription_url", "")
        if link.startswith("/"):
            link = server(sid)[0] + link
        made.append((panel, mb, hours, link))
    if made:
        send_tests(cid, made)
    if failed:
        bot.send_message(cid, "❌ ساخت بعضی تست‌ها انجام نشد. بعداً دوباره امتحان کن.",
                         reply_markup=kb(back("home")))
    elif not made:
        bot.send_message(cid, card("🧪 اکانت تست", "قبلاً اکانت تست گرفته‌ای.\nبرای ادامه می‌توانی پنل بخری 👇"),
                         reply_markup=kb(("🛒 خرید پنل", "buy"), back("home")))


def duration(hours):
    return f"{hours // 24} روز" if hours % 24 == 0 else f"{hours} ساعت"


def send_tests(cid, made):
    same = len({(mb, hours) for _, mb, hours, _ in made}) == 1
    head = "🎉 <b>اکانت تست رایگانت فعال شد!</b>\n\n"
    if same:
        head += f"📦 حجم هر سرویس: <b>{mb_text(made[0][1])}</b>\n⏱ اعتبار: <b>{duration(made[0][2])}</b>\n\n"
    text = head
    for i, (panel, mb, hours, link) in enumerate(made, 1):
        block = f"🔸 <b>سرویس {i} ┃ {html.escape(panel)}</b>\n"
        if not same:
            block += f"📦 {mb_text(mb)} • ⏱ {duration(hours)}\n"
        block += f"<pre>{html.escape(link)}</pre>\n"
        # هر پیام تلگرام سقف طول دارد
        if text != head and len(text) + len(block) > 3700:
            notify(cid, text, disable_web_page_preview=True)
            text = ""
        text += block
    end = "✨ لینک را کپی کن، داخل برنامه‌ات اضافه کن و لذت ببر."
    notify(cid, text + end, disable_web_page_preview=True)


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


def test_screen(cid, pid):
    row = one("SELECT name, test_mb, test_hours FROM panels WHERE id=?", (pid,))
    if not row:
        return
    name, mb, hours = row
    bot.send_message(cid, card(f"🧪 اکانت تست ┃ {html.escape(name)}",
                               f"وضعیت: {f'✅ {mb_text(mb)} / {hours} ساعت' if mb else '⛔ خاموش'}"),
                     reply_markup=kb(("✏️ تنظیم حجم و مدت", f"a_tset:{pid}"),
                                     ("⛔ خاموش کردن", f"a_toff:{pid}"),
                                     ("♻️ اجازه دوباره به همه", f"a_treset:{pid}"),
                                     back(f"a_panel:{pid}")))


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
    test_screen(m.chat.id, pid)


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


def panel_view(cid, uid, oid, note=""):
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
    text = note + (f"💠 <b>{html.escape(o['name'] or 'پنل')}</b>\n{LINE}\n"
            f"👤 یوزر: <code>{o['user']}</code>\n"
            + (f"🔑 رمز: <code>{html.escape(o['password'])}</code>\n" if o["password"]
               else "🔑 رمز: با «رمز جدید» ساخته و نمایش داده می‌شود\n")
            + f"🌐 {html.escape(url)}/dashboard/\n"
            f"📡 وضعیت: {state}\n\n"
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
    m.add(Btn("🤝 انتقال مالکیت", callback_data=f"m_give:{oid}"))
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
        elif key == "m_give":
            ask(cid, "آیدی عددی گیرنده را بفرست.\n(در «کیف پول» خودش نوشته شده)", ask_receiver, oid,
                to=back(f"mine:{oid}"))
        elif key == "m_give2":
            give_panel(cid, o, oid, parts[1])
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
        try:
            auto_backup()
        except Exception as e:
            print("backup:", e)


# ---------- ابزارهای سوپر ادمین ----------
if "blocked" not in [c[1] for c in q("PRAGMA table_info(users)")[0]]:
    q("ALTER TABLE users ADD COLUMN blocked INTEGER DEFAULT 0")
drafts = {}  # پیام همگانی در انتظار تایید


def is_blocked(uid):
    return uid != ADMIN_ID and bool(one("SELECT 1 FROM users WHERE id=? AND blocked=1", (uid,)))


def card_info():
    number_ = setting("card_number")
    if number_:
        grouped = " ".join(number_[i:i + 4] for i in range(0, 16, 4))
        return f"💳 <code>{grouped}</code>\n👤 به نام: <b>{html.escape(setting('card_name'))}</b>"
    return html.escape(setting("card", os.environ.get("CARD", "شماره کارت تنظیم نشده (حالت تست)")))


def card_screen(cid):
    bot.send_message(cid, card("💳 کارت واریز", card_info()),
                     reply_markup=kb(("✏️ تغییر کارت", "a_newcard")))


def save_card_number(m):
    digits = (m.text or "").replace(" ", "").replace("-", "")
    if not (len(digits) == 16 and digits.isdecimal()):
        return ask(m.chat.id, "شماره کارت باید ۱۶ رقم باشد. دوباره بفرست:", save_card_number,
                   to=back("a_card"))
    ask(m.chat.id, "۲ از ۲ ┃ نام صاحب کارت:", save_card_name,
        "".join(str(int(c)) for c in digits), to=back("a_newcard"))


def save_card_name(m, digits):
    if not m.text:
        return ask(m.chat.id, "نام را به صورت متن بفرست:", save_card_name, digits, to=back("a_newcard"))
    set_setting("card_number", digits)
    set_setting("card_name", m.text.strip()[:60])
    card_screen(m.chat.id)


def users_screen(cid, page=0):
    total, wallets = one("SELECT COUNT(*), COALESCE(SUM(balance),0) FROM users")
    rows = q("SELECT id, name, balance FROM users ORDER BY balance DESC, id LIMIT 10 OFFSET ?",
             (page * 10,))[0]
    nav = ([("◀️ قبلی", f"a_users:{page - 1}")] if page else []) + (
        [("بعدی ▶️", f"a_users:{page + 1}")] if (page + 1) * 10 < total else [])
    bot.send_message(cid, card("👥 کاربران و کیف پول",
                               f"تعداد کاربران: {total}\n💰 مجموع موجودی کیف‌ها: {wallets:,} تومان"),
                     reply_markup=kb(*[(f"{n or i} ┃ {b:,} تومان", f"a_user:{i}") for i, n, b in rows],
                                     *([nav] if nav else []), ("🔍 جستجو با آیدی", "a_find")))


def user_screen(cid, uid):
    row = one("SELECT name, balance, blocked FROM users WHERE id=?", (uid,))
    if not row:
        return bot.send_message(cid, "این کاربر ربات را استارت نکرده.", reply_markup=kb(back("a_users:0")))
    name, money, blocked = row
    charged = one("SELECT COALESCE(SUM(amount),0) FROM topups WHERE user_id=? AND status='done'", (uid,))[0]
    orders = q("""SELECT o.id, o.gb, o.price, o.created, p.name, o.status FROM orders o
                  LEFT JOIN panels p ON p.id=o.panel_id
                  WHERE o.user_id=? AND o.status IN ('done','deleted') ORDER BY o.id DESC""", (uid,))[0]
    extra = one("SELECT COALESCE(-SUM(amount),0) FROM history WHERE user_id=? AND title LIKE 'افزایش%'",
                (uid,))[0]
    bought = "\n".join(
        f"• {html.escape(p or 'حذف شده')} ┃ {size(g)} ┃ {pr:,} ┃ {c or '-'}"
        f"{' (حذف شده)' if st == 'deleted' else ''}" for _, g, pr, c, p, st in orders[:10]) or "خریدی ندارد."
    bot.send_message(cid, card(f"👤 {html.escape(name or '-')}",
                               f"🆔 <code>{uid}</code>\n💰 موجودی: <b>{money:,}</b> تومان\n"
                               f"➕ کل شارژ: {charged:,}\n🛒 کل خرید: {sum(o[2] for o in orders) + extra:,}\n"
                               f"وضعیت: {'🚫 مسدود' if blocked else '✅ فعال'}\n\n"
                               f"<b>خریدها:</b>\n{bought}"),
                     reply_markup=kb(*[(f"💠 جزئیات سفارش #{o[0]}", f"a_order:{o[0]}")
                                       for o in orders if o[5] == "done"][:5],
                                     [("💰 تغییر موجودی", f"a_bal:{uid}"), ("📜 تراکنش‌ها", f"a_hist:{uid}")],
                                     [("✉️ پیام به کاربر", f"a_msg:{uid}"),
                                      ("✅ رفع مسدودی" if blocked else "🚫 مسدود", f"a_block:{uid}")],
                                     back("a_users:0")))


def find_user(m):
    try:
        user_screen(m.chat.id, number(m.text))
    except ValueError:
        ask(m.chat.id, "فقط آیدی عددی بفرست.", find_user, to=back("a_users:0"))


def message_user(m, uid):
    if not m.text:
        return
    try:
        notify(uid, f"📩 <b>پیام مدیریت</b>\n\n{html.escape(m.text)}")
        note = "✅ ارسال شد."
    except Exception:
        note = "❌ ارسال نشد (شاید ربات را بلاک کرده)."
    bot.send_message(m.chat.id, note, reply_markup=kb(back(f"a_user:{uid}")))


def stats_screen(cid):
    now = datetime.now()

    def sales(day_full, day_short):
        panels = one("""SELECT COUNT(*), COALESCE(SUM(price),0) FROM orders
                        WHERE status IN ('done','deleted') AND COALESCE(created,'') LIKE ?""", (day_full,))
        extra = one("""SELECT COALESCE(-SUM(amount),0) FROM history
                       WHERE title LIKE 'افزایش%' AND created LIKE ?""", (day_short,))[0]
        return panels[0], panels[1] + extra

    today = sales(now.strftime("%Y-%m-%d") + "%", now.strftime("%m-%d") + "%")
    total = sales("%", "%")
    users = one("SELECT COUNT(*) FROM users")[0]
    active = one("SELECT COUNT(*) FROM orders WHERE status='done'")[0]
    waiting = one("SELECT COUNT(*) FROM topups WHERE status='review'")[0]
    tests = one("SELECT COUNT(*) FROM tests")[0]
    bot.send_message(cid, card("📊 آمار ربات",
                               f"👥 کاربران: {users}\n💠 پنل‌های فعال: {active}\n🧪 تست‌ها: {tests}\n\n"
                               f"<b>امروز:</b> {today[0]} پنل ┃ {today[1]:,} تومان\n"
                               f"<b>کل فروش:</b> {total[0]} پنل ┃ {total[1]:,} تومان\n\n"
                               f"🧾 رسید در انتظار: {waiting}"),
                     reply_markup=kb(("🔄 بروزرسانی", "a_stats")))


def payments_screen(cid):
    def stat(status):
        return one("SELECT COUNT(*), COALESCE(SUM(amount),0) FROM topups WHERE status=?", (status,))

    waiting, done, rejected = stat("review"), stat("done"), stat("rejected")
    bot.send_message(cid, card("💰 مدیریت پرداختی‌ها",
                               f"⏳ در انتظار: {waiting[0]} ┃ {waiting[1]:,} تومان\n"
                               f"✅ تایید شده: {done[0]} ┃ {done[1]:,} تومان\n"
                               f"❌ رد شده: {rejected[0]} ┃ {rejected[1]:,} تومان"),
                     reply_markup=kb((f"⏳ در انتظار ({waiting[0]})", "a_pays:review"),
                                     [("✅ تایید شده", "a_pays:done"), ("❌ رد شده", "a_pays:rejected")]))


def payments_list(cid, status):
    title = {"review": "⏳ در انتظار", "done": "✅ تایید شده", "rejected": "❌ رد شده"}[status]
    order = "ASC" if status == "review" else "DESC"
    rows = q(f"""SELECT t.id, t.amount, u.name, t.user_id FROM topups t
                 LEFT JOIN users u ON u.id=t.user_id WHERE t.status=? ORDER BY t.id {order} LIMIT 15""",
             (status,))[0]
    bot.send_message(cid, card(title, "برای دیدن رسید بزن:" if rows else "موردی نیست."),
                     reply_markup=kb(*[(f"#{t} ┃ {n or u} ┃ {a:,}", f"a_receipt:{t}")
                                       for t, a, n, u in rows]))


def receipt_screen(cid, tid):
    row = one("""SELECT t.amount, t.status, t.file_id, t.user_id, u.name FROM topups t
                 LEFT JOIN users u ON u.id=t.user_id WHERE t.id=?""", (tid,))
    if not row:
        return
    amount, status, file_id, uid, name = row
    state = {"review": "⏳ در انتظار", "done": "✅ تایید شده", "rejected": "❌ رد شده"}.get(status, status)
    text = (f"شارژ #{tid}\n👤 {html.escape(name or '-')} (<code>{uid}</code>)\n"
            f"💰 {amount:,} تومان\n{state}")
    buttons = [[("✅ تایید", f"a_ok:{tid}"), ("❌ رد", f"a_no:{tid}")],
               ("✏️ تغییر مبلغ", f"a_amt:{tid}")] if status == "review" else []
    markup = with_back(kb(*buttons), f"a_pays:{status}")
    if file_id:
        msg = notify_photo(cid, file_id, caption=text, reply_markup=markup)
        screens.setdefault(cid, []).append(msg.message_id)
    else:
        bot.send_message(cid, text, reply_markup=markup)


def draft_broadcast(m):
    if not m.text:
        return ask(m.chat.id, "فقط متن بفرست.", draft_broadcast)
    drafts[m.chat.id] = {"text": m.text, "buttons": set()}
    preview(m.chat.id)


def broadcast(text, chosen=()):
    sent = failed = 0
    for (uid,) in q("SELECT id FROM users WHERE COALESCE(blocked,0)=0")[0]:
        try:
            notify(uid, html.escape(text), reply_markup=shortcut_markup(chosen))
            sent += 1
        except Exception:
            failed += 1
        time.sleep(0.05)
    notify(ADMIN_ID, f"📣 پیام همگانی: {sent} ارسال، {failed} ناموفق.")


# ---------- بک‌آپ ----------
def make_backup():
    path = f"backup-{datetime.now():%Y%m%d-%H%M}.db"
    source, target = sqlite3.connect("panel_bot.db"), sqlite3.connect(path)
    try:
        source.backup(target)
    finally:
        source.close()
        target.close()
    return path


def send_backup():
    path = make_backup()
    try:
        with open(path, "rb") as f:
            bot.send_document(ADMIN_ID, f, caption="💾 بک‌آپ ربات\n⚠️ رمزها داخلش هست؛ برای کسی نفرست.")
    finally:
        os.remove(path)


def auto_backup():
    today = datetime.now().strftime("%Y-%m-%d")
    if setting("auto_backup", "1") == "1" and setting("last_backup") != today:
        send_backup()
        set_setting("last_backup", today)


def backup_screen(cid):
    auto = setting("auto_backup", "1") == "1"
    bot.send_message(cid, card("💾 بک‌آپ", f"بک‌آپ خودکار روزانه: {'✅ روشن' if auto else '⛔ خاموش'}"),
                     reply_markup=kb(("📥 دریافت بک‌آپ الان", "a_backup"), ("📤 بازیابی از فایل", "a_restore"),
                                     ("⛔ خاموش کردن خودکار" if auto else "✅ روشن کردن خودکار", "a_auto")))


def valid_backup(path):
    try:
        con = sqlite3.connect(path)
        try:
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            healthy = con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        finally:
            con.close()
        return healthy and {"users", "panels", "plans", "orders", "settings", "topups"} <= tables
    except sqlite3.Error:
        return False


def restore_file(m):
    doc = getattr(m, "document", None)
    if not doc or doc.file_size > 20 * 1024 * 1024:
        return ask(m.chat.id, "فایل بک‌آپ (.db) را بفرست.", restore_file, to=back("a_bk"))
    with open("restore.tmp", "wb") as f:
        f.write(bot.download_file(bot.get_file(doc.file_id).file_path))
    if not valid_backup("restore.tmp"):
        os.remove("restore.tmp")
        return bot.send_message(m.chat.id, "❌ این فایل بک‌آپ معتبر این ربات نیست.",
                                reply_markup=kb(back("a_bk")))
    bot.send_message(m.chat.id, "⚠️ همه اطلاعات فعلی با این فایل جایگزین می‌شود.",
                     reply_markup=kb([("✅ بازیابی", "a_dorestore"), ("❌ لغو", "a_bk")]))


def do_restore(cid):
    if not os.path.exists("restore.tmp"):
        return
    os.replace(make_backup(), "before-restore.db")
    source, target = sqlite3.connect("restore.tmp"), sqlite3.connect("panel_bot.db")
    try:
        source.backup(target)
    finally:
        source.close()
        target.close()
    os.remove("restore.tmp")
    notify(cid, "✅ بازیابی شد. ربات تا چند ثانیه دیگر دوباره بالا می‌آید.")
    threading.Timer(2, os._exit, (0,)).start()  # systemd دوباره اجرا می‌کند


# ---------- عضویت اجباری ----------
q("CREATE TABLE IF NOT EXISTS channels(username TEXT PRIMARY KEY, title TEXT)")


def missing_channels(uid):
    if uid == ADMIN_ID:
        return []
    missing = []
    for username, title in q("SELECT username, title FROM channels")[0]:
        try:
            if bot.get_chat_member(username, uid).status in ("left", "kicked"):
                missing.append((username, title))
        except Exception as e:  # اگر ربات از ادمینی حذف شده، کاربر گیر نکند
            print("join check:", username, e)
    return missing


def must_join(cid, uid, retry=False):
    missing = missing_channels(uid)
    if not missing:
        return False
    markup = InlineKeyboardMarkup()
    for number_, (username, title) in enumerate(missing, 1):
        markup.row(Btn(f"📢 عضویت در {title} ({number_})" if len(missing) > 1 else f"📢 عضویت در {title}",
                       url=f"https://t.me/{username[1:]}", style="primary"))
    markup.row(Btn("✅ عضو شدم، ورود به ربات", callback_data="joined", style="success"))
    warning = "❗️ <b>هنوز عضو نشده‌ای.</b> اول عضو شو، بعد دوباره بزن.\n\n" if retry else ""
    bot.send_message(cid, card("🔐 یک قدم تا ورود",
                               warning + "👋 خوش آمدی!\n\n"
                               "برای استفاده از ربات، اول در کانال ما عضو شو 👇\n\n"
                               "🎁 اخبار، تخفیف‌ها و اطلاعیه‌ها آنجا منتشر می‌شود.\n\n"
                               "1️⃣ دکمه آبی را بزن و عضو شو\n"
                               "2️⃣ برگرد و دکمه سبز را بزن"), reply_markup=markup)
    return True


def join_screen(cid):
    rows = q("SELECT username, title FROM channels")[0]
    bot.send_message(cid, card("📢 عضویت اجباری",
                               "ربات باید در هر کانال ادمین باشد." if rows else "هنوز کانالی اضافه نشده."),
                     reply_markup=kb(*[(f"🗑 {t} ┃ {u}", f"a_jdel:{u}") for u, t in rows],
                                     ("➕ افزودن کانال", "a_jadd")))


def save_channel(m):
    username = "@" + (m.text or "").strip().replace("https://t.me/", "").lstrip("@")
    try:
        chat = bot.get_chat(username)
        assert bot.get_chat_member(username, bot.get_me().id).status == "administrator"
    except Exception:
        return ask(m.chat.id, "❌ کانال پیدا نشد یا ربات در آن ادمین نیست.\nیوزرنیم را دوباره بفرست:",
                   save_channel)
    q("INSERT OR REPLACE INTO channels VALUES(?,?)", (username, chat.title))
    join_screen(m.chat.id)


# ---------- پیام همگانی با دکمه میانبر ----------
SHORTCUTS = {"buy": "🛒 خرید پنل", "test": "🧪 اکانت تست", "wallet": "👛 کیف پول",
             "list": "📂 پنل‌های من", "help": "📖 راهنما"}


def shortcut_markup(chosen):
    return kb(*[(label, f"go:{k}") for k, label in SHORTCUTS.items() if k in chosen]) if chosen else None


def preview(cid):
    draft = drafts[cid]
    toggles = [(f"{'✅' if k in draft['buttons'] else '⬜'} {label}", f"a_btn:{k}")
               for k, label in SHORTCUTS.items()]
    bot.send_message(cid, card("📣 پیش‌نمایش", html.escape(draft["text"]) +
                               "\n\n👇 دکمه‌هایی که زیر پیام بیاید را انتخاب کن"),
                     reply_markup=kb(*[toggles[i:i + 2] for i in range(0, len(toggles), 2)],
                                     [("✅ ارسال به همه", "a_send"), ("❌ لغو", "a_cancel")]))


def open_shortcut(cid, uid, key):
    if key == "buy":
        buy_menu(cid)
    elif key == "test":
        make_tests(cid, uid)
    elif key == "wallet":
        wallet_menu(cid, uid)
    elif key == "list":
        order_list(cid, "status='done' AND user_id=?", (uid,), "mine")
    elif key == "help":
        help_menu(cid)


# ---------- انتقال مالکیت ----------
def ask_receiver(m, oid):
    uid, cid = m.from_user.id, m.chat.id
    back_to = back(f"mine:{oid}")
    try:
        target = number(m.text)
        assert target != uid and one("SELECT 1 FROM users WHERE id=? AND COALESCE(blocked,0)=0", (target,))
    except (ValueError, AssertionError):
        return ask(cid, "آیدی معتبر نیست. گیرنده باید ربات را استارت کرده باشد. دوباره بفرست:",
                   ask_receiver, oid, to=back_to)
    name = one("SELECT name FROM users WHERE id=?", (target,))[0]
    bot.send_message(cid, card("🤝 تایید انتقال",
                               f"پنل به {html.escape(name or '-')} (<code>{target}</code>) منتقل می‌شود.\n"
                               "رمز عوض می‌شود و دیگر به آن دسترسی نداری."),
                     reply_markup=kb(("✅ انتقال بده", f"m_give2:{oid}-{target}"), back_to))


def give_panel(cid, o, oid, target):
    if not one("SELECT 1 FROM users WHERE id=? AND COALESCE(blocked,0)=0", (target,)):
        return
    password = make_password()
    by_name(o["sid"], "PUT", "admin", o["user"], json={"password": password})
    q("UPDATE orders SET user_id=?, password=?, warned=0 WHERE id=?", (target, password, oid))
    bot.send_message(cid, "✅ پنل منتقل شد.", reply_markup=kb(HOME))
    try:
        notify(target, "🎁 یک پنل به حساب تو منتقل شد.",
               reply_markup=kb(("📂 دیدن پنل", f"mine:{oid}")))
    except Exception:
        pass


# ---------- پشتیبانی و سوالات متداول ----------
FAQ = [
    ("💳 چطور کیف پول را شارژ کنم؟",
     "از «👛 کیف پول» ← «افزایش موجودی» مبلغ را انتخاب کن، واریز کن و عکس رسید را بفرست.\n"
     "بعد از تایید مدیریت، موجودی اضافه می‌شود."),
    ("🛒 چطور پنل بخرم؟",
     "«🛒 خرید پنل نمایندگی» ← انتخاب پنل و حجم ← کارت به کارت یا کیف پول.\n"
     "با کیف پول بلافاصله و با کارت بعد از تایید رسید ساخته می‌شود."),
    ("🔑 یوزر و رمز پنلم کجاست؟",
     "«📂 پنل‌های من» ← روی پنل بزن. یوزر، رمز و دکمه ورود آنجاست.\n"
     "از همان‌جا می‌توانی رمز جدید هم بگیری."),
    ("👤 چطور کاربر بسازم؟",
     "داخل پنلت «ساخت کاربر» را بزن، بعد اسم، حجم و روز را بفرست.\n"
     "کیوآر کد و لینک ساب را تحویل می‌گیری."),
    ("➕ حجم پنلم تمام شده، چه کنم؟",
     "داخل پنل «افزایش حجم» را بزن و از کیف پول پرداخت کن."),
    ("🧪 اکانت تست چند بار می‌شود گرفت؟",
     "از هر پنلی که تست فعال دارد، یک بار."),
]


def support_menu(cid):
    markup = InlineKeyboardMarkup()
    for i, (question, _) in enumerate(FAQ):
        markup.row(Btn(question, callback_data=f"faq:{i}", style="primary"))
    support = setting("support")
    if support:
        markup.row(Btn("💬 گفتگو با پشتیبانی", url=f"https://t.me/{support}", style="success"))
    markup.row(Btn(HOME[0], callback_data=HOME[1]))
    bot.send_message(cid, card("🎧 مرکز پشتیبانی",
                               "👋 سلام، چطور کمکت کنیم؟\n\n"
                               "📚 <b>سوالات متداول:</b> جواب سریع را از دکمه‌ها بگیر.\n\n"
                               + ("💬 جوابت را پیدا نکردی؟ دکمه سبز را بزن." if support
                                  else "پشتیبانی آنلاین هنوز تنظیم نشده.")),
                     reply_markup=markup)


def faq_answer(cid, index):
    question, answer = FAQ[index]
    markup = InlineKeyboardMarkup()
    support = setting("support")
    if support:
        markup.row(Btn("💬 هنوز مشکل دارم", url=f"https://t.me/{support}", style="success"))
    markup.row(Btn("🔙 بازگشت", callback_data="support"))
    bot.send_message(cid, card(question, answer), reply_markup=markup)


# ---------- کد تخفیف ----------
q("CREATE TABLE IF NOT EXISTS coupons(code TEXT PRIMARY KEY, percent INTEGER, max_uses INTEGER)")
q("CREATE TABLE IF NOT EXISTS coupon_uses(code TEXT, user_id INTEGER, PRIMARY KEY(code, user_id))")
for table, column, kind in (("orders", "code", "TEXT"), ("orders", "full_price", "INTEGER"),
                            ("topups", "bonus", "INTEGER DEFAULT 0"), ("topups", "code", "TEXT")):
    if column not in [c[1] for c in q(f"PRAGMA table_info({table})")[0]]:
        q(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")


if "expires" not in [c[1] for c in q("PRAGMA table_info(coupons)")[0]]:
    q("ALTER TABLE coupons ADD COLUMN expires INTEGER")


def normalize(text):
    return (text or "").strip().translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")).upper()


def coupon_percent(code, uid):
    """درصد تخفیف، یا None اگر کد برای این کاربر قابل استفاده نیست"""
    row = one("SELECT percent, max_uses FROM coupons WHERE code=? AND COALESCE(expires, 9e18)>?",
              (code, time.time()))
    if not row or one("SELECT 1 FROM coupon_uses WHERE code=? AND user_id=?", (code, uid)):
        return None
    return row[0] if one("SELECT COUNT(*) FROM coupon_uses WHERE code=?", (code,))[0] < row[1] else None


def claim_coupon(code, uid):
    # مهلت اضافه برای کسی که قبل از انقضا فاکتور گرفته است
    with lock:
        if not one("SELECT 1 FROM coupons WHERE code=? AND COALESCE(expires, 9e18)>?",
                   (code, time.time() - MATCH_WINDOW)):
            return False
        return bool(q("INSERT OR IGNORE INTO coupon_uses VALUES(?,?)", (code, uid))[2])


def release_coupon(code, uid):
    if code:
        q("DELETE FROM coupon_uses WHERE code=? AND user_id=?", (code, uid))


def has_coupons():
    return bool(one("""SELECT 1 FROM coupons c WHERE COALESCE(c.expires, 9e18)>? AND
                       (SELECT COUNT(*) FROM coupon_uses u WHERE u.code=c.code) < c.max_uses""",
                    (time.time(),)))


def ask_coupon(cid, skip, back_to, handler, arg, note=""):
    """کد را تایپ می‌کند یا «خیر» را می‌زند"""
    markup = InlineKeyboardMarkup()
    markup.row(Btn("❌ خیر، ادامه بده", callback_data=skip, style="primary"))
    markup.row(Btn("🔙 بازگشت", callback_data=back_to))
    msg = bot.send_message(cid, card("🎁 کد تخفیف داری؟",
                                     note + "اگر داری همین‌جا بنویس و بفرست.\nاگر نداری «خیر» را بزن."),
                           reply_markup=markup)
    bot.register_next_step_handler(msg, step, handler, (arg,), None)


BAD_CODE = "❌ <b>کد معتبر نیست، منقضی شده یا قبلاً استفاده کرده‌ای.</b>\n\n"


def card_start(cid, uid, oid):
    row = one("SELECT panel_id, code FROM orders WHERE id=? AND user_id=? AND status='new'", (oid, uid))
    if not row:
        return
    if row[1] or not has_coupons():
        return pay_by_card(cid, uid, oid)
    ask_coupon(cid, f"cardgo:{oid}", f"p:{row[0]}", order_coupon, oid)


def order_coupon(m, oid):
    uid, cid = m.from_user.id, m.chat.id
    code = normalize(m.text)
    percent = coupon_percent(code, uid)
    row = one("""SELECT panel_id, COALESCE(full_price, price) FROM orders
                 WHERE id=? AND user_id=? AND status='new'""", (oid, uid))
    if not row:
        return
    pid, full = row
    if percent is None:
        return ask_coupon(cid, f"cardgo:{oid}", f"p:{pid}", order_coupon, oid, BAD_CODE)
    q("UPDATE orders SET price=?, full_price=?, code=? WHERE id=?",
      (full * (100 - percent) // 100, full, code, oid))
    pay_by_card(cid, uid, oid)


def order_screen(cid, uid, oid):
    row = one("""SELECT panel_id, gb, price, full_price, code FROM orders
                 WHERE id=? AND user_id=? AND status='new'""", (oid, uid))
    if not row:
        return
    pid, gb, price, full, code = row
    off = f"🎁 تخفیف ({code}): {full - price:,} تومان\n" if code else ""
    bot.send_message(cid, card("🧾 پیش‌فاکتور", f"📦 حجم: {size(gb)}\n{off}💰 مبلغ: <b>{price:,}</b> تومان\n"
                                                 f"👛 موجودی تو: {balance(uid):,} تومان"),
                     reply_markup=kb(("💳 کارت به کارت", f"card:{oid}"),
                                     ("👛 پرداخت از کیف پول", f"pay:{oid}"), back(f"p:{pid}")))


def topup_coupon(m, amount):
    code = normalize(m.text)
    if coupon_percent(code, m.from_user.id) is None:
        return ask_coupon(m.chat.id, f"nocp:{amount}", "top", topup_coupon, amount, BAD_CODE)
    topup_invoice(m.chat.id, amount, code)


def topup_invoice(cid, amount, code=None):
    percent = coupon_percent(code, cid) if code else None
    pay_now = amount * (100 - percent) // 100 if percent else amount
    tid, due = new_payment(cid, pay_now)
    if percent:
        q("UPDATE topups SET bonus=?, code=? WHERE id=?", (amount - pay_now, code, tid))
    invoice_screen(cid, tid, due, "شارژ کیف پول", amount, amount - pay_now)


def codes_screen(cid):
    rows = q("""SELECT c.code, c.percent, c.expires,
                (SELECT COUNT(*) FROM coupon_uses u WHERE u.code=c.code) FROM coupons c""")[0]
    lines = []
    for code, percent, expires, used in rows:
        left = None if expires is None else expires - time.time()
        state = ("بدون انقضا" if left is None else "⛔ منقضی" if left <= 0
                 else f"⏳ {int(left // 3600)} ساعت و {int(left % 3600 // 60)} دقیقه")
        lines.append(f"• <code>{html.escape(code)}</code> ┃ {percent}٪ ┃ {state} ┃ {used} استفاده")
    bot.send_message(cid, card("🎁 کدهای تخفیف", "\n".join(lines) or "هنوز کدی نیست."),
                     reply_markup=kb(*[(f"🗑 حذف {r[0]}", f"a_cdel:{r[0]}") for r in rows],
                                     ("➕ کد جدید", "a_cadd")))


def code_name(m):
    code = normalize(m.text)
    if not (2 <= len(code) <= 20 and code.isalnum()):
        return ask(m.chat.id, "فقط حرف یا عدد، بدون فاصله (۲ تا ۲۰ حرف). دوباره بفرست:", code_name)
    ask(m.chat.id, "۲ از ۳ ┃ چند درصد تخفیف؟ (مثال: 10)", code_percent, code, to=back("a_cadd"))


def code_percent(m, code):
    try:
        percent = number(normalize(m.text).rstrip("%٪"))
        assert 1 <= percent <= 90
    except (ValueError, AssertionError):
        return ask(m.chat.id, "عدد بین ۱ تا ۹۰ بفرست:", code_percent, code, to=back("a_cadd"))
    ask(m.chat.id, "۳ از ۳ ┃ چند ساعت اعتبار داشته باشد؟ (مثال: 3)", code_hours, code, percent,
        to=back("a_cadd"))


def code_hours(m, code, percent):
    try:
        hours = number(normalize(m.text))
        assert 1 <= hours <= 8760
    except (ValueError, AssertionError):
        return ask(m.chat.id, "فقط تعداد ساعت را بفرست (مثال: 3):", code_hours, code, percent,
                   to=back("a_cadd"))
    q("DELETE FROM coupon_uses WHERE code=?", (code,))  # کد تازه، استفاده‌ها از صفر
    q("INSERT OR REPLACE INTO coupons(code,percent,max_uses,expires) VALUES(?,?,?,?)",
      (code, percent, 10 ** 9, int(time.time()) + hours * 3600))
    codes_screen(m.chat.id)


def change_amount(m, tid):
    try:
        amount = number(m.text)
        assert 1000 <= amount <= 1_000_000_000
    except (ValueError, AssertionError):
        return ask(m.chat.id, "مبلغ واریزشده را به تومان بفرست:", change_amount, tid)
    q("UPDATE topups SET amount=?, bonus=0, code=NULL WHERE id=? AND status='review'", (amount, tid))
    receipt_screen(m.chat.id, tid)


# ---------- تایید خودکار کارت به کارت (پیامک از ماکرودروید) ----------
q("CREATE TABLE IF NOT EXISTS sms(hash TEXT PRIMARY KEY, created INTEGER)")
SMS_PORT = int(os.environ.get("SMS_PORT", "8787"))
MATCH_WINDOW = 3600  # مهلت واریز: یک ساعت


def auto_on():
    return setting("sms_on", "0") == "1"


def sms_key():
    if not setting("sms_key"):
        set_setting("sms_key", secrets.token_urlsafe(24))
    return setting("sms_key")


def new_payment(uid, amount, order_id=None):
    """یک پرداخت در انتظار می‌سازد؛ در حالت خودکار مبلغ یکتا می‌شود"""
    with lock:
        used = {r[0] for r in q("SELECT amount FROM topups WHERE created>?",
                                (int(time.time()) - 2 * MATCH_WINDOW,))[0]}
        free = [amount + i for i in range(1, 1000) if amount + i not in used]
        due = secrets.choice(free) if free else amount
        tid = q("INSERT INTO topups(user_id,amount,status,order_id,created) VALUES(?,?,'waiting',?,?)",
                (uid, due, order_id, int(time.time())))[1]
    return tid, due


if "msg_id" not in [c[1] for c in q("PRAGMA table_info(topups)")[0]]:
    q("ALTER TABLE topups ADD COLUMN msg_id INTEGER")


def invoice_screen(uid, tid, due, subject, requested, off=0):
    """فاکتور کارت به کارت؛ مبلغ و شماره کارت با لمس کپی می‌شوند"""
    number_ = setting("card_number")
    auto = auto_on()
    dots = "➖" * 10
    text = ("⚡️ <b>فاکتور کارت به کارت</b>" + (" (تایید خودکار و آنی)" if auto else "") + "\n\n"
            f"🧾 کد فاکتور: <code>PS-{tid:05d}</code>\n"
            f"🛍 بابت: {subject}\n"
            f"🔹 مبلغ سفارش: {requested:,} تومان\n")
    if off:
        text += f"🎁 تخفیف شما: {off:,} تومان\n"
    text += (f"{dots}\n"
             "💵 <b>مبلغ دقیق واریز به ریال</b> (روی عدد بزن تا کپی شود):\n\n"
             f"👉  <code>{due * 10}</code>  ریال  👈\n"
             f"{dots}\n"
             "⚠️ <b>همین عدد را کپی کن و بدون هیچ تغییری در برنامه بانکت وارد کن.</b>\n\n")
    if number_:
        text += (f"💳 شماره کارت (لمس کن تا کپی شود):\n<code>{number_}</code>\n"
                 f"👤 به نام: <b>{html.escape(setting('card_name'))}</b>\n\n")
    else:
        text += f"{card_info()}\n\n"
    if auto:
        text += ("⏱ مهلت واریز: <b>۶۰ دقیقه</b>\n"
                 "✅ <b>اگر مبلغ دقیق را بزنی، تایید خودکار انجام می‌شود</b> و لازم نیست رسید بفرستی.")
    else:
        text += "📸 بعد از واریز مبلغ دقیق، <b>عکس رسید</b> را بفرست تا تایید شود."
    markup = InlineKeyboardMarkup()
    markup.row(Btn("✏️ مبلغ را اشتباه زدم / ارسال دستی فیش", callback_data=f"rcpt:{tid}", style="primary"))
    markup.row(Btn("❌ لغو فاکتور", callback_data=f"cancel:{tid}", style="danger"))
    msg = bot.send_message(uid, text, reply_markup=markup)
    q("UPDATE topups SET msg_id=? WHERE id=?", (msg.message_id, tid))
    # اگر همین‌جا عکس بفرستد هم ثبت می‌شود
    bot.register_next_step_handler(msg, step, topup_receipt, (tid,), None)


def deposit_rial(text):
    clean = "".join(c for c in text if c not in "\u200e\u200f\u202a\u202b\u202c\u2066\u2067\u2068\u2069")
    # فقط خطی که واریز است (علامت +)؛ مانده حساب نادیده گرفته می‌شود
    found = re.search(r"^\s*(?:\+\s*([\d,٬]+)|([\d,٬]+)\s*\+)\s*$", clean, re.M)
    if not found:
        return None
    return int((found.group(1) or found.group(2)).replace(",", "").replace("٬", ""))


def sms_log(result, rial=None):
    amount = f"{rial // 10:,} تومان ┃ " if rial else ""
    set_setting("sms_last", f"{datetime.now():%m-%d %H:%M} ┃ {amount}{result}")


def handle_sms(text):
    rial = deposit_rial(text)
    if not auto_on():
        sms_log("رسید، ولی تایید خودکار خاموش است", rial)
        return "off"
    if not rial or rial % 10:
        # متن ذخیره نمی‌شود؛ فقط دلیل رد شدن
        sms_log(f"رسید ({len(text)} حرف)، ولی مبلغ واریز با علامت + پیدا نشد")
        return "ignored"
    digest = hashlib.sha256(" ".join(text.split()).encode()).hexdigest()
    if not q("INSERT OR IGNORE INTO sms VALUES(?,?)", (digest, int(time.time())))[2]:
        sms_log("تکراری", rial)
        return "duplicate"
    rows = q("""SELECT id FROM topups WHERE amount=? AND status IN ('waiting','review') AND created>?""",
             (rial // 10, int(time.time()) - MATCH_WINDOW))[0]
    if len(rows) != 1:
        sms_log("فاکتوری با این مبلغ پیدا نشد", rial)
        return "no match"
    review(rows[0][0], True, auto=True)
    sms_log(f"✅ تایید شد (#{rows[0][0]})", rial)
    return f"approved #{rows[0][0]}"


class SmsHandler(BaseHTTPRequestHandler):
    timeout = 15

    def reply(self, code, text):
        self.send_response(code)
        self.end_headers()
        self.wfile.write(text.encode())

    def serve(self):
        url = urlparse(self.path)
        given = parse_qs(url.query).get("key", [""])[0]
        if not hmac.compare_digest(given.encode(), sms_key().encode()):
            return self.reply(403, "forbidden")
        try:
            if url.path == "/ping":
                set_setting("last_ping", str(int(time.time())))
                return self.reply(200, "ok")
            if url.path == "/sms" and self.command == "POST":
                length = int(self.headers.get("Content-Length", 0))
                if not 0 < length <= 4096:
                    return self.reply(400, "bad size")
                return self.reply(200, handle_sms(self.rfile.read(length).decode("utf-8", "replace")))
            self.reply(404, "not found")
        except Exception as e:
            print("sms:", e)
            self.reply(500, "error")

    do_GET = do_POST = serve

    def log_message(self, *args):  # کلید در لاگ ثبت نشود
        pass


def phone_alive():
    return time.time() - int(setting("last_ping", "0")) < 900


def check_phone():
    if not auto_on() or setting("last_ping", "0") == "0":
        return
    alerted = setting("phone_alerted") == "1"
    if not phone_alive() and not alerted:
        set_setting("phone_alerted", "1")
        notify(ADMIN_ID, "⚠️ گوشی بیش از ۱۵ دقیقه است خبری نداده. ماکرودروید و اینترنت را بررسی کن.")
    elif phone_alive() and alerted:
        set_setting("phone_alerted", "0")
        notify(ADMIN_ID, "✅ گوشی دوباره وصل شد.")


def start_sms_server():
    try:
        httpd = ThreadingHTTPServer(("0.0.0.0", SMS_PORT), SmsHandler)
    except OSError as e:
        return print("sms server:", e)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def monitor():
        while True:
            time.sleep(60)
            try:
                check_phone()
            except Exception as e:
                print("phone check:", e)

    threading.Thread(target=monitor, daemon=True).start()


def server_ip():
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))
        return probe.getsockname()[0]
    except OSError:
        return "IP_SERVER"
    finally:
        probe.close()


def sms_screen(cid):
    base, key = f"http://{server_ip()}:{SMS_PORT}", sms_key()
    seen = setting("last_ping", "0")
    phone = "🟢 وصل" if phone_alive() else ("🔴 قطع" if seen != "0" else "⚪ هنوز خبری نرسیده")
    bot.send_message(cid, card("🤖 تایید خودکار",
        f"وضعیت: {'✅ روشن' if auto_on() else '⛔ خاموش'}\n📱 گوشی: {phone}\n"
        f"📩 آخرین پیامک: {setting('sms_last', '-')}\n\n"
        f"<b>آدرس ارسال پیامک (POST):</b>\n<pre>{base}/sms?key={key}</pre>\n"
        f"<b>آدرس پینگ (GET هر ۵ دقیقه):</b>\n<pre>{base}/ping?key={key}</pre>\n"
        "این آدرس‌ها را به کسی نده."),
        reply_markup=kb(("⛔ خاموش کردن" if auto_on() else "✅ روشن کردن", "a_smstoggle"),
                        ("🔄 بروزرسانی", "a_sms"), ("🔑 ساخت کلید جدید", "a_smskey")))


@bot.callback_query_handler(func=lambda c: True)
def on_click(c):
    bot.answer_callback_query(c.id)
    cid, uid = c.message.chat.id, c.from_user.id
    add_user(c.from_user)
    if is_blocked(uid):
        return
    bot.clear_step_handler_by_chat_id(cid)
    key, _, val = c.data.partition(":")
    clear(cid)
    # رسید پرداخت و کیوآر کاربر پاک نمی‌شوند
    # پیام همگانی دکمه‌دار هم می‌ماند
    if not getattr(c.message, "photo", None) and key != "go":
        delete(cid, c.message.message_id)
    if key in ("a_ok", "a_no") and uid == ADMIN_ID:
        delete(cid, c.message.message_id)
    if must_join(cid, uid, retry=key == "joined"):
        return
    if key == "joined":
        bot.send_message(cid, "✅ خوش آمدی!", reply_markup=main_menu(uid))
    elif key == "support":
        support_menu(cid)
    elif key == "faq":
        faq_answer(cid, int(val))
    elif key == "go":
        open_shortcut(cid, uid, val)
    elif key == "home":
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
    elif key in ("rcpt", "cancel"):
        tid = int(val)
        if not one("SELECT 1 FROM topups WHERE id=? AND user_id=? AND status='waiting'", (tid, uid)):
            bot.send_message(cid, "این فاکتور قبلاً ثبت، تایید یا لغو شده است.", reply_markup=kb(HOME))
        elif key == "rcpt":
            ask(cid, "📸 عکس رسید را بفرست:", topup_receipt, tid, to=back("wallet"))
        else:
            q("UPDATE topups SET status='cancelled' WHERE id=?", (tid,))
            bot.send_message(cid, "❌ فاکتور لغو شد.", reply_markup=kb(HOME))
    elif key == "nocp":
        if 1000 <= int(val) <= 1_000_000_000:
            topup_invoice(cid, int(val))
    elif key == "card":
        card_start(cid, uid, int(val))
    elif key == "cardgo":
        pay_by_card(cid, uid, int(val))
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
start_sms_server()
bot.infinity_polling()
