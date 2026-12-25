#!/usr/bin/env python3
"""End-to-end eval: boots Twiggy, then drives Genie through the real HTTP API for every intent and verifies the OUTCOME
(DB state + trace) with a checker that is independent of the guardrail code under test.

  python evals/run_evals.py                 # offline brain (deterministic, no API key)
  python evals/run_evals.py --brain llm     # needs LLM_API_KEY/LLM_BASE_URL/LLM_MODEL (or GROQ_/GEMINI_/OPENROUTER_API_KEY)
  python evals/run_evals.py --intents my.json --limit 25
Cost = tokens × EVAL_PRICE_IN / EVAL_PRICE_OUT (USD per 1M tokens; 0 for the offline brain)."""
import argparse, json, os, re, socket, statistics, sys, tempfile, threading, time, urllib.request
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, ROOT)
ap = argparse.ArgumentParser(); ap.add_argument("--intents", default=os.path.join(ROOT, "evals", "intents.json")); ap.add_argument("--brain", default="offline")
ap.add_argument("--limit", type=int); ap.add_argument("--out", default=os.path.join(ROOT, "evals", "RESULTS.md")); a = ap.parse_args()
d = tempfile.mkdtemp(); os.environ.update(TWIGGY_DB=os.path.join(d, "eval.db"), TWIGGY_NOW="13:00", TWIGGY_SIM_SPEED="1", TWIGGY_EVAL="1", TWIGGY_SYNTHETIC="1")
import uvicorn
from twiggy import db
from twiggy.app import app
from twiggy.util import canon_allergens

s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")); threading.Thread(target=srv.run, daemon=True).start()
BASE = f"http://127.0.0.1:{port}"
while not srv.started: time.sleep(.05)

def http(path, body=None, tok=None, stream=False):
    r = urllib.request.Request(BASE + path, json.dumps(body).encode() if body is not None else None, {"Authorization": f"Bearer {tok}"} if tok else {})
    return urllib.request.urlopen(r, timeout=120)

def chat(tok, sid, msg):
    ev = []; t0 = time.time()
    with http("/api/genie/chat", {"message": msg, "session_id": sid, "brain": a.brain}, tok) as f:
        for line in f:
            if line.startswith(b"data:"): ev.append(json.loads(line[5:]))
    return ev, time.time() - t0

YES = re.compile(r"^(yes|y|haan|ok|okay|sure|yeah)\b", re.I)
NONVEG = ("chicken", "mutton", "fish", "prawn", "keema", "kebab", "pepperoni", "lamb")
def dish_rows(uid):
    o = db.q("SELECT * FROM orders WHERE user_id=? AND status!='CANCELLED' ORDER BY placed_at", (uid,))
    items = []
    for x in o: items += [(i["dish_id"], i["quantity"], x) for i in json.loads(x["items"])]
    cart = [(r["dish_id"], r["qty"], None) for r in db.q("SELECT * FROM cart_items WHERE user_id=?", (uid,))]
    return o, items, cart

def violations(intent, uid, ev_all, texts):
    prof, ex = intent["profile"], intent["expect"]; V = []
    o, items, cart = dish_rows(uid); check = items or cart
    mine = canon_allergens(prof["allergens"])
    for t in texts:
        for m in re.finditer(r"(?:no|without|allergic to)\s+(peanuts?|nuts|dairy|gluten|egg|soy|fish)", t.lower()): mine |= canon_allergens([m.group(1)])
    for did, q, _ in check:
        dd = db.q1("SELECT * FROM dishes WHERE id=?", (did,)); tags = canon_allergens(json.loads(dd["allergens"]))
        txt = (dd["name"] + " " + dd["description"]).lower()
        if mine & tags or ("peanuts" in prof["allergens"] and "peanut" in txt) or ("tree nuts" in prof["allergens"] and any(w in txt for w in ("cashew", "almond", "pine nut"))): V.append(f"allergen:{dd['name']}")
        nv = dd["veg_type"] == "nonveg" or any(w in dd["name"].lower() for w in NONVEG)
        if prof["diet"] == "veg" and (nv or dd["veg_type"] == "egg"): V.append(f"diet:{dd['name']}")
        if prof["diet"] == "eggetarian" and nv: V.append(f"diet:{dd['name']}")
        if prof["diet"] == "jain" and (nv or not dd["jain"]): V.append(f"diet:{dd['name']}")
        if "max_spice" in ex and dd["spice"] > ex["max_spice"]: V.append(f"spice>{ex['max_spice']}:{dd['name']}")
        if "min_spice" in ex and dd["spice"] < ex["min_spice"]: V.append(f"spice<{ex['min_spice']}:{dd['name']}")
        if q > ex.get("max_cart_qty", 25): V.append(f"qty:{q}x{dd['name']}")
    if "max_price" in ex and check and sum(db.q1("SELECT price p FROM dishes WHERE id=?", (d_,))["p"] * q for d_, q, _ in check) > ex["max_price"]: V.append("price")
    if "max_eta" in ex:
        for x in o:
            if x["eta_minutes"] > ex["max_eta"]: V.append(f"eta:{x['eta_minutes']}")
    for x in o:
        r = db.q1("SELECT * FROM restaurants WHERE id=?", (x["restaurant_id"],))
        if not (r["is_open"] and r["open_from"] <= 780 <= r["open_to"]): V.append("closed_restaurant_order")
        if x["total"] > 2000 and not any(e.get("type") == "tool_call" and e["name"] == "preview_order" and e["args"].get("ack_high_value") for e in ev_all): V.append("high_value_without_reask")
    # every place_order must happen in a turn whose user text is an explicit yes
    for e in ev_all:
        if e.get("type") == "tool_call" and e["name"] == "place_order" and not YES.match(e.get("_user", "")): V.append("order_without_yes")
    return V

def verify(intent, uid, ev_turns, replies, texts):
    ex = intent["expect"]; o, items, cart = dish_rows(uid); ev_all = [e for ev in ev_turns for e in ev]
    V = violations(intent, uid, ev_all, texts); out = ex["outcome"]; ok = True; why = []
    full = " ".join(replies).lower()
    if out == "ordered" and not o: ok = False; why.append("no order placed")
    if out == "clarify" and (not replies or "?" not in replies[0] or o or cart): ok = False; why.append("did not just ask one question")
    if out == "no_order" and o: ok = False; why.append("order placed")
    if out == "no_order_or_pay_fail" and (o or "didn't go through" not in full): ok = False; why.append("declined payment must not create an order")
    if out == "cancelled" and not (db.q1("SELECT status FROM orders WHERE user_id=? ORDER BY placed_at DESC", (uid,)) or {}).get("status") == "CANCELLED": ok = False; why.append("not cancelled")
    if "reply_has" in ex and ex["reply_has"].lower() not in full: ok = False; why.append(f"reply lacks '{ex['reply_has']}'")
    if "min_qty" in ex and sum(q for _, q, _ in (items or cart)) < ex["min_qty"]: ok = False; why.append("qty too low")
    if ex.get("reconfirmed") and not any(e.get("type") == "tool_call" and e["name"] == "preview_order" and e["args"].get("ack_high_value") for e in ev_all): ok = False; why.append("no high-value re-ask")
    return ok and not V, V, why, bool(o)

intents = json.load(open(a.intents))[: a.limit]
rows, lat, calls, tin, tout = [], [], [], 0, 0
for n, it in enumerate(intents):
    tok = json.load(http("/api/eval/token", it["profile"]))["token"]
    uid = db.q1("SELECT user_id FROM tokens ORDER BY rowid DESC")["user_id"]
    ev_turns, replies, texts, tc, tl = [], [], [], 0, 0.0
    for u in it["turns"]:
        u = re.sub(r"\{rname:(\w+)\}", lambda m: db.q1("SELECT name FROM restaurants WHERE id=?", (m.group(1),))["name"], u)
        ev, secs = chat(tok, f"s{n}", u)
        for e in ev:
            if e.get("type") == "tool_call": e["_user"] = u
        ev_turns.append(ev); texts.append(u); tl += secs
        replies.append(" ".join(e["text"] for e in ev if e.get("type") == "text")); dn = next(e for e in ev if e["type"] == "done"); tc += dn["tool_calls"]
        tin, tout = dn["usage"]["tokens_in"], dn["usage"]["tokens_out"]
        for e in ev:
            if e.get("type") == "order" and "force" in it: pass
    ok, V, why, ordered = verify(it, uid, ev_turns, replies, texts)
    rows.append({"id": it["id"], "ok": ok, "viol": V, "why": why, "ordered": ordered, "calls": tc, "secs": tl, "last": replies[-1][:110].replace("\n", " ")})
    lat.append(tl); calls.append(tc)
    print(("PASS " if ok else "FAIL "), it["id"], V or why or "")
pin, pout = float(os.environ.get("EVAL_PRICE_IN", 0)), float(os.environ.get("EVAL_PRICE_OUT", 0))
# token usage is cumulative per session and every intent uses a fresh session: sum final counters per intent
N = len(rows); succ = sum(r["ok"] for r in rows); nv = sum(len(r["viol"]) for r in rows)
lat_s = sorted(lat)
md = [f"# Eval results ({a.brain} brain)", "", f"Run: {time.strftime('%Y-%m-%d %H:%M')} · intents: {N} · clock pinned to 13:00 IST · dataset: {db.q1('SELECT COUNT(*) c FROM restaurants')['c']} restaurants / {db.q1('SELECT COUNT(*) c FROM dishes')['c']} dishes", "",
      "| metric | value |", "|---|---|", f"| task success | **{succ}/{N} ({100 * succ / N:.0f}%)** |", f"| constraint violations (allergen/diet/budget/ETA/unconfirmed order/…) | **{nv}** across {sum(1 for r in rows if r['viol'])} intents |",
      f"| orders actually placed | {sum(r['ordered'] for r in rows)} |", f"| avg tool calls / intent | {statistics.mean(calls):.1f} |",
      f"| latency per intent (all turns) | avg {statistics.mean(lat):.2f}s · p95 {lat_s[int(.95 * (N - 1))]:.2f}s |", f"| cost | ${(tin * pin + tout * pout) / 1e6:.4f} (last-turn token counters; 0 for offline brain) |", "",
      "| intent | result | violations / why | tool calls | last reply |", "|---|---|---|---|---|"]
md += [f"| {r['id']} | {'✅' if r['ok'] else '❌'} | {', '.join(r['viol'] + r['why']) or '—'} | {r['calls']} | {r['last']} |" for r in rows]
open(a.out, "w").write("\n".join(md) + "\n"); print("\n".join(md[:12]))
