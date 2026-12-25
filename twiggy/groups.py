"""Group orders: the host shares a link; friends (no account needed) join with their own diet/allergens and add dishes.
Everything lands in the host's single cart, tagged with the friend's name — each item is guardrail-checked against ITS OWNER's profile."""
import json, secrets, time
from . import db, service as S
from .util import canon_allergens

BASE = lambda: __import__("os").environ.get("TWIGGY_PUBLIC_URL", "").rstrip("/")

def link(code): return {"path": f"/g/{code}", "url": f"{BASE()}/g/{code}" if BASE() else f"/g/{code}"}

def create(uid, restaurant_id=None):
    c = db.q1("SELECT restaurant_id FROM carts WHERE user_id=?", (uid,))
    rid = restaurant_id or (c and c["restaurant_id"])
    if not rid: return S.fail("need_restaurant", "Pick a restaurant (or add something to your cart) before inviting friends.")
    r = db.q1("SELECT * FROM restaurants WHERE id=?", (rid,)); u = S.get_user(uid)
    if not r: return S.fail("not_found", "restaurant not found")
    if not S.is_open_now(r): return S.fail("restaurant_closed", f"{r['name']} is closed right now.")
    if not S.deliverable(u, r): return S.fail("not_deliverable", f"{r['name']} does not deliver to you.")
    if c and c["restaurant_id"] and c["restaurant_id"] != rid: return S.fail("different_restaurant", "Your cart has another restaurant; clear it first.")
    old = db.q1("SELECT code FROM groups WHERE host_id=? AND status='open' AND restaurant_id=?", (uid, rid))
    code = old["code"] if old else secrets.token_urlsafe(6).replace("_", "x").replace("-", "y")
    if not old: db.x("INSERT INTO groups(code,host_id,restaurant_id,created) VALUES(?,?,?,?)", (code, uid, rid, time.time()))
    db.x("INSERT INTO carts(user_id,restaurant_id,group_code) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET restaurant_id=excluded.restaurant_id, group_code=excluded.group_code", (uid, rid, code))
    return {"ok": True, "code": code, **link(code), "restaurant": r["name"], "message": f"Share this link with friends — they can add dishes from {r['name']} (their own diet/allergens are respected)."}

def _g(code):
    g = db.q1("SELECT * FROM groups WHERE code=?", (code,)); return g

def view(code, guest_token=None):
    g = _g(code)
    if not g: return S.fail("not_found", "group link not found")
    host = S.get_user(g["host_id"]); r = db.q1("SELECT * FROM restaurants WHERE id=?", (g["restaurant_id"],))
    me = db.q1("SELECT name FROM group_members WHERE token=? AND code=?", (guest_token or "", code)) if guest_token else None
    cv = S.cart_view(g["host_id"]) if g["status"] == "open" else {"items": []}
    items = [{"name": i["name"], "quantity": i["quantity"], "line_total": i["line_total"], "added_by": i.get("added_by") or host["name"] or "Host"} for i in cv["items"]]
    return {"ok": True, "code": code, "status": g["status"], "host": (host["name"] or "Your friend"), "restaurant": {"restaurant_id": r["id"], "name": r["name"], "cuisine": r["cuisine"], "is_open": S.is_open_now(r)},
            "members": [m["name"] for m in db.q("SELECT name FROM group_members WHERE code=?", (code,))], "me": me and me["name"], "items": items, "subtotal": sum(i["line_total"] for i in items)}

def join(code, name, diet="veg", allergens=None):
    g = _g(code)
    if not g or g["status"] != "open": return S.fail("closed", "This group order is closed.")
    name = (name or "").strip()[:30]
    if not name: return S.fail("bad_name", "Enter your name")
    d = {"veg": "veg", "nonveg": "nonveg", "jain": "jain", "eggetarian": "eggetarian"}.get(str(diet).lower().replace("-", ""))
    if not d: return S.fail("bad_diet", "diet must be veg, nonveg, jain or eggetarian")
    if db.q1("SELECT 1 FROM group_members WHERE code=? AND name=?", (code, name)): return S.fail("name_taken", "That name is taken in this group — add an initial.")
    tok = "gt_" + secrets.token_urlsafe(16)
    db.x("INSERT INTO group_members VALUES(?,?,?,?,?)", (code, name, tok, d, json.dumps(sorted(canon_allergens(allergens or [])))))
    return {"ok": True, "guest_token": tok, **view(code, tok)}

def menu(code, guest_token):
    m = db.q1("SELECT * FROM group_members WHERE token=? AND code=?", (guest_token or "", code)); g = _g(code)
    if not m or not g: return S.fail("unauthorized", "join the group first")
    prof = {"diet": m["diet"], "allergens": json.loads(m["allergens"]), "city": "", "lat": None, "lng": None}
    out = []
    for d in db.q("SELECT * FROM dishes WHERE restaurant_id=? AND available=1 ORDER BY category,name", (g["restaurant_id"],)):
        if S.dish_block_reason(prof, d): continue
        out.append(S.dish_view(d))
    return {"ok": True, "dishes": out}

def add_item(code, guest_token, dish_id, qty=1):
    m = db.q1("SELECT * FROM group_members WHERE token=? AND code=?", (guest_token or "", code)); g = _g(code)
    if not m or not g: return S.fail("unauthorized", "join the group first")
    if g["status"] != "open": return S.fail("closed", "This group order has already been placed.")
    c = db.q1("SELECT restaurant_id FROM carts WHERE user_id=?", (g["host_id"],))
    d = db.q1("SELECT restaurant_id FROM dishes WHERE id=?", (dish_id,))
    if not d or d["restaurant_id"] != g["restaurant_id"] or (c and c["restaurant_id"] != g["restaurant_id"]): return S.fail("wrong_restaurant", "That dish isn't from this group's restaurant.")
    prof = {"diet": m["diet"], "allergens": json.loads(m["allergens"])}
    return S.add_to_cart(g["host_id"], dish_id, qty, "set" if qty == 0 else "add", False, owner=m["name"], owner_profile=prof)

def close_for(host_id, order_id):
    db.x("UPDATE groups SET status='ordered' WHERE host_id=? AND status='open'", (host_id,))
