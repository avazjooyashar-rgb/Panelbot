"""ربات فروش پنل نمایندگی PasarGuard
pip install pyTelegramBotAPI requests
"""
import html
import os
import secrets
import sqlite3
import string

import requests
import telebot
from telebot.types import InlineKeyboardButton as Btn, InlineKeyboardMarkup, ReplyKeyboardMarkup

BOT_TOKEN = os.environ["BOT_TOKEN"]
ADMIN_ID = int(os.environ["ADMIN_ID"])
CARD = os.environ.get("CARD", "شماره کارت هنوز تنظیم نشده (حالت تست)")

GB = 1024 ** 3
SUPER = "👑 سوپر ادمین"
pending = {}  # پنل در حال ساخت
bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")


def q(sql, args=()):
    con = sqlite3.connect("panel_bot.db", timeout=20)
    try:
        with con:
            cur = con.execute(sql, args)
            return cur.fetchall(), cur.lastrowid, cur.rowcount
    finally:
        con.close()


q("""CREATE TABLE IF NOT EXISTS panels(id INTEGER PRIMARY KEY, name TEXT,
     role_id INTEGER, per_gb INTEGER)""")
q("""CREATE TABLE IF NOT EXISTS plans(id INTEGER PRIMARY KEY, panel_id INTEGER,
     gb INTEGER, price INTEGER)""")
q("""CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY, user_id INTEGER,
     panel_id INTEGER, gb INTEGER, price INTEGER, status TEXT, username TEXT)""")


q("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")


def get_conn():
    rows, _, _ = q("SELECT key, value FROM settings")
    return dict(rows)


def kb(*buttons):
    m = InlineKeyboardMarkup(row_width=1)
    m.add(*[Btn(text, callback_data=data) for text, data in buttons])
    return m


# ---------- PasarGuard ----------
def make_password():
    groups = [string.ascii_lowercase, string.ascii_uppercase, string.digits, "!@#%*"]
    chars = [secrets.choice(g) for g in groups for _ in range(4)]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def login(url, user, password):
    r = requests.post(f"{url}/api/admin/token",
                      data={"username": user, "password": password}, timeout=20)
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def get_roles():
    conn = get_conn()
    headers = login(conn["url"], conn["user"], conn["password"])
    r = requests.get(f"{conn['url']}/api/admin-roles/simple", headers=headers, timeout=20)
    r.raise_for_status()
    data = r.json()
    roles = data if isinstance(data, list) else data["roles"]
    # نقش‌های مالک و مدیر کل نباید به خریدار داده شود
    return [x for x in roles
            if x["id"] != 1 and x["name"].lower() not in ("owner", "administrator")]


def create_admin(role_id, gb):
    conn = get_conn()
    if not conn:
        raise RuntimeError("اول از مدیریت، پنل را وصل کن.")
    url = conn["url"]
    headers = login(url, conn["user"], conn["password"])
    username = "rs" + secrets.token_hex(4)
    password = make_password()
    body = {"username": username, "password": password,
            "role_id": role_id, "data_limit": gb * GB}
    r = requests.post(f"{url}/api/admin", json=body, headers=headers, timeout=20)
    if not r.ok:
        raise RuntimeError(f"{r.status_code}: {r.text[:500]}")
    return url, username, password


# ---------- خریدار ----------
@bot.message_handler(commands=["start"])
def start(m):
    rows, _, _ = q("SELECT id, name FROM panels")
    buttons = [(name, f"p:{pid}") for pid, name in rows]
    if m.from_user.id == ADMIN_ID:
        menu = ReplyKeyboardMarkup(resize_keyboard=True)
        menu.add(SUPER)
        bot.send_message(m.chat.id, "سلام ادمین 👋", reply_markup=menu)
    bot.send_message(m.chat.id, "🌩 پنل مورد نظرت رو انتخاب کن:", reply_markup=kb(*buttons))


@bot.message_handler(func=lambda m: m.text == SUPER and m.from_user.id == ADMIN_ID)
def super_admin(m):
    admin_menu(m.chat.id)


def show_plans(chat_id, pid):
    rows, _, _ = q("SELECT id, gb, price FROM plans WHERE panel_id=? ORDER BY gb", (pid,))
    buttons = [(f"💎 {gb} گیگ ┃ {price:,} تومان", f"b:{i}") for i, gb, price in rows]
    buttons.append(("✏️ مقدار دلخواه", f"c:{pid}"))
    bot.send_message(chat_id, "حجم رو انتخاب کن:", reply_markup=kb(*buttons))


def make_order(chat_id, user_id, pid, gb, price):
    _, oid, _ = q("INSERT INTO orders(user_id,panel_id,gb,price,status) VALUES(?,?,?,?,'new')",
                  (user_id, pid, gb, price))
    msg = bot.send_message(chat_id, f"حجم: {gb} گیگ\nمبلغ: <b>{price:,}</b> تومان\n\n"
                           f"{html.escape(CARD)}\n\nبعد از واریز، عکس رسید رو بفرست.")
    bot.register_next_step_handler(msg, receipt, oid)


def receipt(m, oid):
    if m.text and (m.text.startswith("/") or m.text == SUPER):
        return super_admin(m) if m.text == SUPER and m.from_user.id == ADMIN_ID else start(m)
    if not m.photo:
        msg = bot.send_message(m.chat.id, "فقط عکس رسید رو بفرست.")
        return bot.register_next_step_handler(msg, receipt, oid)
    q("UPDATE orders SET status='review' WHERE id=? AND status='new'", (oid,))
    rows, _, _ = q("SELECT gb, price FROM orders WHERE id=?", (oid,))
    gb, price = rows[0]
    bot.send_photo(ADMIN_ID, m.photo[-1].file_id,
                   caption=f"سفارش #{oid}\nکاربر: {m.from_user.id}\n{gb} گیگ - {price:,} تومان",
                   reply_markup=kb(("✅ تایید", f"ok:{oid}"), ("❌ رد", f"no:{oid}")))
    bot.send_message(m.chat.id, "رسید ثبت شد، منتظر تایید باش ⏳")


def custom_gb(m, pid):
    if m.text and m.text.startswith("/"):
        return start(m)
    try:
        gb = int(m.text)
        assert 1 <= gb <= 100_000
    except (TypeError, ValueError, AssertionError):
        msg = bot.send_message(m.chat.id, "فقط عدد بفرست (گیگ).")
        return bot.register_next_step_handler(msg, custom_gb, pid)
    rows, _, _ = q("SELECT per_gb FROM panels WHERE id=?", (pid,))
    make_order(m.chat.id, m.from_user.id, pid, gb, gb * rows[0][0])


# ---------- مدیریت ----------
def admin_menu(chat_id):
    rows, _, _ = q("SELECT id, name FROM panels")
    buttons = [(f"🛠 {name}", f"ap:{pid}") for pid, name in rows]
    buttons.append(("➕ پنل جدید", "newpanel"))
    url = get_conn().get("url")
    buttons.append(("🔌 تغییر اتصال پنل" if url else "🔌 اتصال پنل", "connect"))
    bot.send_message(chat_id, "مدیریت:", reply_markup=kb(*buttons))


def ask(chat_id, text, handler, *args):
    msg = bot.send_message(chat_id, text)
    bot.register_next_step_handler(msg, handler, *args)


def conn_url(m):
    url = (m.text or "").strip().rstrip("/").removesuffix("/dashboard")
    if not url.startswith(("https://", "http://")):
        return bot.send_message(m.chat.id, "آدرس باید با https:// شروع شود.")
    ask(m.chat.id, "یوزرنیم ادمین پنل:", conn_user, url)


def conn_user(m, url):
    if not m.text or m.text.startswith("/"):
        return bot.send_message(m.chat.id, "لغو شد.")
    ask(m.chat.id, "رمز ادمین پنل:", conn_pass, url, m.text.strip())


def conn_pass(m, url, user):
    if not m.text or m.text.startswith("/"):
        return bot.send_message(m.chat.id, "لغو شد.")
    try:
        bot.delete_message(m.chat.id, m.message_id)  # رمز در چت نماند
    except Exception:
        pass
    try:
        login(url, user, m.text)
    except Exception as e:
        return bot.send_message(m.chat.id, f"❌ وصل نشد:\n{html.escape(str(e))}")
    for key, value in (("url", url), ("user", user), ("password", m.text)):
        q("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, value))
    bot.send_message(m.chat.id, "✅ پنل وصل شد.")


def save_panel(m):
    try:
        name, per_gb = [x.strip() for x in m.text.split("|")]
        per_gb = int(per_gb)
        assert name and per_gb > 0
    except Exception:
        return bot.send_message(m.chat.id, "فرمت اشتباه بود.")
    try:
        roles = get_roles()
    except Exception as e:
        return bot.send_message(m.chat.id, f"❌ دریافت نقش‌ها نشد:\n{html.escape(str(e))}")
    if not roles:
        return bot.send_message(m.chat.id, "اول در پنل یک نقش محدود (مثل operator) بساز.")
    pending[m.chat.id] = (name, per_gb)
    bot.send_message(m.chat.id, "خریدارهای این پنل چه نقشی بگیرند؟",
                     reply_markup=kb(*[(x["name"], f"r:{x['id']}") for x in roles]))


def save_plan(m, pid):
    try:
        gb, price = [int(x) for x in m.text.split("|")]
        assert gb > 0 and price > 0
    except Exception:
        return bot.send_message(m.chat.id, "فرمت اشتباه بود.")
    q("DELETE FROM plans WHERE panel_id=? AND gb=?", (pid, gb))
    q("INSERT INTO plans(panel_id,gb,price) VALUES(?,?,?)", (pid, gb, price))
    bot.send_message(m.chat.id, "✅ ذخیره شد.")


def save_per_gb(m, pid):
    if not (m.text or "").isdecimal() or int(m.text) <= 0:
        return bot.send_message(m.chat.id, "عدد معتبر نبود.")
    q("UPDATE panels SET per_gb=? WHERE id=?", (int(m.text), pid))
    bot.send_message(m.chat.id, "✅ ذخیره شد.")


def approve(c, oid):
    # قفل سفارش تا با دو بار زدن، دو پنل ساخته نشود
    _, _, n = q("UPDATE orders SET status='processing' WHERE id=? AND status='review'", (oid,))
    if not n:
        return
    rows, _, _ = q("""SELECT o.user_id, o.gb, p.role_id FROM orders o
                      JOIN panels p ON p.id=o.panel_id WHERE o.id=?""", (oid,))
    try:
        user_id, gb, role_id = rows[0]
        url, username, password = create_admin(role_id, gb)
    except Exception as e:
        q("UPDATE orders SET status='review' WHERE id=?", (oid,))
        return bot.send_message(ADMIN_ID, f"خطا در سفارش #{oid}:\n{html.escape(str(e))}")
    q("UPDATE orders SET status='done', username=? WHERE id=?", (username, oid))
    info = (f"✅ پنل شما ساخته شد\n\n🌐 {url}/dashboard/\n"
            f"👤 <code>{username}</code>\n🔑 <code>{password}</code>\n📦 {gb} گیگ")
    try:
        bot.send_message(user_id, info)
        bot.send_message(ADMIN_ID, f"سفارش #{oid} تحویل شد.")
    except Exception:
        bot.send_message(ADMIN_ID, f"ارسال به کاربر {user_id} نشد:\n\n{info}")


@bot.callback_query_handler(func=lambda c: True)
def on_click(c):
    bot.answer_callback_query(c.id)
    cid, uid = c.message.chat.id, c.from_user.id
    bot.clear_step_handler_by_chat_id(cid)
    key, _, val = c.data.partition(":")
    if key == "p":
        show_plans(cid, int(val))
    elif key == "c":
        ask(cid, "چند گیگ می‌خوای؟", custom_gb, int(val))
    elif key == "b":
        rows, _, _ = q("SELECT panel_id, gb, price FROM plans WHERE id=?", (int(val),))
        if rows:
            make_order(cid, uid, *rows[0])
    elif uid != ADMIN_ID:
        return
    elif key == "connect":
        ask(cid, "آدرس پنل رو بفرست:\nمثال: https://panel.example.com:8000", conn_url)
    elif key == "newpanel":
        if not get_conn():
            return bot.send_message(cid, "اول «🔌 اتصال پنل» را بزن.")
        ask(cid, "بفرست: نام | قیمت هر گیگ\n"
                 "مثال: مولتی لوکیشن مستقیم | 2000", save_panel)
    elif key == "r":
        if cid not in pending:
            return
        name, per_gb = pending.pop(cid)
        q("INSERT INTO panels(name,role_id,per_gb) VALUES(?,?,?)", (name, int(val), per_gb))
        bot.send_message(cid, "✅ پنل ساخته شد. حالا پلن‌هاشو اضافه کن.")
        admin_menu(cid)
    elif key == "ap":
        rows, _, _ = q("SELECT gb, price FROM plans WHERE panel_id=? ORDER BY gb", (int(val),))
        plans = "\n".join(f"{gb} گیگ: {price:,} تومان" for gb, price in rows) or "هنوز پلنی نیست."
        bot.send_message(cid, plans, reply_markup=kb(
            ("➕ افزودن / تغییر پلن", f"pl:{val}"), ("💰 قیمت هر گیگ", f"pg:{val}"),
            ("🗑 حذف پلن‌ها", f"dp:{val}")))
    elif key == "pl":
        ask(cid, "بفرست: حجم | قیمت\nمثال: 300 | 500000", save_plan, int(val))
    elif key == "pg":
        ask(cid, "قیمت هر گیگ (تومان):", save_per_gb, int(val))
    elif key == "dp":
        q("DELETE FROM plans WHERE panel_id=?", (int(val),))
        bot.send_message(cid, "پلن‌ها حذف شد.")
    elif key == "ok":
        approve(c, int(val))
    elif key == "no":
        _, _, n = q("UPDATE orders SET status='rejected' WHERE id=? AND status='review'", (int(val),))
        if n:
            rows, _, _ = q("SELECT user_id FROM orders WHERE id=?", (int(val),))
            bot.send_message(rows[0][0], f"❌ رسید سفارش #{val} تایید نشد.")
            bot.send_message(ADMIN_ID, f"سفارش #{val} رد شد.")


bot.infinity_polling()
