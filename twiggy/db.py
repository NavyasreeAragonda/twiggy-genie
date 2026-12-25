import json, os, sqlite3, threading

DB_PATH = os.environ.get("TWIGGY_DB", os.path.join(os.path.dirname(__file__), "..", "twiggy.db"))
_lock = threading.RLock()
_conn = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT UNIQUE NOT NULL, pw_hash TEXT NOT NULL, name TEXT DEFAULT '',
  address TEXT DEFAULT '', city TEXT DEFAULT 'bengaluru', lat REAL, lng REAL,
  diet TEXT NOT NULL DEFAULT 'nonveg' CHECK(diet IN ('veg','jain','eggetarian','nonveg')),
  allergens TEXT NOT NULL DEFAULT '[]', budget INTEGER NOT NULL DEFAULT 500, is_eval INTEGER DEFAULT 0, created REAL,
  wallet INTEGER NOT NULL DEFAULT 200, default_payment TEXT NOT NULL DEFAULT 'cod', upi_id TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS tokens(hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS restaurants(
  id TEXT PRIMARY KEY, name TEXT NOT NULL, cuisine TEXT, city TEXT, lat REAL, lng REAL, rating REAL,
  is_open INTEGER DEFAULT 1, open_from INTEGER DEFAULT 600, open_to INTEGER DEFAULT 1380,
  description TEXT DEFAULT '', prep_time INTEGER DEFAULT 20);
CREATE INDEX IF NOT EXISTS ix_r_city ON restaurants(city);
CREATE TABLE IF NOT EXISTS dishes(
  id TEXT PRIMARY KEY, restaurant_id TEXT NOT NULL REFERENCES restaurants(id), name TEXT NOT NULL, description TEXT DEFAULT '',
  veg_type TEXT NOT NULL CHECK(veg_type IN ('veg','egg','nonveg')), jain INTEGER DEFAULT 0, spice INTEGER DEFAULT 0,
  allergens TEXT DEFAULT '[]', price INTEGER NOT NULL, prep_time INTEGER DEFAULT 15, category TEXT DEFAULT '', available INTEGER DEFAULT 1);
CREATE INDEX IF NOT EXISTS ix_d_r ON dishes(restaurant_id);
CREATE TABLE IF NOT EXISTS carts(user_id INTEGER PRIMARY KEY REFERENCES users(id), restaurant_id TEXT, coupon TEXT DEFAULT '', group_code TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS cart_items(user_id INTEGER NOT NULL REFERENCES users(id), dish_id TEXT NOT NULL REFERENCES dishes(id),
  owner TEXT NOT NULL DEFAULT '', o_diet TEXT DEFAULT '', o_allergens TEXT DEFAULT '[]',
  qty INTEGER NOT NULL CHECK(qty>0), PRIMARY KEY(user_id, dish_id, owner));
CREATE TABLE IF NOT EXISTS confirmations(id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), cart_hash TEXT NOT NULL,
  total INTEGER NOT NULL, expires REAL NOT NULL, used INTEGER DEFAULT 0, superseded INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS orders(
  id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), restaurant_id TEXT NOT NULL, items TEXT NOT NULL,
  subtotal INTEGER, delivery_fee INTEGER, taxes INTEGER, total INTEGER, status TEXT NOT NULL, eta_minutes INTEGER,
  prep_minutes INTEGER, placed_at REAL NOT NULL, confirmation_id TEXT UNIQUE, address TEXT,
  coupon TEXT DEFAULT '', discount INTEGER DEFAULT 0, pay_method TEXT DEFAULT 'cod', pay_status TEXT DEFAULT 'PENDING', pay_ref TEXT DEFAULT '',
  dest_lat REAL, dest_lng REAL, group_code TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS payments(id TEXT PRIMARY KEY, order_id TEXT, user_id INTEGER, method TEXT, amount INTEGER, status TEXT, detail TEXT, created REAL);
CREATE TABLE IF NOT EXISTS coupon_uses(user_id INTEGER, code TEXT, order_id TEXT);
CREATE TABLE IF NOT EXISTS groups(code TEXT PRIMARY KEY, host_id INTEGER NOT NULL REFERENCES users(id), restaurant_id TEXT NOT NULL, status TEXT DEFAULT 'open', created REAL);
CREATE TABLE IF NOT EXISTS group_members(code TEXT NOT NULL, name TEXT NOT NULL, token TEXT UNIQUE NOT NULL, diet TEXT DEFAULT 'veg', allergens TEXT DEFAULT '[]', PRIMARY KEY(code, name));
CREATE TABLE IF NOT EXISTS riders(id INTEGER PRIMARY KEY, name TEXT, phone TEXT, vehicle TEXT, plate TEXT, rating REAL, deliveries INTEGER, years REAL);
CREATE INDEX IF NOT EXISTS ix_o_user ON orders(user_id);
"""

def conn():
    global _conn
    if _conn is None:
        with _lock:
            if _conn is None:
                c = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
                c.row_factory = sqlite3.Row
                c.execute("PRAGMA foreign_keys=ON"); c.execute("PRAGMA journal_mode=WAL")
                c.executescript(SCHEMA)
                _conn = c
    return _conn

def q(sql, args=()):
    with _lock:
        return [dict(r) for r in conn().execute(sql, args).fetchall()]

def q1(sql, args=()):
    r = q(sql, args)
    return r[0] if r else None

def x(sql, args=()):
    with _lock:
        cur = conn().execute(sql, args)
        return cur.lastrowid

class tx:
    """Serialised transaction: `with db.tx():` — BEGIN IMMEDIATE ... COMMIT/ROLLBACK."""
    def __enter__(self):
        _lock.acquire(); conn().execute("BEGIN IMMEDIATE"); return self
    def __exit__(self, et, ev, tb):
        try:
            conn().execute("ROLLBACK" if et else "COMMIT")
        finally:
            _lock.release()

def reset():
    global _conn
    with _lock:
        if _conn: _conn.close()
        _conn = None

def jl(s):
    return json.loads(s) if s else []
