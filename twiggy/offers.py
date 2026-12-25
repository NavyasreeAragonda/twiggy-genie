"""Coupons, deals of the day and match-day (cricket / IPL) offers. All rules are evaluated server-side."""
import json, os
from datetime import datetime
from . import db
from .util import IST, now

DATA = os.path.join(os.path.dirname(__file__), "..", "data", "events.json")
DEMO_EVENTS = os.environ.get("TWIGGY_DEMO_EVENTS", "1") == "1"
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

C = lambda code, title, desc, kind, value=0, cap=0, min=0, **kw: dict(code=code, title=title, desc=desc, kind=kind, value=value, cap=cap, min=min, **kw)
COUPONS = [
    C("WELCOME50", "Welcome offer", "50% off up to ₹100 on your first order (min ₹149)", "pct", 50, 100, 149, first_only=True),
    C("FLAT75", "Flat ₹75 off", "₹75 off on items worth ₹399+", "flat", 75, 0, 399),
    C("FREEDEL", "Free delivery", "Free delivery on items worth ₹199+", "freedel", 0, 0, 199),
    C("LUNCH30", "Lunch break", "₹30 off between 12 pm and 3 pm (min ₹199)", "flat", 30, 0, 199, hours=(12, 15)),
    C("BIRYANI20", "Biryani lovers", "20% off up to ₹80 at Biryani restaurants (min ₹249)", "pct", 20, 80, 249, cuisines=["Biryani"]),
    # weekday deals
    C("MEALMON", "Meal Deal Monday", "15% off up to ₹75 on anything (min ₹199)", "pct", 15, 75, 199, days=[0]),
    C("TANDOORTUE", "Tandoori Tuesday", "20% off up to ₹100 at North Indian kitchens (min ₹249)", "pct", 20, 100, 249, days=[1], cuisines=["North Indian"]),
    C("WOKWED", "Wok Wednesday", "20% off up to ₹100 on Chinese (min ₹249)", "pct", 20, 100, 249, days=[2], cuisines=["Chinese"]),
    C("THALITHU", "South Indian Thursday", "20% off up to ₹100 on South Indian (min ₹199)", "pct", 20, 100, 199, days=[3], cuisines=["South Indian"]),
    C("PIZZAFRI", "Pizza & Pasta Friday", "25% off up to ₹125 on Italian (min ₹299)", "pct", 25, 125, 299, days=[4], cuisines=["Italian"]),
    C("CHAATSAT", "Street Food Saturday", "20% off up to ₹80 on Street Food (min ₹149)", "pct", 20, 80, 149, days=[5], cuisines=["Street Food"]),
    C("BIRYANISUN", "Biryani Sunday", "25% off up to ₹120 at Biryani restaurants (min ₹299)", "pct", 25, 120, 299, days=[6], cuisines=["Biryani"]),
    # match-day offers: valid only while a cricket match window is live
    C("MATCHDAY", "Match-day special", "₹100 off on items worth ₹499+ during a live match", "flat", 100, 0, 499, event=True),
    C("SIXER", "Sixer snacks", "20% off up to ₹120 on Fast Food & Street Food during a match (min ₹299)", "pct", 20, 120, 299, event=True, cuisines=["Fast Food", "Street Food"]),
    C("WICKET", "Wicket delivery", "Free delivery during a live match (min ₹249)", "freedel", 0, 0, 249, event=True),
]
BY_CODE = {c["code"]: c for c in COUPONS}

def events():
    """Match windows from data/events.json (edit it with the real IPL fixtures) + an always-on demo match night."""
    ev = []
    try: ev = json.load(open(DATA, encoding="utf-8"))
    except Exception: pass
    n = now()
    if DEMO_EVENTS:
        ev.append({"id": "demo-match-night", "title": "Match Night (demo fixture)", "teams": "Mumbai Mavericks vs Chennai Challengers", "sample": True,
                   "start": n.replace(hour=19, minute=0, second=0, microsecond=0).isoformat(), "end": n.replace(hour=23, minute=59, second=0, microsecond=0).isoformat(),
                   "note": "Sample fixture for demos. Put real IPL fixtures in data/events.json and set TWIGGY_DEMO_EVENTS=0."})
    return ev

def _t(s): return datetime.fromisoformat(s).astimezone(IST)

def active_event():
    n = now()
    for e in events():
        if _t(e["start"]) <= n <= _t(e["end"]): return e
    return None

def next_event():
    n = now(); up = sorted((e for e in events() if _t(e["start"]) > n), key=lambda e: e["start"])
    return up[0] if up else None

def evaluate(code, user, sub, restaurant, uid=None):
    """-> {ok, discount, free_delivery, message}. Pure rule check; never trusts the client."""
    c = BY_CODE.get((code or "").strip().upper())
    no = lambda m: {"ok": False, "discount": 0, "free_delivery": False, "message": m}
    if not c: return no(f"'{code}' is not a valid coupon code")
    n = now()
    if c.get("days") and n.weekday() not in c["days"]: return no(f"{c['code']} is only valid on {', '.join(DAYS[d] for d in c['days'])}s")
    if c.get("event") and not active_event(): return no(f"{c['code']} is only valid while a cricket match is live")
    if c.get("hours") and not (c["hours"][0] <= n.hour < c["hours"][1]): return no(f"{c['code']} is valid {c['hours'][0] % 12 or 12}–{c['hours'][1] % 12 or 12} pm only")
    if c.get("cuisines") and not any(x.lower() in (restaurant["cuisine"] or "").lower() for x in c["cuisines"]): return no(f"{c['code']} is valid only at {' / '.join(c['cuisines'])} restaurants")
    if sub < c["min"]: return no(f"{c['code']} needs items worth ₹{c['min']} (you have ₹{sub})")
    if c.get("first_only") and uid and db.q1("SELECT 1 FROM orders WHERE user_id=? AND status!='CANCELLED'", (uid,)): return no(f"{c['code']} is for first orders only")
    if c["kind"] == "flat": d = min(c["value"], sub)
    elif c["kind"] == "pct": d = min(int(round(sub * c["value"] / 100)), c["cap"] or sub)
    else: d = 0
    return {"ok": True, "discount": d, "free_delivery": c["kind"] == "freedel", "message": f"{c['code']} applied: " + (f"₹{d} off" if d else "free delivery"), "title": c["title"]}

def deals_today(user=None, restaurant=None, sub=0):
    n = now(); ev = active_event(); nxt = None if ev else next_event(); out = []
    for c in COUPONS:
        if c.get("days") and n.weekday() not in c["days"]: continue
        if c.get("event") and not ev: continue
        if c.get("hours") and not (c["hours"][0] <= n.hour < c["hours"][1]): continue
        tag = "match" if c.get("event") else "today" if c.get("days") else "hours" if c.get("hours") else "always"
        out.append({"code": c["code"], "title": c["title"], "description": c["desc"], "tag": tag, "min_order": c["min"], "cuisines": c.get("cuisines", [])})
    out.sort(key=lambda d: ["match", "today", "hours", "always"].index(d["tag"]))
    return {"ok": True, "date": n.strftime("%A, %d %b %Y"), "weekday_special": next((c["title"] for c in COUPONS if n.weekday() in c.get("days", [])), None),
            "live_match": ev and {"title": ev["title"], "teams": ev.get("teams"), "ends": ev["end"], "sample": bool(ev.get("sample")), "note": ev.get("note", "")},
            "next_match": nxt and {"title": nxt["title"], "teams": nxt.get("teams"), "starts": nxt["start"]}, "offers": out}
