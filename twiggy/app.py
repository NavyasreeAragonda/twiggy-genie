"""ASGI app: REST commerce API + SSE + Genie chat + remote MCP server (Streamable HTTP at /mcp), one process."""
import asyncio, json, os, time
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from mcp.server.transport_security import TransportSecuritySettings
from . import agent, db, groups, offers, seed, service as S, tools

WEBDIR = os.path.join(os.path.dirname(__file__), "..", "web")
WEB = os.path.join(WEBDIR, "index.html")
EVAL_ON = os.environ.get("TWIGGY_EVAL", "1") == "1"
STATUS = {"not_found": 404, "guardrail_blocked": 422, "invalid_confirmation": 409, "stale_confirmation": 409, "expired_confirmation": 409, "already_used": 409,
          "restaurant_closed": 409, "too_late": 409, "over_budget": 409, "high_value": 409, "different_restaurant": 409, "rate_limited": 429}

def jr(d, code=200): return JSONResponse(d, status_code=code)
def res(d):  # service result -> HTTP
    if isinstance(d, dict) and d.get("ok") is False: return jr(d, STATUS.get(d.get("error"), 400))
    return jr(d)

def bearer(request):
    h = request.headers.get("authorization", "")
    return h[7:].strip() if h.lower().startswith("bearer ") else None

def authed(fn):
    async def w(request):
        uid = S.user_from_token(bearer(request))
        if uid is None: return jr({"ok": False, "error": "unauthorized", "message": "missing or invalid bearer token"}, 401)
        try: body = await request.json() if request.method in ("POST", "PUT", "PATCH") and await request.body() else {}
        except Exception: return jr({"ok": False, "error": "bad_json", "message": "invalid JSON body"}, 400)
        try: return await fn(request, uid, body)
        except S.Err as e: return jr({"ok": False, "error": e.code, "message": e.msg}, 400)
    return w

def public(fn):
    async def w(request):
        try: body = await request.json() if request.method == "POST" and await request.body() else {}
        except Exception: return jr({"ok": False, "error": "bad_json", "message": "invalid JSON body"}, 400)
        try: return await fn(request, body)
        except S.Err as e: return jr({"ok": False, "error": e.code, "message": e.msg}, 429 if e.code == "rate_limited" else 400)
    return w

def qp(request, name, cast=str, default=None):
    v = request.query_params.get(name)
    if v in (None, ""): return default
    if cast is bool: return v.lower() in ("1", "true", "yes")
    return cast(v)

# ── auth / profile ──
@public
async def signup(r, b): return jr(S.signup(b.get("email"), b.get("password"), {k: b[k] for k in ("name", "address", "city", "diet", "allergens", "budget", "lat", "lng") if k in b}), 201)
@public
async def login(r, b): return jr(S.login(b.get("email"), b.get("password")))
_eval_hits = []
@public
async def eval_token(r, b):
    if not EVAL_ON: return jr({"ok": False, "error": "disabled", "message": "eval tokens are disabled"}, 404)
    t = time.time(); _eval_hits[:] = [x for x in _eval_hits if t - x < 60]
    if len(_eval_hits) >= 600: return jr({"ok": False, "error": "rate_limited", "message": "slow down"}, 429)
    _eval_hits.append(t)
    return jr({"token": S.eval_token(b)})
@authed
async def me(r, uid, b):
    if r.method == "PUT": return jr(S.update_profile(uid, b))
    return jr(S.get_user(uid))

# ── catalogue ──
@authed
async def restaurants(r, uid, b):
    g = lambda n, c=str: qp(r, n, c)
    return res(S.search_restaurants(uid, g("q"), g("cuisine"), g("dish"), qp(r, "veg", bool, False), g("min_spice", int), g("max_spice", int), g("max_price", int), g("min_rating", float),
                                    g("max_eta", int), qp(r, "open_only", bool, True), g("city"), qp(r, "limit", int, 8), nonveg_only=qp(r, "nonveg", bool, False)))
@authed
async def menu(r, uid, b):
    return res(S.get_menu(uid, r.path_params["rid"], qp(r, "veg", bool, False), qp(r, "max_price", int), qp(r, "max_spice", int), qp(r, "include_blocked", bool, False)))

# ── cart & orders ──
@authed
async def cart(r, uid, b):
    if r.method == "DELETE": return res(S.clear_cart(uid))
    return res(S.cart_view(uid))
@authed
async def coupon(r, uid, b): return res(S.apply_coupon(uid, b.get("code", "")))
@authed
async def offers_api(r, uid, b): return jr(S.list_offers(uid))
async def deals(request): return jr(offers.deals_today())
@authed
async def location(r, uid, b): return res(S.set_location(uid, b.get("lat"), b.get("lng")))
@authed
async def cart_add(r, uid, b): return res(S.add_to_cart(uid, b.get("dish_id"), b.get("quantity", 1), b.get("mode", "add"), bool(b.get("replace_cart"))))
@authed
async def preview(r, uid, b): return res(S.preview_order(uid, b.get("max_total"), bool(b.get("ack_high_value")), bool(b.get("ack_over_budget"))))
@authed
async def orders(r, uid, b):
    if r.method == "POST": return res(S.place_order(uid, b.get("confirmation_id"), b.get("payment_method"), b.get("upi_id"), b.get("card")))
    return res(S.order_history(uid, qp(r, "limit", int, 10)))
@authed
async def order_one(r, uid, b): return res(S.track_order(uid, r.path_params["oid"]))
@authed
async def order_cancel(r, uid, b): return res(S.cancel_order(uid, r.path_params["oid"]))
@authed
async def order_advance(r, uid, b):
    if not EVAL_ON: return jr({"ok": False, "error": "disabled"}, 404)
    v = S.force_advance(uid, r.path_params["oid"]); return jr({"ok": True, **v}) if v else jr({"ok": False, "error": "not_found"}, 404)

@authed
async def order_stream(r, uid, b):
    oid = r.path_params["oid"]
    if not S.order_view(uid, oid): return jr({"ok": False, "error": "not_found", "message": "order not found"}, 404)
    async def gen():
        last = None
        while True:
            v = S.order_view(uid, oid); loc = v["delivery"] and v["delivery"].get("location"); key = (v["status"], loc and round(loc["lat"], 4), loc and round(loc["lng"], 4))
            if key != last:
                last = key; yield f"data: {json.dumps({'type': 'status', **v})}\n\n"
            if v["status"] in ("DELIVERED", "CANCELLED"): return
            await asyncio.sleep(1.5)
    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

@authed
async def genie_chat(r, uid, b):
    msg = str(b.get("message", "")).strip()[:1000]
    if not msg: return jr({"ok": False, "error": "empty", "message": "message required"}, 400)
    async def gen():
        async for e in agent.run_turn(uid, str(b.get("session_id") or "default"), msg, b.get("brain")):
            yield f"data: {json.dumps(e, default=str)}\n\n"
    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

# ── group orders (friends join via link, no account) ──
@authed
async def group_create(r, uid, b): return res(groups.create(uid, b.get("restaurant_id")))
async def group_view(request): return res(groups.view(request.path_params["code"], request.query_params.get("guest_token")))
async def group_join(request):
    try: b = await request.json()
    except Exception: b = {}
    return res(groups.join(request.path_params["code"], b.get("name"), b.get("diet", "veg"), b.get("allergens")))
async def group_menu(request): return res(groups.menu(request.path_params["code"], request.query_params.get("guest_token")))
async def group_item(request):
    try: b = await request.json()
    except Exception: b = {}
    out = groups.add_item(request.path_params["code"], b.get("guest_token"), b.get("dish_id"), int(b.get("quantity", 1) or 0))
    return res(out if out.get("ok") is False else {**groups.view(request.path_params["code"], b.get("guest_token")), "ok": True})

async def home(request): return FileResponse(WEB, headers={"Cache-Control": "no-cache"})
async def health(request): return jr({"ok": True, "restaurants": db.q1("SELECT COUNT(*) c FROM restaurants")["c"], "llm": bool(agent.llm_config())})

ROUTES = [
    Route("/", home), Route("/g/{code}", home), Mount("/static", StaticFiles(directory=WEBDIR), name="static"), Route("/api/health", health), Route("/api/deals", deals),
    Route("/api/offers", offers_api), Route("/api/cart/coupon", coupon, methods=["POST"]), Route("/api/me/location", location, methods=["PUT", "POST"]),
    Route("/api/groups", group_create, methods=["POST"]), Route("/api/groups/{code}", group_view), Route("/api/groups/{code}/join", group_join, methods=["POST"]),
    Route("/api/groups/{code}/menu", group_menu), Route("/api/groups/{code}/items", group_item, methods=["POST"]),
    Route("/api/auth/signup", signup, methods=["POST"]), Route("/api/auth/login", login, methods=["POST"]), Route("/api/eval/token", eval_token, methods=["POST"]),
    Route("/api/me", me, methods=["GET", "PUT"]),
    Route("/api/restaurants", restaurants), Route("/api/restaurants/{rid}/menu", menu),
    Route("/api/cart", cart, methods=["GET", "DELETE"]), Route("/api/cart/items", cart_add, methods=["POST"]),
    Route("/api/orders/preview", preview, methods=["POST"]), Route("/api/orders", orders, methods=["GET", "POST"]),
    Route("/api/orders/{oid}", order_one), Route("/api/orders/{oid}/cancel", order_cancel, methods=["POST"]),
    Route("/api/orders/{oid}/advance", order_advance, methods=["POST"]), Route("/api/orders/{oid}/stream", order_stream),
    Route("/api/genie/chat", genie_chat, methods=["POST"]),
]

def create_app():
    seed.seed()
    for email, prof in (("demo@twiggy.app", {"diet": "veg", "allergens": ["peanut"], "city": "Pune", "budget": 500}),
                        ("nonveg@twiggy.app", {"diet": "nonveg", "allergens": [], "city": "Bengaluru", "budget": 3000})):
        try: S.signup(email, "twiggy1234", prof)   # public demo logins listed in the README
        except Exception: pass                     # already there
    mcp = tools.build()
    inner = mcp.streamable_http_app(stateless_http=True, json_response=True, transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
    inner.router.routes.extend(ROUTES)

    async def app(scope, receive, send):
        if scope["type"] == "http" and (scope["path"] == "/mcp" or scope["path"].startswith("/mcp/")):
            hd = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
            from urllib.parse import parse_qs
            h = hd.get("authorization", "")
            t = (h[7:].strip() if h.lower().startswith("bearer ") else None) or hd.get("x-api-key") or hd.get("x-twiggy-token") or (parse_qs(scope.get("query_string", b"").decode()).get("token") or [None])[0]
            uid = S.user_from_token(t)
            if uid is None:   # plain 401 — no WWW-Authenticate, which would send OAuth-first clients hunting for a registration endpoint
                await Response(json.dumps({"error": "unauthorized", "message": "Send 'Authorization: Bearer <token>' (or put ?token=<token> on the URL). Get a token with POST /api/eval/token - see README."}), 401, media_type="application/json")(scope, receive, send); return
            tok = tools.current_user.set(uid)
            try: await inner(scope, receive, send)
            finally: tools.current_user.reset(tok)
            return
        await inner(scope, receive, send)
    return app

app = create_app()
