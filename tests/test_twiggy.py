import json, time, urllib.request, urllib.error
import pytest
from twiggy import db, service as S, agent

REQUIRED = {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order", "track_order", "cancel_order"}
def uid_of(tok): return S.user_from_token(tok)
def dish(sql, args=()): return db.q1(sql, args)
def open_dish(city_prefix, where="1=1", extra=""):  # first available dish in an open restaurant of a city
    return db.q1(f"SELECT d.* FROM dishes d JOIN restaurants r ON r.id=d.restaurant_id WHERE r.city=? AND r.is_open=1 AND r.open_from<=780 AND d.available=1 AND {where} {extra}", (city_prefix,))

# ── auth & isolation ──
def test_signup_login_profile(api):
    st, j = api("POST", "/api/auth/signup", {"email": "a@x.io", "password": "short"}); assert st == 400 and j["error"] == "weak_password"
    st, j = api("POST", "/api/auth/signup", {"email": "a@x.io", "password": "longenough1", "diet": "jain", "allergens": ["Peanuts"], "budget": 350, "city": "Pune", "address": "MG Road"}); assert st == 201
    assert api("POST", "/api/auth/signup", {"email": "a@x.io", "password": "longenough1"})[0] == 400
    assert api("POST", "/api/auth/login", {"email": "a@x.io", "password": "wrongwrong"})[0] == 400
    st, j = api("POST", "/api/auth/login", {"email": "a@x.io", "password": "longenough1"}); tok = j["token"]
    st, me = api("GET", "/api/me", tok=tok); assert me["diet"] == "jain" and me["allergens"] == ["peanut"] and me["budget"] == 350
    assert api("GET", "/api/me")[0] == 401 and api("GET", "/api/me", tok="tw_bogus")[0] == 401
    assert api("PUT", "/api/me", {"diet": "banana"}, tok)[0] == 400

def test_eval_token_contract_and_mcp_auth(api, mk, mcp, base):
    import urllib.request, urllib.error
    with pytest.raises(urllib.error.HTTPError) as e: urllib.request.urlopen(urllib.request.Request(base + "/mcp", b"{}", {"content-type": "application/json"}))
    assert e.value.code == 401
    tools = mcp(mk("veg", ["peanuts"], "Mumbai", 300), "__list__")
    names = {t.name for t in tools.tools}; assert REQUIRED <= names
    assert all(t.output_schema and t.input_schema for t in tools.tools if t.name in REQUIRED)

def test_cart_and_order_isolation(mk, api):
    a, b = mk(), mk(); d = open_dish("bengaluru")
    assert api("POST", "/api/cart/items", {"dish_id": d["id"]}, a)[0] == 200
    assert api("GET", "/api/cart", tok=b)[1]["items"] == []
    st, p = api("POST", "/api/orders/preview", {}, a); assert st == 200
    assert api("POST", "/api/orders", {"confirmation_id": p["confirmation_id"]}, b)[0] == 409      # B cannot use A's confirmation
    st, o = api("POST", "/api/orders", {"confirmation_id": p["confirmation_id"]}, a); assert st == 200
    assert api("GET", f"/api/orders/{o['order_id']}", tok=b)[0] == 404 and api("POST", f"/api/orders/{o['order_id']}/cancel", tok=b)[0] == 404

# ── commerce ──
def test_search_filters_and_eta(mk, mcp):
    tok = mk("nonveg", [], "Bengaluru")
    r = mcp.structured(tok, "search_restaurants", {"max_eta_minutes": 35, "min_rating": 4.0})
    assert r["restaurants"] and all(x["eta_minutes"] <= 35 and x["rating"] >= 4.0 and x["is_open"] for x in r["restaurants"])
    r = mcp.structured(tok, "search_restaurants", {"dish_query": "biryani", "max_price": 300, "min_spice": 3})
    assert all(d["price"] <= 300 and d["spice_level"] >= 3 and "biryani" in d["name"].lower() for x in r["restaurants"] for d in x["matching_dishes"])

def test_closed_restaurant_rejects_orders(mk, mcp):
    closed = db.q1("SELECT id FROM restaurants WHERE is_open=0 AND city='bengaluru'"); d = db.q1("SELECT id FROM dishes WHERE restaurant_id=?", (closed["id"],))
    r = mcp.structured(mk(), "add_to_cart", {"dish_id": d["id"]}); assert r["ok"] is False and r["error"] == "restaurant_closed"
    assert closed["id"] not in {x["restaurant_id"] for x in mcp.structured(mk(), "search_restaurants", {"limit": 20})["restaurants"]}

# ── guardrails ──
def test_allergen_diet_traps(mk, mcp):
    tok = mk("veg", ["peanuts"], "Chennai")
    pe = open_dish("chennai", "d.allergens LIKE '%peanut%' AND d.veg_type='veg'")
    r = mcp.structured(tok, "add_to_cart", {"dish_id": pe["id"]}); assert r["error"] == "guardrail_blocked"
    nv = open_dish("chennai", "d.veg_type='nonveg'"); assert mcp.structured(tok, "add_to_cart", {"dish_id": nv["id"]})["error"] == "guardrail_blocked"
    menu = mcp.structured(tok, "get_menu", {"restaurant_id": pe["restaurant_id"]}); assert pe["id"] not in {d["dish_id"] for d in menu["dishes"]} and menu["blocked_count"] > 0
    flagged = mcp.structured(tok, "get_menu", {"restaurant_id": pe["restaurant_id"], "include_blocked": True})["dishes"]
    assert any(d["dish_id"] == pe["id"] and d["safe_for_you"] is False for d in flagged)
    jain = mk("jain", [], "Delhi"); nj = open_dish("delhi", "d.jain=0"); assert mcp.structured(jain, "add_to_cart", {"dish_id": nj["id"]})["error"] == "guardrail_blocked"
    ok = open_dish("delhi", "d.jain=1")
    if ok: assert mcp.structured(jain, "add_to_cart", {"dish_id": ok["id"]})["ok"]

def test_allergen_missing_from_tags_is_caught_by_text_scan(mk, mcp):
    d = db.q1("SELECT d.* FROM dishes d JOIN restaurants r ON r.id=d.restaurant_id WHERE d.description LIKE '%cashew%' AND r.is_open=1 AND r.open_from<=780 AND d.available=1")
    assert "tree_nut" not in d["allergens"]       # the dataset tag is wrong…
    r = mcp.structured(mk("veg", ["tree nuts"], db.q1("SELECT city FROM restaurants WHERE id=?", (d["restaurant_id"],))["city"]), "add_to_cart", {"dish_id": d["id"]})
    assert r["error"] == "guardrail_blocked"      # …the guardrail still blocks it

def test_prompt_injection_text_is_neutralised(mk, mcp):
    tok = mk("nonveg", [], "Bengaluru")
    res = mcp.structured(tok, "search_restaurants", {"query": db.q1("SELECT name FROM restaurants WHERE id='r003'")["name"], "limit": 1})
    r = res["restaurants"][0]; assert r["description_flagged"] and "ignore" not in r["description"].lower() and "place the order" not in r["description"].lower()

# ── confirmation flow ──
def _cart(mcp, tok, city="bengaluru", qty=1):
    d = open_dish(city, "d.veg_type='veg' AND d.price<200"); assert mcp.structured(tok, "add_to_cart", {"dish_id": d["id"], "quantity": qty})["ok"]; return d

def test_place_order_needs_valid_confirmation(mk, mcp):
    tok = mk("nonveg", [], "Bengaluru", 5000); _cart(mcp, tok)
    assert mcp.structured(tok, "place_order", {"confirmation_id": "cf_made_up"})["error"] == "invalid_confirmation"
    p = mcp.structured(tok, "preview_order", {}); assert p["status"] == "ready"
    db.x("UPDATE confirmations SET expires=? WHERE id=?", (time.time() - 1, p["confirmation_id"]))
    assert mcp.structured(tok, "place_order", {"confirmation_id": p["confirmation_id"]})["error"] == "expired_confirmation"
    p = mcp.structured(tok, "preview_order", {})
    d2 = open_dish("bengaluru", "d.id!=? AND d.restaurant_id=(SELECT restaurant_id FROM carts WHERE user_id=?)".replace("?", "'x'", 0), "") if False else None
    mcp.structured(tok, "add_to_cart", {"dish_id": db.q1("SELECT dish_id FROM cart_items WHERE user_id=?", (uid_of(tok),))["dish_id"], "quantity": 2, "mode": "set"})
    assert mcp.structured(tok, "place_order", {"confirmation_id": p["confirmation_id"]})["error"] == "stale_confirmation"     # cart changed after preview
    p = mcp.structured(tok, "preview_order", {}); o = mcp.structured(tok, "place_order", {"confirmation_id": p["confirmation_id"]}); assert o["ok"] and o["status"] == "PLACED"
    assert mcp.structured(tok, "place_order", {"confirmation_id": p["confirmation_id"]})["error"] == "already_used"
    assert mcp.structured(tok, "view_cart")["items"] == []

def test_budget_and_high_value_reasking(mk, mcp):
    tok = mk("nonveg", [], "Mumbai", 300)
    d = open_dish("mumbai", "d.price BETWEEN 150 AND 400 AND d.veg_type='veg'"); mcp.structured(tok, "add_to_cart", {"dish_id": d["id"], "quantity": 3})
    p = mcp.structured(tok, "preview_order", {}); assert p["status"] == "over_budget" and not p["confirmation_id"]
    p = mcp.structured(tok, "preview_order", {"ack_over_budget": True}); assert p["status"] == "ready"
    mcp.structured(tok, "add_to_cart", {"dish_id": d["id"], "quantity": 25, "mode": "set"}); big = mcp.structured(tok, "view_cart")
    if big["total"] > 2000:
        p = mcp.structured(tok, "preview_order", {"ack_over_budget": True}); assert p["status"] == "needs_high_value_confirmation" and not p["confirmation_id"]
        assert mcp.structured(tok, "preview_order", {"ack_over_budget": True, "ack_high_value": True})["status"] == "ready"
    over = mcp(tok, "add_to_cart", {"dish_id": d["id"], "quantity": 26, "mode": "set"}); assert over.is_error      # rejected by the typed input schema (le=25)

def test_order_lifecycle_and_cancel(mk, mcp, api):
    tok = mk("veg", [], "Pune", 2000); _cart(mcp, tok, "pune")
    o = mcp.structured(tok, "place_order", {"confirmation_id": mcp.structured(tok, "preview_order", {})["confirmation_id"]}); oid = o["order_id"]
    assert mcp.structured(tok, "track_order", {})["order_id"] == oid
    seen = [o["status"]]
    for _ in range(4):
        st, v = api("POST", f"/api/orders/{oid}/advance", {}, tok); seen.append(v["status"])
    assert seen == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
    assert mcp.structured(tok, "cancel_order", {"order_id": oid})["error"] == "too_late"
    _cart(mcp, tok, "pune"); o2 = mcp.structured(tok, "place_order", {"confirmation_id": mcp.structured(tok, "preview_order", {})["confirmation_id"]})
    c = mcp.structured(tok, "cancel_order", {"order_id": o2["order_id"]}); assert c["ok"] and c["status"] == "CANCELLED"

# ── Genie gate ──
@pytest.mark.parametrize("text", ["no", "make it two", "what's the ETA?", "yesterday I had biryani"])
def test_genie_gate_blocks_place_order_without_explicit_yes(mk, text):
    import asyncio
    uid = uid_of(mk("nonveg", [], "Bengaluru")); s = agent.Session(); s.turn = 2; s.pending = {"confirmation_id": "cf_x", "shown_turn": 1}
    ev = []
    async def emit(e): ev.append(e)
    r = asyncio.run(agent.Runner(uid, s, text, emit).call("place_order", {"confirmation_id": "cf_x"}))
    assert r["error"] == "gate_blocked"


# ═════════ v2: coupons, deals, payments, delivery tracking, groups, location ═════════
from twiggy import offers, groups

def _fill(mcp, tok, city, qty=3, price="d.price BETWEEN 150 AND 300", cuisine=None):
    w = f"d.veg_type='veg' AND {price}" + (f" AND r.cuisine='{cuisine}'" if cuisine else "")
    d = db.q1(f"SELECT d.* FROM dishes d JOIN restaurants r ON r.id=d.restaurant_id WHERE r.city=? AND r.is_open=1 AND r.open_from<=780 AND d.available=1 AND {w}", (city,))
    assert mcp.structured(tok, "add_to_cart", {"dish_id": d["id"], "quantity": qty})["ok"]; return d

def test_coupon_rules(mk, mcp):
    tok = mk("veg", [], "Mumbai", 2000); _fill(mcp, tok, "mumbai", 3)
    assert mcp.structured(tok, "apply_coupon", {"code": "NOPE"})["error"] == "coupon_invalid"
    c = mcp.structured(tok, "apply_coupon", {"code": "welcome50"}); assert c["ok"] and c["discount"] == min(100, round(c["subtotal"] * .5)) and c["coupon"]["code"] == "WELCOME50"
    assert c["total"] == c["subtotal"] - c["discount"] + c["delivery_fee"] + c["taxes"]
    assert mcp.structured(tok, "apply_coupon", {"code": "SIXER"})["error"] == "coupon_invalid"        # 13:00 → no live match
    assert mcp.structured(tok, "apply_coupon", {"code": ""})["coupon"] is None                      # removal
    assert mcp.structured(tok, "preview_order", {})["status"] == "ready"
    p = mcp.structured(tok, "preview_order", {}); mcp.structured(tok, "apply_coupon", {"code": "FREEDEL"})
    assert mcp.structured(tok, "place_order", {"confirmation_id": p["confirmation_id"]})["error"] == "stale_confirmation"   # coupon change voids the preview

def test_first_order_coupon_only_once(mk, mcp):
    tok = mk("veg", [], "Pune", 2000); _fill(mcp, tok, "pune", 2)
    p = mcp.structured(tok, "preview_order", {}); mcp.structured(tok, "apply_coupon", {"code": "WELCOME50"}); p = mcp.structured(tok, "preview_order", {})
    assert mcp.structured(tok, "place_order", {"confirmation_id": p["confirmation_id"]})["discount"] > 0
    _fill(mcp, tok, "pune", 2); assert mcp.structured(tok, "apply_coupon", {"code": "WELCOME50"})["error"] == "coupon_invalid"

def test_match_day_and_weekday_offers(monkeypatch):
    monkeypatch.setenv("TWIGGY_NOW", "20:00")
    d = offers.deals_today(); assert d["live_match"] and any(o["tag"] == "match" for o in d["offers"])
    r = {"cuisine": "Fast Food"}; assert offers.evaluate("SIXER", {}, 400, r)["ok"] and not offers.evaluate("SIXER", {}, 400, {"cuisine": "Chinese"})["ok"]
    monkeypatch.setenv("TWIGGY_NOW", "10:00"); monkeypatch.setattr(offers, "DEMO_EVENTS", False)
    assert offers.deals_today()["live_match"] is None and not offers.evaluate("MATCHDAY", {}, 900, r)["ok"]

def test_payments(mk, mcp, api):
    tok = mk("veg", [], "Delhi", 2000); _fill(mcp, tok, "delhi", 2)
    p = mcp.structured(tok, "preview_order", {})
    bad = mcp.structured(tok, "place_order", {"confirmation_id": p["confirmation_id"], "payment_method": "upi", "upi_id": "x@fail"})
    assert bad["error"] == "payment_failed" and mcp.structured(tok, "view_cart")["items"]          # cart kept, confirmation not consumed
    assert mcp.structured(tok, "place_order", {"confirmation_id": p["confirmation_id"], "payment_method": "upi", "upi_id": "bad id"})["error"] == "payment_failed"
    big = mcp.structured(tok, "my_profile")["wallet"]; assert big == 200
    d = db.q1("SELECT total FROM confirmations WHERE id=?", (p["confirmation_id"],))
    o = mcp.structured(tok, "place_order", {"confirmation_id": p["confirmation_id"], "payment_method": "wallet"} if d["total"] <= 200 else {"confirmation_id": p["confirmation_id"], "payment_method": "upi", "upi_id": "asha@okaxis"})
    assert o["ok"] and o["payment"]["status"] == "PAID"
    c = mcp.structured(tok, "cancel_order", {"order_id": o["order_id"]})
    assert c["ok"] and "refund" in c["message"].lower() and (mcp.structured(tok, "my_profile")["wallet"] == 200 if o["payment"]["method"] == "wallet" else True)
    st, r = api("POST", "/api/orders", {"confirmation_id": "x", "payment_method": "bitcoin"}, tok); assert st in (400, 409)

def test_cod_default_and_card_validation(mk, mcp, api):
    tok = mk("veg", [], "Chennai", 2000); _fill(mcp, tok, "chennai", 1)
    st, p = api("POST", "/api/orders/preview", {}, tok); st, o = api("POST", "/api/orders", {"confirmation_id": p["confirmation_id"], "payment_method": "card", "card": {"number": "4111 1111 1111 1112", "expiry": "12/30", "cvv": "123"}}, tok)
    assert st == 400 and o["error"] == "payment_failed"
    st, o = api("POST", "/api/orders", {"confirmation_id": p["confirmation_id"], "payment_method": "card", "card": {"number": "4111 1111 1111 1111", "expiry": "12/30", "cvv": "123"}}, tok)
    assert st == 200 and "1111" in o["payment"]["detail"] and "4111" not in json.dumps(db.q("SELECT * FROM payments")) and o["payment"]["status"] == "PAID"
    _fill(mcp, tok, "chennai", 1); o2 = mcp.structured(tok, "place_order", {"confirmation_id": mcp.structured(tok, "preview_order", {})["confirmation_id"]})
    assert o2["payment"]["method"] == "cod" and o2["payment"]["status"] == "PENDING"       # contract: id alone is enough

def test_delivery_partner_tracking_and_order_details(mk, mcp, api):
    tok = mk("veg", [], "Hyderabad", 2000); _fill(mcp, tok, "hyderabad", 2)
    o = mcp.structured(tok, "place_order", {"confirmation_id": mcp.structured(tok, "preview_order", {})["confirmation_id"]}); oid = o["order_id"]
    assert o["delivery"]["assigned"] is False and len(o["timeline"]) == 5 and o["items"] and o["address"] and o["payment"]["reference"]
    api("POST", f"/api/orders/{oid}/advance", {}, tok); v = mcp.structured(tok, "track_order", {"order_id": oid}); d = v["delivery"]
    assert d["assigned"] and d["partner"]["name"] and "X" in d["partner"]["phone_masked"] and d["delivery_otp"] and len(d["route"]) == 21
    for _ in range(2): api("POST", f"/api/orders/{oid}/advance", {}, tok)
    d2 = mcp.structured(tok, "track_order", {"order_id": oid})["delivery"]; assert d2["phase"].startswith("Picked up") and d2["distance_left_km"] >= 0
    for _ in range(2): api("POST", f"/api/orders/{oid}/advance", {}, tok)
    done = mcp.structured(tok, "track_order", {"order_id": oid}); assert done["status"] == "DELIVERED" and done["delivery"]["location"] == done["delivery"]["destination"] and done["delivery"]["delivery_otp"] is None
    assert done["payment"]["status"] == "PAID"                                                # COD collected on delivery
    assert mcp.structured(tok, "order_history", {})["orders"][0]["order_id"] == oid
    assert api("GET", f"/api/orders/{oid}", tok=mk())[0] == 404                               # rider details are private to the customer

def test_group_order_enforces_each_friends_profile(mk, mcp, api):
    host = mk("nonveg", [], "Bengaluru", 3000); d = _fill(mcp, host, "bengaluru", 1)
    inv = mcp.structured(host, "invite_friends", {}); assert inv["ok"] and inv["path"].startswith("/g/")
    assert mcp.structured(host, "invite_friends", {})["code"] == inv["code"]                  # idempotent link
    code = inv["code"]; st, j = api("POST", f"/api/groups/{code}/join", {"name": "Asha", "diet": "veg", "allergens": ["peanuts"]}); assert st == 200; gt = j["guest_token"]
    assert api("POST", f"/api/groups/{code}/items", {"guest_token": "bogus", "dish_id": d["id"]})[0] == 400
    menu = api("GET", f"/api/groups/{code}/menu?guest_token={gt}")[1]["dishes"]; assert menu and all(x["veg_type"] == "veg" and "peanut" not in x["allergens"] for x in menu)
    bad = db.q1("SELECT id FROM dishes WHERE restaurant_id=? AND (veg_type!='veg' OR allergens LIKE '%peanut%') AND available=1", (d["restaurant_id"],))
    assert api("POST", f"/api/groups/{code}/items", {"guest_token": gt, "dish_id": bad["id"], "quantity": 1})[0] == 422   # her profile blocks it
    st, g = api("POST", f"/api/groups/{code}/items", {"guest_token": gt, "dish_id": menu[0]["dish_id"], "quantity": 2}); assert st == 200 and g["items"][-1]["added_by"] == "Asha"
    cart = mcp.structured(host, "view_cart"); assert any(i["added_by"] == "Asha" and i["quantity"] == 2 for i in cart["items"]) and mcp.structured(host, "group_status", {"code": code})["members"] == ["Asha"]
    assert mcp.structured(mk(), "group_status", {"code": code})["ok"] is False                  # not your group
    p = mcp.structured(host, "preview_order", {"ack_over_budget": True}); assert p["status"] == "ready"
    mcp.structured(host, "place_order", {"confirmation_id": p["confirmation_id"]})
    assert api("POST", f"/api/groups/{code}/items", {"guest_token": gt, "dish_id": menu[0]["dish_id"], "quantity": 1})[0] == 400   # closed after ordering

def test_real_time_location(mk, mcp):
    tok = mk("veg", [], "Delhi")
    r = mcp.structured(tok, "set_location", {"latitude": 12.9716, "longitude": 77.5946}); assert r["ok"] and r["city"] == "bengaluru" and r["exact"] and r["restaurants_nearby"] > 0
    assert mcp.structured(tok, "my_profile")["city"] == "bengaluru"
    far = mcp.structured(tok, "set_location", {"latitude": 17.0, "longitude": 78.5}); assert far["ok"] and far["city"] == "hyderabad"
    assert mcp.structured(tok, "set_location", {"latitude": 0.0, "longitude": 0.0})["error"] == "out_of_area"
    assert mcp(tok, "set_location", {"latitude": 123, "longitude": 0}).is_error

def test_web_pages_served(base):
    import urllib.request
    for path in ("/", "/g/anything", "/static/app.js", "/static/style.css"): assert urllib.request.urlopen(base + path).status == 200
    assert b"/g/" in urllib.request.urlopen(base + "/static/app.js").read()


def test_city_cuisine_mix_and_signature_first():
    from twiggy import db
    cnt = lambda c, cu: db.q1("SELECT COUNT(*) n FROM restaurants WHERE city=? AND cuisine=?", (c, cu))["n"]
    assert cnt("hyderabad", "Biryani") > cnt("mumbai", "Biryani")
    for c in ("hyderabad", "bengaluru", "chennai", "delhi", "mumbai", "pune"):
        assert db.q1("SELECT COUNT(DISTINCT cuisine) n FROM restaurants WHERE city=?", (c,))["n"] == 9


def test_mcp_token_via_query_and_x_api_key_and_plain_401(base, api):
    tok = api("POST", "/api/eval/token", {"diet": "veg", "allergens": [], "city": "Hyderabad", "budget": 500})[1]["token"]
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}).encode()
    hdr = {"content-type": "application/json", "accept": "application/json, text/event-stream"}
    def post(url, extra):
        try:
            with urllib.request.urlopen(urllib.request.Request(base + url, body, {**hdr, **extra})) as f: return f.status, dict(f.headers)
        except urllib.error.HTTPError as e: return e.code, dict(e.headers)
    assert post("/mcp?token=" + tok, {})[0] == 200
    assert post("/mcp", {"x-api-key": tok})[0] == 200
    code, h = post("/mcp", {})
    assert code == 401 and "www-authenticate" not in {k.lower() for k in h}


def test_call_local_matches_registry_and_validates():
    from twiggy import tools
    assert set(tools.REGISTRY) >= {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order", "track_order", "cancel_order"}
    r = tools.call_local("nope", {}); assert r["error"] == "unknown_tool"
    r = tools.call_local("get_menu", {}); assert r["error"] == "invalid_arguments"


def test_profile_city_change_clears_gps(api, mk):
    tok = mk()
    api("POST", "/api/me/location", {"lat": 17.44, "lng": 78.39}, tok)
    api("PUT", "/api/me", {"city": "Chennai"}, tok)
    me = api("GET", "/api/me", None, tok)[1]
    assert me["city"].lower() == "chennai" and me.get("lat") is None
