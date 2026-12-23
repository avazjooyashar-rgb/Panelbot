"""ربات فروش پنل نمایندگی PasarGuard
pip install pyTelegramBotAPI requests
"""
import html
import os
import secrets
import sqlite3
import string
from datetime import datetime

import requests
import telebot
from telebot.types import InlineKeyboardButton as Btn, InlineKeyboardMarkup, ReplyKeyboardMarkup

BOT_TOKEN = os.environ["BOT_TOKEN"]
ADMIN_ID = int(os.environ["ADMIN_ID"])
GB = 1024 ** 3

BUY, WALLET, MINE, SUPPORT = "🛒 خرید پنل نمایندگی", "👛 کیف پول", "📂 پنل‌های من", "🎧 پشتیبانی"
SUPER = "👑 سوپر ادمین"
USER_MODE = "👤 حالت کاربر"
ADMIN_BUTTONS = {
    "📦 پلن‌های نمایندگی": "a_plans", "👛 کیف پول کاربران": "a_wallet",
    "🗂 پنل‌های مشتریان": "a_orders", "🎧 تنظیم پشتیبانی": "a_support",
    "💳 شماره کارت": "a_card", "🔌 اتصال پنل": "a_connect",
}
MENU = {BUY, WALLET, MINE, SUPPORT, SUPER, USER_MODE, *ADMIN_BUTTONS}
bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")
pending = {}  # پنل در حال ساخت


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


def kb(*buttons):
    m = InlineKeyboardMarkup(row_width=1)
    m.add(*[Btn(text, callback_data=data) for text, data in buttons])
    return m


def number(text):
    return int((text or "").replace(",", "").replace("٬", "").strip())


# ---------- PasarGuard ----------
def login(url, user, password):
    r = requests.post(f"{url}/api/admin/token",
                      data={"username": user, "password": password}, timeout=20)
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def api(method, path, **kwargs):
    url = setting("url")
    if not url:
        raise RuntimeError("پنل وصل نیست.")
    headers = login(url, setting("user"), setting("password"))
    r = requests.request(method, url + path, headers=headers, timeout=20, **kwargs)
    if not r.ok:
        raise RuntimeError(f"{r.status_code}: {r.text[:300]}")
    return r.json()


def get_roles():
    data = api("GET", "/api/admin-roles/simple")
    roles = data if isinstance(data, list) else data["roles"]
    return [x for x in roles
            if x["id"] != 1 and x["name"].lower() not in ("owner", "administrator")]


def make_password():
    groups = [string.ascii_lowercase, string.ascii_uppercase, string.digits, "!@#%*"]
    chars = [secrets.choice(g) for g in groups for _ in range(4)]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def create_admin(username, role_id, gb):
    password = make_password()
    api("POST", "/api/admin", json={"username": username, "password": password,
                                    "role_id": role_id, "data_limit": gb * GB})
    return password


def usage_text(username):
    try:
        data = api("GET", "/api/admins", params={"username": username})
        admins = data if isinstance(data, list) else data["admins"]
        a = next(x for x in admins if x["username"] == username)
        used = a["used_traffic"] / GB
        limit = (a.get("data_limit") or 0) / GB
        return f"📊 مصرف: {used:.1f} از {limit:.0f} گیگ\n👥 کاربران: {a.get('total_users', '-')}"
    except Exception:
        return "📊 مصرف: در دسترس نیست"


def connection_status():
    url = setting("url")
    if not url:
        return "🔴 هیچ پنلی وصل نیست."
    text = f"🌐 {html.escape(url)}\n👤 <code>{html.escape(setting('user'))}</code>\n"
    try:
        me = api("GET", "/api/admin")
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
    m.add(WALLET, MINE)
    m.add(SUPPORT)
    if uid == ADMIN_ID:
        m.add(SUPER)
    return m


def ask(chat_id, text, handler, *args):
    msg = bot.send_message(chat_id, text)
    bot.register_next_step_handler(msg, step, handler, args)


def step(m, handler, args):
    # اگر وسط کار دکمه منو یا /start زده شد، همان اجرا شود
    if m.text and (m.text.startswith("/") or m.text in MENU):
        return on_menu(m)
    handler(m, *args)


@bot.message_handler(func=lambda m: m.chat.type == "private")
def on_menu(m):
    uid, cid, text = m.from_user.id, m.chat.id, m.text
    add_user(m.from_user)
    if text == BUY:
        rows = q("SELECT id, name FROM panels")[0]
        if not rows:
            return bot.send_message(cid, "فعلاً پنلی برای فروش نیست.")
        bot.send_message(cid, "🌩 پنل مورد نظرت رو انتخاب کن:",
                         reply_markup=kb(*[(n, f"p:{i}") for i, n in rows]))
    elif text == WALLET:
        bot.send_message(cid, f"👛 موجودی: <b>{balance(uid):,}</b> تومان\n🆔 <code>{uid}</code>",
                         reply_markup=kb(("➕ افزایش موجودی", "top")))
    elif text == MINE:
        order_list(cid, "status='done' AND user_id=?", (uid,), "mine")
    elif text == SUPPORT:
        support = setting("support")
        if not support:
            return bot.send_message(cid, "پشتیبانی هنوز تنظیم نشده.")
        markup = InlineKeyboardMarkup()
        markup.add(Btn("💬 پیام به پشتیبانی", url=f"https://t.me/{support}"))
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


def order_list(cid, where, args, key):
    rows = q(f"SELECT id, username, gb FROM orders WHERE {where} ORDER BY id DESC LIMIT 30", args)[0]
    if not rows:
        return bot.send_message(cid, "هنوز پنلی ثبت نشده.")
    bot.send_message(cid, "📂 پنل‌ها:", reply_markup=kb(
        *[(f"{u} ┃ {gb} گیگ", f"{key}:{i}") for i, u, gb in rows]))


def order_detail(cid, oid, owner=None):
    row = one("""SELECT o.user_id, o.username, o.gb, o.price, o.created, p.name, u.name
                 FROM orders o LEFT JOIN panels p ON p.id=o.panel_id
                 LEFT JOIN users u ON u.id=o.user_id
                 WHERE o.id=? AND o.status='done'""", (oid,))
    if not row or (owner and row[0] != owner):
        return
    uid, username, gb, price, created, panel, name = row
    text = (f"🧾 سفارش #{oid}\n📦 {html.escape(panel or 'حذف شده')} - {gb} گیگ\n"
            f"👤 <code>{username}</code>\n🌐 {html.escape(setting('url'))}/dashboard/\n"
            f"💰 {price:,} تومان\n📅 {created or '-'}\n{usage_text(username)}")
    if not owner:
        text += f"\n\nخریدار: {html.escape(name or '-')} (<code>{uid}</code>)"
    bot.send_message(cid, text)


# ---------- خرید ----------
def show_plans(cid, pid):
    rows = q("SELECT id, gb, price FROM plans WHERE panel_id=? ORDER BY gb", (pid,))[0]
    buttons = [(f"💎 {gb} گیگ ┃ {price:,} تومان", f"b:{i}") for i, gb, price in rows]
    buttons.append(("✏️ مقدار دلخواه", f"c:{pid}"))
    bot.send_message(cid, "حجم رو انتخاب کن:", reply_markup=kb(*buttons))


def invoice(cid, uid, pid, gb, price):
    oid = q("INSERT INTO orders(user_id,panel_id,gb,price,status) VALUES(?,?,?,?,'new')",
            (uid, pid, gb, price))[1]
    bot.send_message(cid, f"🧾 {gb} گیگ\nمبلغ: <b>{price:,}</b> تومان\n"
                          f"موجودی تو: {balance(uid):,} تومان",
                     reply_markup=kb(("✅ پرداخت از کیف پول", f"pay:{oid}")))


def custom_gb(m, pid):
    try:
        gb = number(m.text)
        assert 1 <= gb <= 100_000
    except (ValueError, AssertionError):
        return ask(m.chat.id, "فقط عدد بفرست (گیگ).", custom_gb, pid)
    row = one("SELECT per_gb FROM panels WHERE id=?", (pid,))
    if row:
        invoice(m.chat.id, m.from_user.id, pid, gb, gb * row[0])


def pay(cid, uid, oid):
    row = one("""SELECT o.gb, o.price, p.role_id FROM orders o JOIN panels p ON p.id=o.panel_id
                 WHERE o.id=? AND o.user_id=?""", (oid, uid))
    # قفل سفارش: دو بار زدن، دو پنل نمی‌سازد
    if not row or not q("UPDATE orders SET status='processing' WHERE id=? AND status='new'", (oid,))[2]:
        return
    gb, price, role_id = row
    if not q("UPDATE users SET balance=balance-? WHERE id=? AND balance>=?", (price, uid, price))[2]:
        q("UPDATE orders SET status='new' WHERE id=?", (oid,))
        return bot.send_message(cid, "موجودی کافی نیست. اول کیف پول را شارژ کن.",
                                reply_markup=kb(("➕ افزایش موجودی", "top")))
    username = "rs" + secrets.token_hex(4)
    try:
        password = create_admin(username, role_id, gb)
    except Exception as e:
        q("UPDATE users SET balance=balance+? WHERE id=?", (price, uid))
        q("UPDATE orders SET status='failed' WHERE id=?", (oid,))
        bot.send_message(ADMIN_ID, f"خطا در ساخت {username} (سفارش #{oid}):\n{html.escape(str(e))}")
        return bot.send_message(cid, "ساخت پنل انجام نشد و مبلغ به کیف پولت برگشت.")
    q("UPDATE orders SET status='done', username=?, created=? WHERE id=?",
      (username, datetime.now().strftime("%Y-%m-%d %H:%M"), oid))
    bot.send_message(cid, f"✅ پنل شما ساخته شد\n\n🌐 {html.escape(setting('url'))}/dashboard/\n"
                          f"👤 <code>{username}</code>\n🔑 <code>{password}</code>\n📦 {gb} گیگ\n\n"
                          "رمز را همین حالا ذخیره کن.")
    bot.send_message(ADMIN_ID, f"💰 فروش جدید: #{oid} - {gb} گیگ - {price:,} تومان")


# ---------- کیف پول ----------
def topup_amount(m):
    try:
        amount = number(m.text)
        assert 1000 <= amount <= 1_000_000_000
    except (ValueError, AssertionError):
        return ask(m.chat.id, "مبلغ را به تومان و فقط عدد بفرست (حداقل ۱٬۰۰۰).", topup_amount)
    card = setting("card", os.environ.get("CARD", "شماره کارت تنظیم نشده (حالت تست)"))
    ask(m.chat.id, f"مبلغ <b>{amount:,}</b> تومان را واریز کن:\n\n{html.escape(card)}\n\n"
                   "بعد عکس رسید را بفرست.", topup_receipt, amount)


def topup_receipt(m, amount):
    if not m.photo:
        return ask(m.chat.id, "فقط عکس رسید را بفرست.", topup_receipt, amount)
    tid = q("INSERT INTO topups(user_id,amount,status) VALUES(?,?,'review')",
            (m.from_user.id, amount))[1]
    bot.send_photo(ADMIN_ID, m.photo[-1].file_id,
                   caption=f"شارژ #{tid}\nکاربر: {m.from_user.id}\nمبلغ: {amount:,} تومان",
                   reply_markup=kb(("✅ تایید", f"a_ok:{tid}"), ("❌ رد", f"a_no:{tid}")))
    bot.send_message(m.chat.id, "رسید ثبت شد، منتظر تایید باش ⏳")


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
    bot.send_message(uid, f"✅ کیف پولت {amount:,} تومان شارژ شد." if approve
                     else "❌ رسید شارژ تایید نشد.")
    bot.send_message(ADMIN_ID, f"شارژ #{tid} {'تایید' if approve else 'رد'} شد.")


# ---------- سوپر ادمین ----------
def admin_menu(cid):
    m = ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    buttons = list(ADMIN_BUTTONS)
    m.add(buttons[0])
    m.add(*buttons[1:3])
    m.add(*buttons[3:5])
    m.add(buttons[5])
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
    for key, value in (("url", url), ("user", user), ("password", m.text)):
        set_setting(key, value)
    bot.send_message(m.chat.id, "✅ پنل وصل شد.")


def save_panel(m):
    try:
        name, per_gb = m.text.split("|")
        name, per_gb = name.strip(), number(per_gb)
        assert name and per_gb > 0
        roles = get_roles()
        assert roles, "در پنل یک نقش محدود (مثل operator) بساز."
    except Exception as e:
        return bot.send_message(m.chat.id, f"❌ ساخته نشد. {html.escape(str(e))}")
    pending[m.chat.id] = (name, per_gb)
    bot.send_message(m.chat.id, "خریدارها چه نقشی بگیرند؟",
                     reply_markup=kb(*[(x["name"], f"a_role:{x['id']}") for x in roles]))


def save_plan(m, pid):
    try:
        gb, price = [number(x) for x in m.text.split("|")]
        assert gb > 0 and price > 0
    except Exception:
        return bot.send_message(m.chat.id, "فرمت اشتباه بود.")
    q("DELETE FROM plans WHERE panel_id=? AND gb=?", (pid, gb))
    q("INSERT INTO plans(panel_id,gb,price) VALUES(?,?,?)", (pid, gb, price))
    bot.send_message(m.chat.id, "✅ ذخیره شد.")


def save_per_gb(m, pid):
    try:
        price = number(m.text)
        assert price > 0
    except (ValueError, AssertionError):
        return bot.send_message(m.chat.id, "عدد معتبر نبود.")
    q("UPDATE panels SET per_gb=? WHERE id=?", (price, pid))
    bot.send_message(m.chat.id, "✅ ذخیره شد.")


def admin_click(cid, key, val):
    prompts = {
        "a_wallet": ("آیدی عددی کاربر را بفرست:", wallet_user),
        "a_support": ("آیدی پشتیبانی را بفرست (مثال: @MySupport):", save_support),
        "a_card": ("شماره کارت و نام صاحب کارت:", save_card),
        "a_newconn": ("آدرس پنل (مثال: https://panel.example.com:8000):", conn_url),
    }
    if key in prompts:
        ask(cid, *prompts[key])
    elif key in ("a_connect", "a_off"):
        if key == "a_off":
            q("DELETE FROM settings WHERE key IN ('url','user','password')")
        buttons = [("🔄 تغییر اتصال" if setting("url") else "➕ اتصال پنل", "a_newconn")]
        if setting("url"):
            buttons += [("🔍 بررسی دوباره", "a_connect"), ("⛔ قطع اتصال", "a_off")]
        bot.send_message(cid, connection_status(), reply_markup=kb(*buttons))
    elif key == "a_plans":
        rows = q("SELECT id, name FROM panels")[0]
        bot.send_message(cid, "پنل‌های فروشی:", reply_markup=kb(
            *[(f"🛠 {n}", f"a_panel:{i}") for i, n in rows], ("➕ پنل جدید", "a_new")))
    elif key == "a_new":
        ask(cid, "بفرست: نام | قیمت هر گیگ\nمثال: مولتی لوکیشن مستقیم | 2000", save_panel)
    elif key == "a_role" and cid in pending:
        name, per_gb = pending.pop(cid)
        q("INSERT INTO panels(name,role_id,per_gb) VALUES(?,?,?)", (name, int(val), per_gb))
        bot.send_message(cid, "✅ ساخته شد. حالا از «پلن‌های نمایندگی» پلن اضافه کن.")
    elif key == "a_panel":
        rows = q("SELECT gb, price FROM plans WHERE panel_id=? ORDER BY gb", (int(val),))[0]
        text = "\n".join(f"{g} گیگ: {p:,} تومان" for g, p in rows) or "هنوز پلنی نیست."
        bot.send_message(cid, text, reply_markup=kb(
            ("➕ افزودن / تغییر پلن", f"a_pl:{val}"), ("💰 قیمت هر گیگ", f"a_pg:{val}"),
            ("🗑 حذف پلن‌ها", f"a_dp:{val}"), ("❌ حذف این پنل", f"a_del:{val}")))
    elif key == "a_pl":
        ask(cid, "بفرست: حجم | قیمت\nمثال: 300 | 500000", save_plan, int(val))
    elif key == "a_pg":
        ask(cid, "قیمت هر گیگ (تومان):", save_per_gb, int(val))
    elif key in ("a_dp", "a_del"):
        q("DELETE FROM plans WHERE panel_id=?", (int(val),))
        if key == "a_del":
            q("DELETE FROM panels WHERE id=?", (int(val),))
        bot.send_message(cid, "حذف شد.")
    elif key == "a_orders":
        order_list(cid, "status='done'", (), "a_order")
    elif key == "a_order":
        order_detail(cid, int(val))
    elif key in ("a_ok", "a_no"):
        review(int(val), key == "a_ok")


@bot.callback_query_handler(func=lambda c: True)
def on_click(c):
    bot.answer_callback_query(c.id)
    cid, uid = c.message.chat.id, c.from_user.id
    add_user(c.from_user)
    bot.clear_step_handler_by_chat_id(cid)
    key, _, val = c.data.partition(":")
    if key.startswith("a_"):
        if uid == ADMIN_ID:
            admin_click(cid, key, val)
    elif key == "p":
        show_plans(cid, int(val))
    elif key == "c":
        ask(cid, "چند گیگ می‌خوای؟", custom_gb, int(val))
    elif key == "b":
        row = one("SELECT panel_id, gb, price FROM plans WHERE id=?", (int(val),))
        if row:
            invoice(cid, uid, *row)
    elif key == "pay":
        pay(cid, uid, int(val))
    elif key == "top":
        ask(cid, "چه مبلغی شارژ کنی؟ (تومان)", topup_amount)
    elif key == "mine":
        order_detail(cid, int(val), owner=uid)


bot.infinity_polling()
