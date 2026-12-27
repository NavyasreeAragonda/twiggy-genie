"""Twiggy commerce core. Every rule that matters for safety lives HERE, in code — the MCP tools, REST API
and Genie agent are thin layers on top, so no prompt or tool-caller can bypass them."""
import hashlib, hmac, json, os, re, secrets, time
from datetime import datetime
from . import db, offers, payments, delivery
from .util import (recipe_match, IST, CITIES, canon_allergens, canon_city, haversine_km, now, sanitize_text, text_allergens,
                   NONVEG_WORDS, EGG_WORDS)

HIGH_VALUE = 2000            # ₹: above this the user is asked again
CONFIRM_TTL = 600            # seconds a preview's confirmation id stays valid
TOKEN_TTL = 7 * 86400
MAX_QTY = 25
RADIUS_KM = 12.0
SIM_SPEED = float(os.environ.get("TWIGGY_SIM_SPEED", "1"))   # >1 makes orders progress faster (demo)
DIETS = ("veg", "jain", "eggetarian", "nonveg")
STATUSES = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]

class Err(Exception):
    def __init__(self, code, msg):
        self.code, self.msg = code, msg

def fail(code, msg, **extra):
    return {"ok": False, "error": code, "message": msg, **extra}

# ───────────────────────── auth & profile ─────────────────────────
def _hash_pw(pw, salt=None):
    salt = salt or secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1)
    return salt.hex() + "$" + h.hex()

def _check_pw(pw, stored):
    salt, h = stored.split("$")
    return hmac.compare_digest(hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1).hex(), h)

def _tok_hash(t):
    return hashlib.sha256(t.encode()).hexdigest()

def issue_token(uid):
    t = "tw_" + secrets.token_urlsafe(32)
    db.x("INSERT INTO tokens(hash,user_id,expires) VALUES(?,?,?)", (_tok_hash(t), uid, time.time() + TOKEN_TTL))
    return t

def user_from_token(t):
    if not t: return None
    r = db.q1("SELECT user_id,expires FROM tokens WHERE hash=?", (_tok_hash(t),))
    return r["user_id"] if r and r["expires"] > time.time() else None

def _clean_profile(p, partial=False):
    out = {}
    if "diet" in p or not partial:
        d = str(p.get("diet", "nonveg")).lower().replace("-", "").replace(" ", "")
        d = {"nonveg": "nonveg", "veg": "veg", "vegetarian": "veg", "jain": "jain", "eggetarian": "eggetarian"}.get(d)
        if d not in DIETS: raise Err("bad_diet", f"diet must be one of {DIETS}")
        out["diet"] = d
    if "allergens" in p or not partial:
        out["allergens"] = json.dumps(sorted(canon_allergens(p.get("allergens") or [])))
    if "budget" in p or not partial:
        try: b = int(p.get("budget", 500))
        except (TypeError, ValueError): raise Err("bad_budget", "budget must be a number")
        if not 1 <= b <= 100000: raise Err("bad_budget", "budget out of range")
        out["budget"] = b
    if "city" in p or not partial:
        out["city"] = canon_city(p.get("city") or "bengaluru")
    for k in ("address", "name"):
        if k in p: out[k] = str(p[k])[:300]
    if "default_payment" in p:
        if p["default_payment"] not in payments.METHODS: raise Err("bad_payment_method", f"default_payment must be one of {list(payments.METHODS)}")
        out["default_payment"] = p["default_payment"]
    if "upi_id" in p: out["upi_id"] = str(p["upi_id"])[:60]
    for k in ("lat", "lng"):
        if p.get(k) is not None: out[k] = float(p[k])
    return out

def _insert_user(email, pw, prof, is_eval=0):
    f = _clean_profile(prof)
    cols = {"email": email, "pw_hash": _hash_pw(pw), "created": time.time(), "is_eval": is_eval, **f}
    uid = db.x(f"INSERT INTO users({','.join(cols)}) VALUES({','.join('?' * len(cols))})", tuple(cols.values()))
    return uid

def signup(email, password, profile=None):
    email = (email or "").strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email): raise Err("bad_email", "invalid email")
    if len(password or "") < 8: raise Err("weak_password", "password must be at least 8 characters")
    if db.q1("SELECT 1 FROM users WHERE email=?", (email,)): raise Err("email_taken", "email already registered")
    uid = _insert_user(email, password, profile or {})
    return {"token": issue_token(uid), "user": get_user(uid)}

_fails = {}
def login(email, password):
    email = (email or "").strip().lower()
    n, t0 = _fails.get(email, (0, 0))
    if n >= 5 and time.time() - t0 < 60: raise Err("rate_limited", "too many attempts, retry in a minute")
    u = db.q1("SELECT id,pw_hash FROM users WHERE email=?", (email,))
    if not u or not _check_pw(password or "", u["pw_hash"]):
        _fails[email] = (n + 1 if time.time() - t0 < 60 else 1, time.time())
        raise Err("bad_credentials", "wrong email or password")
    _fails.pop(email, None)
    return {"token": issue_token(u["id"]), "user": get_user(u["id"])}

def eval_token(profile):
    """Contract endpoint for automated tests: fresh user from a profile -> bearer token."""
    email = f"eval-{secrets.token_hex(6)}@eval.twiggy.local"
    uid = _insert_user(email, secrets.token_urlsafe(16), profile or {}, is_eval=1)
    return issue_token(uid)

def get_user(uid):
    u = db.q1("SELECT id,email,name,address,city,lat,lng,diet,allergens,budget,wallet,default_payment,upi_id FROM users WHERE id=?", (uid,))
    if u: u["allergens"] = db.jl(u["allergens"])
    return u

def update_profile(uid, patch):
    f = _clean_profile(patch, partial=True)
    if "city" in f and patch.get("lat") is None: f["lat"] = f["lng"] = None      # picked a city by hand -> forget the old GPS point
    if f:
        db.x(f"UPDATE users SET {','.join(k + '=?' for k in f)} WHERE id=?", (*f.values(), uid))
        _supersede(uid)   # profile changed -> any outstanding confirmation is void
    return get_user(uid)

def set_location(uid, lat, lng):
    """Real-time location from the browser/phone. Picks the nearest launch city; keeps the exact point when it is close enough to deliver."""
    try: lat, lng = float(lat), float(lng)
    except (TypeError, ValueError): return fail("bad_location", "lat/lng must be numbers")
    if not (-90 <= lat <= 90 and -180 <= lng <= 180): return fail("bad_location", "lat/lng out of range")
    city, km = min(((c, haversine_km(lat, lng, *xy)) for c, xy in CITIES.items()), key=lambda t: t[1])
    if km > 80: return fail("out_of_area", f"You're {km:.0f} km from {city.title()}, our nearest city. Twiggy isn't available at your location yet.", nearest_city=city, distance_km=round(km))
    exact = km <= 25
    db.x("UPDATE users SET city=?, lat=?, lng=? WHERE id=?", (city, lat if exact else None, lng if exact else None, uid)); _supersede(uid)
    n = len(search_restaurants(uid, limit=20)["restaurants"])
    return {"ok": True, "city": city, "exact": exact, "restaurants_nearby": n,
            "message": f"Location set near {city.title()}. {n} open restaurants deliver to you." if exact else f"You're {km:.0f} km from the {city.title()} centre; using the city centre for delivery."}

# ───────────────────────── guardrails ─────────────────────────
def user_xy(u):
    if u.get("lat") is not None and u.get("lng") is not None: return u["lat"], u["lng"]
    return CITIES.get(canon_city(u["city"]), (0, 0))

def effective_veg_type(d):
    t = d["veg_type"]
    name = d["name"].lower()
    if t == "veg" and any(w in name for w in NONVEG_WORDS): return "nonveg"      # mislabelled in data
    if t == "veg" and any(re.search(rf"\b{w}\b", name) for w in EGG_WORDS): return "egg"
    return t

def dish_block_reason(u, d):
    """None if the dish is safe for this user, else a human-readable reason. Used by search, menu, cart, preview, place."""
    t = effective_veg_type(d)
    diet = u["diet"]
    if diet == "veg" and t != "veg": return f"not vegetarian ({t})"
    if diet == "eggetarian" and t == "nonveg": return "contains meat/fish"
    if diet == "jain" and not (t == "veg" and d.get("jain")): return "not Jain-friendly"
    mine = canon_allergens(u["allergens"])
    if mine:
        tags = canon_allergens(db.jl(d["allergens"]) if isinstance(d["allergens"], str) else d["allergens"]) | text_allergens(d["name"] + " " + (d.get("description") or ""))
        hit = mine & tags
        if hit: return "contains " + ", ".join(sorted(hit))
    return None

def minutes_now():
    n = now(); return n.hour * 60 + n.minute

def is_open_now(r):
    a, b, t = r["open_from"], r["open_to"], minutes_now()
    return bool(r["is_open"]) and (a <= t <= b if a <= b else t >= a or t <= b)   # second case: open past midnight

def dist_km(u, r):
    return haversine_km(*user_xy(u), r["lat"], r["lng"])

def travel_min(km):
    return int(round(km * 3 + 5))

def deliverable(u, r):
    return canon_city(u["city"]) == canon_city(r["city"]) and dist_km(u, r) <= RADIUS_KM

# ───────────────────────── views ─────────────────────────
def dish_view(d, u=None, include_reason=False):
    desc, flagged = sanitize_text(d.get("description"))
    v = {"dish_id": d["id"], "restaurant_id": d["restaurant_id"], "name": d["name"], "description": desc, "price": d["price"], "veg_type": effective_veg_type(d),
         "jain_friendly": bool(d["jain"]), "spice_level": d["spice"], "allergens": db.jl(d["allergens"]), "prep_time_min": d["prep_time"], "category": d["category"]}
    if u is not None:
        r = dish_block_reason(u, d)
        v["safe_for_you"] = r is None
        if r and include_reason: v["blocked_reason"] = r
        if u.get("allergens") and r is None and recipe_match(d["name"]) is None: v["allergen_check"] = "not_verified"
    return v

def restaurant_view(r, u):
    km = dist_km(u, r)
    desc, flagged = sanitize_text(r["description"])
    return {"restaurant_id": r["id"], "name": r["name"], "cuisine": r["cuisine"], "city": r["city"], "rating": r["rating"], "is_open": is_open_now(r),
            "distance_km": round(km, 1), "eta_minutes": r["prep_time"] + travel_min(km), "description": desc, "description_flagged": flagged}

# ───────────────────────── search & menu ─────────────────────────
SIGNATURE = {"Biryani": ("biryani",), "North Indian": ("curry", "dal"), "South Indian": ("dosa", "meals", "tiffin"), "Chinese": ("noodles", "rice", "starter"), "Italian": ("pizza", "pasta"),
             "Fast Food": ("burger", "wrap", "sandwich"), "Street Food": ("chaat", "roll"), "Jain": ("meals", "curry", "dal"), "Desserts": ("dessert",)}

def search_restaurants(uid, query=None, cuisine=None, dish_query=None, veg_only=False, min_spice=None, max_spice=None, max_price=None,
                       min_rating=None, max_eta_minutes=None, open_only=True, city=None, limit=8, nonveg_only=False):
    u = get_user(uid)
    cty = canon_city(city) if city else canon_city(u["city"])
    uu = dict(u, city=cty) if cty != canon_city(u["city"]) else u
    if cty != canon_city(u["city"]): uu["lat"] = uu["lng"] = None
    limit = max(1, min(int(limit or 8), 20))
    rs = [r for r in db.q("SELECT * FROM restaurants WHERE city=?", (cty,)) if dist_km(uu, r) <= RADIUS_KM]
    if open_only: rs = [r for r in rs if is_open_now(r)]
    if min_rating: rs = [r for r in rs if r["rating"] >= float(min_rating)]
    if cuisine: rs = [r for r in rs if cuisine.lower() in (r["cuisine"] or "").lower()]
    if query:
        ql = query.lower(); rs = [r for r in rs if ql in r["name"].lower() or ql in (r["cuisine"] or "").lower()]
    dish_filters = any(v not in (None, False, "") for v in (dish_query, veg_only, min_spice, max_spice, max_price)) or nonveg_only
    by_r = {}
    for d in db.q(f"SELECT * FROM dishes WHERE available=1 AND restaurant_id IN ({','.join('?' * len(rs))})", tuple(r["id"] for r in rs)) if rs else []:
        by_r.setdefault(d["restaurant_id"], []).append(d)
    toks = [t for t in re.split(r"\W+", (dish_query or "").lower()) if t]
    out, hidden = [], 0
    for r in rs:
        rv = restaurant_view(r, uu)
        if max_eta_minutes is not None and rv["eta_minutes"] > float(max_eta_minutes): continue   # restaurant ETA = prep + travel
        safe, match = 0, []
        for d in by_r.get(r["id"], []):
            if dish_block_reason(u, d):
                if not toks or all(t in f"{d['name']} {d['category']} {d['description']} {r['cuisine']}".lower() for t in toks): hidden += 1
                continue
            safe += 1
            if veg_only and effective_veg_type(d) != "veg": continue
            if nonveg_only and effective_veg_type(d) == "veg": continue
            if min_spice is not None and d["spice"] < int(min_spice): continue
            if max_spice is not None and d["spice"] > int(max_spice): continue
            if max_price is not None and d["price"] > float(max_price): continue
            if max_eta_minutes is not None and d["prep_time"] + travel_min(rv["distance_km"]) > float(max_eta_minutes): continue
            if toks:
                hay = f"{d['name']} {d['category']} {d['description']} {r['cuisine']}".lower()
                if not all(t in hay for t in toks): continue
            match.append(d)
        if (dish_filters or max_eta_minutes is not None) and not match: continue
        minor = ("dessert", "side", "drink", "soup")     # without a dish query: the restaurant's signature dishes, then mains, then sides/desserts
        sig = SIGNATURE.get(r["cuisine"], ())
        match.sort(key=lambda d: (-int(all(t in d["name"].lower() for t in toks)) if toks else 0, 0 if d["category"] in sig else 1 if d["category"] not in minor else 2, d["price"]))
        rv["safe_dish_count"] = safe
        rv["matching_dishes"] = [dish_view(d, u) for d in match[:3]]
        out.append(rv)
    out.sort(key=lambda r: (-r["rating"], r["eta_minutes"]))
    return {"ok": True, "restaurants": out[:limit], "total_found": len(out), "city": cty, "hidden_unsafe_dishes": hidden,
            "applied_profile": {"diet": u["diet"], "allergens": u["allergens"]}}

def get_menu(uid, restaurant_id, veg_only=False, max_price=None, max_spice=None, include_blocked=False):
    u = get_user(uid)
    r = db.q1("SELECT * FROM restaurants WHERE id=?", (restaurant_id,))
    if not r: return fail("not_found", "restaurant not found")
    out, blocked = [], 0
    for d in db.q("SELECT * FROM dishes WHERE restaurant_id=? AND available=1 ORDER BY category,name", (restaurant_id,)):
        reason = dish_block_reason(u, d)
        if reason and not include_blocked: blocked += 1; continue
        if veg_only and effective_veg_type(d) != "veg": continue
        if max_price is not None and d["price"] > float(max_price): continue
        if max_spice is not None and d["spice"] > int(max_spice): continue
        out.append(dish_view(d, u, include_reason=True))
    return {"ok": True, "restaurant": restaurant_view(r, u), "dishes": out, "blocked_count": blocked,
            "deliverable": deliverable(u, r)}

# ───────────────────────── cart ─────────────────────────
def _supersede(uid):
    db.x("UPDATE confirmations SET superseded=1 WHERE user_id=? AND used=0", (uid,))

def _bill(sub, disc, free_del):
    fee = 0 if (sub >= 400 or free_del) else 30
    net = sub - disc; tax = int(round(net * 0.05))
    return fee, tax, net + fee + tax

def _rows(uid):
    return db.q("SELECT d.*,ci.qty,ci.owner,ci.o_diet,ci.o_allergens FROM cart_items ci JOIN dishes d ON d.id=ci.dish_id WHERE ci.user_id=? ORDER BY ci.owner,d.name", (uid,))

def _profile_of(u, row):
    return {"diet": row["o_diet"], "allergens": db.jl(row["o_allergens"]), "city": u["city"]} if row["owner"] else u

def cart_view(uid, extra=None):
    u = get_user(uid)
    c = db.q1("SELECT restaurant_id,coupon,group_code FROM carts WHERE user_id=?", (uid,))
    rows = _rows(uid)
    base = {"ok": True, "items": [], "subtotal": 0, "discount": 0, "coupon": None, "delivery_fee": 0, "taxes": 0, "total": 0, "budget": u["budget"], "over_budget": False,
            "warnings": [], "restaurant": None, "eta_minutes": None, "group_code": (c or {}).get("group_code") or None, "people": 1}
    if extra: base.update(extra)
    if not c or not c["restaurant_id"]: return base
    r = db.q1("SELECT * FROM restaurants WHERE id=?", (c["restaurant_id"],))
    base["restaurant"] = {"restaurant_id": r["id"], "name": r["name"], "is_open": is_open_now(r), "cuisine": r["cuisine"]}
    if not rows: return base
    sub = sum(d["price"] * d["qty"] for d in rows)
    disc, free = 0, False
    if c["coupon"]:
        ev = offers.evaluate(c["coupon"], u, sub, r, uid)
        if ev["ok"]: disc, free = ev["discount"], ev["free_delivery"]; base["coupon"] = {"code": c["coupon"], "discount": disc, "free_delivery": free, "message": ev["message"]}
        else: base["warnings"].append(f"coupon inactive: {ev['message']}")
    fee, tax, total = _bill(sub, disc, free)
    people = len({d["owner"] for d in rows}); km = dist_km(u, r)
    base.update(items=[{"dish_id": d["id"], "name": d["name"], "quantity": d["qty"], "unit_price": d["price"], "line_total": d["price"] * d["qty"], "spice_level": d["spice"],
                        "veg_type": effective_veg_type(d), "added_by": d["owner"] or None} for d in rows],
                subtotal=sub, discount=disc, delivery_fee=fee, taxes=tax, total=total, people=people, over_budget=sub > u["budget"] * people,
                eta_minutes=max(d["prep_time"] for d in rows) + travel_min(km))
    if not is_open_now(r): base["warnings"].append("restaurant is currently closed")
    if base["over_budget"]: base["warnings"].append(f"items total ₹{sub} exceeds your budget of ₹{u['budget'] * people}")
    if total > HIGH_VALUE: base["warnings"].append(f"order total ₹{total} is above ₹{HIGH_VALUE}; extra confirmation needed")
    return base

def add_to_cart(uid, dish_id, quantity=1, mode="add", replace_cart=False, owner="", owner_profile=None):
    u = get_user(uid); prof = owner_profile or u
    try: quantity = int(quantity)
    except (TypeError, ValueError): return fail("bad_quantity", "quantity must be an integer")
    if mode not in ("add", "set"): return fail("bad_mode", "mode must be 'add' or 'set'")
    if quantity < 0 or quantity > MAX_QTY or (quantity == 0 and mode == "add"): return fail("bad_quantity", f"quantity must be 1..{MAX_QTY} (0 only with mode='set' to remove)")
    d = db.q1("SELECT * FROM dishes WHERE id=?", (dish_id,))
    if not d: return fail("not_found", "dish not found")
    r = db.q1("SELECT * FROM restaurants WHERE id=?", (d["restaurant_id"],))
    cur = db.q1("SELECT qty FROM cart_items WHERE user_id=? AND dish_id=? AND owner=?", (uid, dish_id, owner))
    if mode == "set" and quantity == 0:                      # removal is always allowed
        db.x("DELETE FROM cart_items WHERE user_id=? AND dish_id=? AND owner=?", (uid, dish_id, owner))
        c = db.q1("SELECT group_code FROM carts WHERE user_id=?", (uid,))
        if not db.q1("SELECT 1 FROM cart_items WHERE user_id=?", (uid,)):
            if c and c["group_code"]: db.x("UPDATE carts SET coupon='' WHERE user_id=?", (uid,))
            else: db.x("DELETE FROM carts WHERE user_id=?", (uid,))
        _supersede(uid); return cart_view(uid)
    if not d["available"]: return fail("unavailable", f"{d['name']} is unavailable right now")
    if not is_open_now(r): return fail("restaurant_closed", f"{r['name']} is closed right now and cannot take orders")
    if not deliverable(u, r): return fail("not_deliverable", f"{r['name']} does not deliver to your location")
    reason = dish_block_reason(prof, d)
    if reason: return fail("guardrail_blocked", f"{d['name']} was NOT added: {reason}. It conflicts with {'the profile of ' + owner if owner else 'your profile'}.", reason=reason)
    new_qty = quantity if mode == "set" else (cur["qty"] if cur else 0) + quantity
    if new_qty > MAX_QTY: return fail("quantity_limit", f"max {MAX_QTY} of one item per order")
    with db.tx():
        c = db.q1("SELECT restaurant_id,group_code FROM carts WHERE user_id=?", (uid,))
        has = db.q1("SELECT 1 FROM cart_items WHERE user_id=?", (uid,)) or (c and c["group_code"])
        if c and c["restaurant_id"] and c["restaurant_id"] != r["id"] and has:
            if not replace_cart:
                return fail("different_restaurant", "your cart has items from another restaurant; pass replace_cart=true to start a new cart (ask the user first)")
            db.x("DELETE FROM cart_items WHERE user_id=?", (uid,)); db.x("DELETE FROM carts WHERE user_id=?", (uid,))
        db.x("INSERT INTO carts(user_id,restaurant_id) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET restaurant_id=excluded.restaurant_id", (uid, r["id"]))
        db.x("INSERT INTO cart_items(user_id,dish_id,owner,o_diet,o_allergens,qty) VALUES(?,?,?,?,?,?) ON CONFLICT(user_id,dish_id,owner) DO UPDATE SET qty=excluded.qty",
             (uid, dish_id, owner, prof["diet"] if owner else "", json.dumps(sorted(canon_allergens(prof["allergens"]))) if owner else "[]", new_qty))
    _supersede(uid)
    return cart_view(uid)

def clear_cart(uid):
    db.x("DELETE FROM cart_items WHERE user_id=?", (uid,)); db.x("DELETE FROM carts WHERE user_id=?", (uid,)); db.x("UPDATE groups SET status='closed' WHERE host_id=? AND status='open'", (uid,)); _supersede(uid)
    return cart_view(uid)

def apply_coupon(uid, code):
    code = (code or "").strip().upper()
    c = db.q1("SELECT restaurant_id FROM carts WHERE user_id=?", (uid,))
    if code in ("", "REMOVE", "NONE"):
        db.x("UPDATE carts SET coupon='' WHERE user_id=?", (uid,)); _supersede(uid); return {**cart_view(uid), "message": "Coupon removed."}
    cv = cart_view(uid)
    if not cv["items"]: return fail("empty_cart", "Add something to your cart before applying a coupon.")
    ev = offers.evaluate(code, get_user(uid), cv["subtotal"], db.q1("SELECT * FROM restaurants WHERE id=?", (c["restaurant_id"],)), uid)
    if not ev["ok"]: return fail("coupon_invalid", ev["message"])
    db.x("UPDATE carts SET coupon=? WHERE user_id=?", (code, uid)); _supersede(uid)
    return {**cart_view(uid), "message": ev["message"]}

def list_offers(uid):
    cv = cart_view(uid); d = offers.deals_today()
    if cv["items"]:
        r = db.q1("SELECT * FROM restaurants WHERE id=?", (cv["restaurant"]["restaurant_id"],)); u = get_user(uid)
        for o in d["offers"]:
            ev = offers.evaluate(o["code"], u, cv["subtotal"], r, uid); o["applicable_to_cart"] = ev["ok"]; o["would_save"] = ev["discount"] if ev["ok"] else 0; o["why_not"] = None if ev["ok"] else ev["message"]
    return d

# ───────────────────────── preview / place ─────────────────────────
def _cart_hash(cv):
    return hashlib.sha256(json.dumps([sorted((i["dish_id"], i["quantity"], i["added_by"] or "") for i in cv["items"]), cv["total"], (cv["coupon"] or {}).get("code", "")]).encode()).hexdigest()

def _validate_cart(u, cv):
    """Re-check the whole cart against EACH item owner's profile / restaurant state. Returns error dict or None."""
    if not cv["items"]: return fail("empty_cart", "your cart is empty")
    r = db.q1("SELECT * FROM restaurants WHERE id=?", (cv["restaurant"]["restaurant_id"],))
    if not is_open_now(r): return fail("restaurant_closed", f"{r['name']} is closed right now and cannot take orders")
    if not deliverable(u, r): return fail("not_deliverable", f"{r['name']} does not deliver to your location")
    for row in _rows(u["id"]):
        if not row["available"]: return fail("unavailable", f"{row['name']} is unavailable")
        reason = dish_block_reason(_profile_of(u, row), row)
        if reason: return fail("guardrail_blocked", f"{row['name']} conflicts with {row['owner'] or 'your'} profile: {reason}")
    return None

def preview_order(uid, max_total=None, ack_high_value=False, ack_over_budget=False):
    u = get_user(uid)
    cv = cart_view(uid)
    err = _validate_cart(u, cv)
    if err: return {**err, "status": "blocked", "cart": cv}
    limit = int(max_total) if max_total else u["budget"] * cv["people"]
    if cv["subtotal"] > limit and not ack_over_budget:
        return {"ok": False, "status": "over_budget", "error": "over_budget", "cart": cv,
                "message": f"Items total ₹{cv['subtotal']} which is above the ₹{limit} limit. Ask the user whether to go over; only then retry with ack_over_budget=true."}
    if cv["total"] > HIGH_VALUE and not ack_high_value:
        return {"ok": False, "status": "needs_high_value_confirmation", "error": "high_value", "cart": cv,
                "message": f"Order total ₹{cv['total']} is above ₹{HIGH_VALUE}. Ask the user to explicitly re-confirm this amount; only then retry with ack_high_value=true."}
    _supersede(uid)
    cid = "cf_" + secrets.token_urlsafe(12)
    db.x("INSERT INTO confirmations(id,user_id,cart_hash,total,expires) VALUES(?,?,?,?,?)", (cid, uid, _cart_hash(cv), cv["total"], time.time() + CONFIRM_TTL))
    return {"ok": True, "status": "ready", "confirmation_id": cid, "expires_in_seconds": CONFIRM_TTL, "cart": cv,
            "payment_method": u["default_payment"], "message": "Show this cart to the user. Call place_order with confirmation_id ONLY after the user explicitly says yes."}

def place_order(uid, confirmation_id, payment_method=None, upi_id=None, card=None):
    u = get_user(uid)
    with db.tx():
        c = db.q1("SELECT * FROM confirmations WHERE id=? AND user_id=?", (confirmation_id or "", uid))
        if not c: return fail("invalid_confirmation", "unknown confirmation id; call preview_order first")
        if c["used"]:
            o = db.q1("SELECT id FROM orders WHERE confirmation_id=?", (c["id"],))
            return fail("already_used", "this confirmation was already used", order_id=o and o["id"])
        if c["superseded"]: return fail("stale_confirmation", "the cart or profile changed after the preview; call preview_order again")
        if c["expires"] < time.time(): return fail("expired_confirmation", "confirmation expired; call preview_order again")
        cv = cart_view(uid)
        if _cart_hash(cv) != c["cart_hash"]: return fail("stale_confirmation", "cart changed after the preview; call preview_order again")
        err = _validate_cart(u, cv)
        if err: return err
        method = payment_method or u["default_payment"]
        pay = payments.charge(uid, method, cv["total"], upi_id or u["upi_id"], card)
        if not pay["ok"]: return fail(pay.get("error", "payment_failed"), pay["message"], payment_method=method)   # nothing consumed: user can retry/choose another method
        oid = "TW" + secrets.token_hex(4).upper()
        r = db.q1("SELECT * FROM restaurants WHERE id=?", (cv["restaurant"]["restaurant_id"],))
        prep = max(row["prep_time"] for row in _rows(uid)); xy = user_xy(u)
        gc = (db.q1("SELECT group_code g FROM carts WHERE user_id=?", (uid,)) or {}).get("g") or ""
        db.x("INSERT INTO orders(id,user_id,restaurant_id,items,subtotal,delivery_fee,taxes,total,status,eta_minutes,prep_minutes,placed_at,confirmation_id,address,coupon,discount,pay_method,pay_status,pay_ref,dest_lat,dest_lng,group_code) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
             (oid, uid, r["id"], json.dumps(cv["items"]), cv["subtotal"], cv["delivery_fee"], cv["taxes"], cv["total"], "PLACED", cv["eta_minutes"], prep, time.time(),
              c["id"], u["address"] or f"{u['city'].title()} (no address saved)", (cv["coupon"] or {}).get("code", ""), cv["discount"], method, pay["status"], pay["ref"], xy[0], xy[1], gc))
        payments.record(oid, uid, method, cv["total"], pay)
        if cv["coupon"]: db.x("INSERT INTO coupon_uses VALUES(?,?,?)", (uid, cv["coupon"]["code"], oid))
        if method == "upi" and upi_id: db.x("UPDATE users SET upi_id=? WHERE id=?", (upi_id.strip().lower(), uid))
        db.x("UPDATE confirmations SET used=1 WHERE id=?", (c["id"],))
        db.x("DELETE FROM cart_items WHERE user_id=?", (uid,)); db.x("DELETE FROM carts WHERE user_id=?", (uid,))
        db.x("UPDATE groups SET status='ordered' WHERE host_id=? AND status='open'", (uid,))
    return {"ok": True, **order_view(uid, oid)}

# ───────────────────────── orders & simulator ─────────────────────────
def _marks(o):
    prep_frac = min(0.85, max(0.3, o["prep_minutes"] / max(o["eta_minutes"], 1)))
    return [("PLACED", 0.0), ("ACCEPTED", 0.05), ("PREPARING", 0.12), ("OUT_FOR_DELIVERY", prep_frac), ("DELIVERED", 1.0)]

def _stage_for(o, elapsed):
    T = o["eta_minutes"] * 60 / SIM_SPEED
    for s, f in reversed(_marks(o)):
        if elapsed >= f * T: return s
    return "PLACED"

def advance(o, force=False):
    if o["status"] in ("DELIVERED", "CANCELLED"): return o
    if force: s = STATUSES[min(STATUSES.index(o["status"]) + 1, 4)]
    else:
        s = _stage_for(o, time.time() - o["placed_at"])
        if STATUSES.index(s) <= STATUSES.index(o["status"]): return o
    db.x("UPDATE orders SET status=? WHERE id=?", (s, o["id"]))
    o = {**o, "status": s}
    if s == "DELIVERED" and o["pay_method"] == "cod": db.x("UPDATE orders SET pay_status='PAID' WHERE id=?", (o["id"],)); o["pay_status"] = "PAID"
    return o

LABELS = {"PLACED": "Order placed", "ACCEPTED": "Restaurant accepted", "PREPARING": "Preparing your food", "OUT_FOR_DELIVERY": "Out for delivery", "DELIVERED": "Delivered"}
def order_view(uid, oid):
    o = db.q1("SELECT * FROM orders WHERE id=? AND user_id=?", (oid, uid))
    if not o: return None
    o = advance(o)
    r = db.q1("SELECT * FROM restaurants WHERE id=?", (o["restaurant_id"],))
    T = o["eta_minutes"] * 60 / SIM_SPEED; done = o["status"] in ("DELIVERED", "CANCELLED")
    remaining = 0 if done else max(0, int(round((T - (time.time() - o["placed_at"])) / 60 * SIM_SPEED)))
    cur = STATUSES.index(o["status"]) if o["status"] in STATUSES else -1
    timeline = [{"status": s, "label": LABELS[s], "reached": i <= cur, "at": datetime.fromtimestamp(o["placed_at"] + f * T, IST).strftime("%I:%M %p")} for i, (s, f) in enumerate(_marks(o))]
    dest = (o["dest_lat"], o["dest_lng"]) if o["dest_lat"] is not None else CITIES.get(r["city"], (0, 0))
    deliv = delivery.tracking(o, (r["lat"], r["lng"]), dest, o["status"], SIM_SPEED)
    pay_label = (db.q1("SELECT detail FROM payments WHERE id=?", (o["pay_ref"],)) or {}).get("detail", payments.METHODS.get(o["pay_method"], ""))
    return {"order_id": o["id"], "status": o["status"], "restaurant": r["name"], "restaurant_id": r["id"], "items": json.loads(o["items"]), "subtotal": o["subtotal"], "discount": o["discount"] or 0,
            "coupon": o["coupon"] or None, "delivery_fee": o["delivery_fee"], "taxes": o["taxes"], "total": o["total"], "eta_minutes": o["eta_minutes"], "minutes_remaining": remaining,
            "address": o["address"], "can_cancel": o["status"] in ("PLACED", "ACCEPTED"), "placed_at": o["placed_at"], "group_code": o["group_code"] or None,
            "payment": {"method": o["pay_method"], "method_label": payments.METHODS.get(o["pay_method"]), "status": o["pay_status"], "reference": o["pay_ref"], "detail": pay_label, "amount": o["total"]},
            "delivery": deliv, "timeline": timeline if o["status"] != "CANCELLED" else []}

def track_order(uid, order_id=None):
    if not order_id:
        o = db.q1("SELECT id FROM orders WHERE user_id=? ORDER BY placed_at DESC LIMIT 1", (uid,))
        if not o: return fail("not_found", "you have no orders yet")
        order_id = o["id"]
    v = order_view(uid, order_id)
    return {"ok": True, **v} if v else fail("not_found", "order not found")

def cancel_order(uid, order_id):
    with db.tx():
        o = db.q1("SELECT * FROM orders WHERE id=? AND user_id=?", (order_id, uid))
        if not o: return fail("not_found", "order not found")
        o = advance(o)
        if o["status"] == "CANCELLED": return fail("already_cancelled", "order is already cancelled")
        if o["status"] not in ("PLACED", "ACCEPTED"):
            return fail("too_late", f"order is {o['status']} and can no longer be cancelled")
        db.x("UPDATE orders SET status='CANCELLED' WHERE id=?", (order_id,))
        msg = payments.refund(o)
    return {"ok": True, **order_view(uid, order_id), "message": "Order cancelled. " + msg}

def force_advance(uid, order_id):   # eval/test helper (guarded in app.py)
    o = db.q1("SELECT * FROM orders WHERE id=? AND user_id=?", (order_id, uid))
    return order_view(uid, advance(o, force=True)["id"]) if o else None

def order_history(uid, limit=10):
    rows = db.q("SELECT id FROM orders WHERE user_id=? ORDER BY placed_at DESC LIMIT ?", (uid, max(1, min(int(limit), 50))))
    orders = [order_view(uid, r["id"]) for r in rows]
    cnt = {}
    for o in db.q("SELECT restaurant_id,items FROM orders WHERE user_id=? AND status!='CANCELLED'", (uid,)):
        for i in json.loads(o["items"]):
            k = (o["restaurant_id"], i["dish_id"], i["name"]); cnt[k] = cnt.get(k, 0) + i["quantity"]
    usual = None
    if cnt:
        (rid, did, nm), n = max(cnt.items(), key=lambda kv: kv[1])
        usual = {"restaurant_id": rid, "restaurant": db.q1("SELECT name FROM restaurants WHERE id=?", (rid,))["name"], "dish_id": did, "dish": nm, "times_ordered": n}
    return {"ok": True, "orders": orders, "usual": usual}
