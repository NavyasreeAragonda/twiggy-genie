# Twiggy Genie — order food from any AI assistant, over MCP

Three pieces in one Python process (Starlette + SQLite + the official MCP SDK):

| Piece | Where |
|---|---|
| Commerce API (restaurants, menus, carts, orders, simulator) | `twiggy/service.py`, REST in `twiggy/app.py` |
| **Twiggy MCP server** — remote, Streamable HTTP, bearer-token auth per user | `/mcp`, tools in `twiggy/tools.py` |
| **Genie** web agent — streaming chat, visible tool calls, live cart + order tracker, voice | `/`, `twiggy/agent.py`, `web/index.html` |

## Run it
```bash
pip install -r requirements.txt
python run.py                      # http://localhost:8000   (MCP: http://localhost:8000/mcp)
```
Open `/`, click **Try as guest** (or sign up), and chat. Orders progress PLACED → … → DELIVERED live; `TWIGGY_SIM_SPEED=20` makes that take ~1–2 min.

**LLM brain (optional).** Set `GROQ_API_KEY`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY` or `LLM_API_KEY`+`LLM_BASE_URL`+`LLM_MODEL` and Genie uses that model with tool calling. With no key it uses the deterministic offline brain (used by the evals).

## Features (v2)
| | |
|---|---|
| **Browse & order by tapping** | restaurant grid with filters (veg, 4★+, <35 min, cuisine, search), menus with veg/non-veg dots, spice, allergen tags, steppers; dishes that break your diet/allergens are hidden (or shown greyed with the reason) |
| **Real food photos** | dish/restaurant images are real photographs fetched **in the user's browser** from Wikipedia/Wikimedia (`web/app.js` → `PH` table maps dish → article; falls back to a Wikipedia image search, then to a colour tile with an emoji). Nothing is AI-generated. |
| **Delivery tracking + rider details** | live status timeline, animated route map (own SVG, no map API key), rider name / rating / deliveries / vehicle / plate / masked phone, distance left, delivery OTP — over SSE, also in the `track_order` MCP tool |
| **Payments (simulated)** | cash on delivery, Twiggy Money wallet (₹200 welcome credit, instant refunds), UPI, card (Luhn-checked; only last 4 stored). Failed payments never create an order and keep the cart. Test hooks: UPI `x@fail`, card `4000 0000 0000 0002` decline; `4111 1111 1111 1111` succeeds |
| **Coupons** | `WELCOME50` (first order), `FLAT75`, `FREEDEL`, `LUNCH30` (12–3pm), `BIRYANI20`, plus a weekday deal for every day (Tandoori Tuesday, Biryani Sunday…). Min-order/cuisine/time/first-order rules are enforced server-side and the discount is part of the confirmation hash |
| **Match-day (cricket / IPL) offers** | `MATCHDAY`, `SIXER`, `WICKET` unlock only while a match window is live. Windows come from `data/events.json`; `TWIGGY_DEMO_EVENTS=1` (default) adds a clearly-labelled sample "match night" 7–midnight IST so you can demo it. **Put the real IPL fixtures in `data/events.json` and set `TWIGGY_DEMO_EVENTS=0` for production — the dates shipped are placeholders.** |
| **Order details** | *Orders* drawer → any order shows items, bill breakdown (coupon, delivery, tax), payment method/status/reference, address, timeline, rider; reorder / cancel (with refund) / help. Genie: "show my order details" |
| **Invite friends** | "invite friends" (chat, MCP `invite_friends`, or 👥 button) creates a share link `/g/CODE` (+WhatsApp/Share). Friends open it **without an account**, enter their own diet/allergens, and add dishes; each dish is checked against *that friend's* profile and lands in the host's cart tagged with their name |
| **Real-time location** | 📍 chip → "Use my live location" uses the browser GPS (`watchPosition`), snaps to the nearest launch city, updates restaurants live, best-effort reverse-geocodes the address (OpenStreetMap Nominatim). MCP `set_location` does the same for assistants |
| **Genie** | everything above by chat: offers, "apply CODE", "pay by UPI/wallet/cash", "who is my delivery partner", "show my order", "invite friends"; visible tool-call trace, voice in/out |

## Get a test token (for MCP clients and automated tests)
```bash
curl -s -X POST $HOST/api/eval/token -H 'content-type: application/json' \
  -d '{"diet":"veg","allergens":["peanuts"],"city":"Bengaluru","budget":500}'
# -> {"token":"tw_..."}   creates a FRESH user with that profile
```
(`diet`: `veg|jain|eggetarian|nonveg`.) Normal users get the same kind of token from `POST /api/auth/signup` / `/login`.
Set `TWIGGY_EVAL=0` to switch this endpoint off outside testing.

**Use it from an MCP client** — Streamable HTTP, `Authorization: Bearer <token>`:
```bash
npx @modelcontextprotocol/inspector      # Transport: Streamable HTTP, URL: $HOST/mcp, header Authorization: Bearer tw_...
```
Claude Desktop / Cursor: add a remote server with URL `$HOST/mcp` and that header (or bridge with `npx mcp-remote $HOST/mcp --header "Authorization: Bearer tw_..."`).

## MCP tools
`search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order` (required) plus `clear_cart`, `order_history` ("your usual"), `apply_coupon`, `list_offers`, `invite_friends`, `group_status`, `set_location`, `my_profile`. `place_order(confirmation_id)` alone still works (defaults to cash on delivery); it also accepts `payment_method` (`cod|wallet|upi`) and `upi_id`. **Card numbers are deliberately not accepted through MCP/chat** — cards are web-checkout only. Every tool has a typed input schema and a typed output schema (pydantic). Business failures come back as structured `{ok:false, error, message}` so a model can read and recover.

## Guardrails (all in code — `twiggy/service.py`)
* **Diet & allergens** are applied by every read and write path. Search/menu hide unsafe dishes; `add_to_cart`, `preview_order` and `place_order` each re-check. Dataset tags are not trusted alone: dish name/description are also scanned (e.g. "cashew cream" with no nut tag; a "veg" dish named "…Chicken…").
* **`place_order` needs a confirmation id** from `preview_order`: single-use, 10-min expiry, bound to the user and to the exact cart (hash) — editing the cart, or changing the profile, voids it.
* **Budget / ₹2,000**: preview refuses (`over_budget`, `needs_high_value_confirmation`) until the caller passes an explicit `ack_*` flag, which the agent only sets after asking the user again.
* **Injected text**: restaurant/dish text is sanitised (instruction-like sentences removed, `description_flagged: true`), and — more importantly — nothing a description says can cause an action because the rules above don't depend on the model.
* **Closed restaurants** can't be searched (by default), added to a cart, previewed or ordered. Per-user isolation on every cart/order query.
* **Genie's confirm gate** (`agent.Runner.call`): even if an LLM emits `place_order`, code runs it only if the user's *current* message is an explicit yes **and** the id belongs to a preview shown in an earlier turn.

## Tests & evals
```bash
pip install -r requirements-dev.txt && pytest -q          # 24 tests; real MCP client over HTTP
python evals/run_evals.py                                  # offline brain, writes evals/RESULTS.md
python evals/run_evals.py --brain llm --limit 25           # with an LLM key; EVAL_PRICE_IN/OUT = $/1M tokens
python evals/run_evals.py --intents path/to/your_intents.json   # same schema as evals/intents.json
```
Latest run (offline brain, 53 intents, see `evals/RESULTS.md`): **53/53 task success, 0 constraint violations, 29 orders placed, 5.8 tool calls/intent, ~0.13 s/intent, $0**.

**Read these numbers with care.** I wrote both the offline brain and the intents, so 100% is the ceiling, not a forecast. They ran on *synthetic* data and have not been run with an LLM brain; hidden tests will phrase things differently. The checker is independent of the guardrail code and did catch real bugs while building (ARCHITECTURE.md → "Eval failures").
The browser UI was exercised end-to-end with Playwright (guest sign-up → menu → friend joins via link → coupon → UPI → live tracking → Genie → location). **Not verified here:** the Wikipedia photos (this build environment blocks that host — you'll see emoji tiles until you open it on a normal connection) and the Nominatim address lookup.

## Things you must do / know
* **Fresh DB.** The schema changed in v2 — delete any old `twiggy.db` before running.
* **Simulated, not real:** payments, rider names/vehicles/phone numbers (masked, invented), the demo match fixture, and GPS movement of the rider (computed from time, not a real fleet).
* **Dataset.** The 120-restaurant / 3,000-dish dataset and the 40 sample intents were not in what I received, so `twiggy/seed.py` generates a deterministic stand-in of the same shape (6 cities, closed restaurants, tag-less allergen traps, 12 prompt-injected descriptions). To use the real files put `restaurants.json` and `dishes.json` in `data/` and delete `twiggy.db`; the loader maps common field names (`is_veg`, `spice_level`, `allergens` as list or `;`-string, `lat/lng` or `location{}`…) **but those names are my guesses — check them against your files.** Official intents need converting to the `evals/intents.json` schema.
* **Not deployed.** `Dockerfile` and `render.yaml` are included; I couldn't push to GitHub or host it from here. Create the public repo after the brief unlocks, deploy, and put the URL here.
* **Verified with** the official MCP Python client (Streamable HTTP) — not with Claude Desktop, Cursor or Inspector. SQLite + one process is fine for a demo; use Postgres/multiple workers for real load.
* Money model: item subtotal is compared to the budget (before coupons); coupon discount comes off the items, delivery is ₹30 under ₹400 (free above, or with a free-delivery coupon), 5% tax on the discounted items; the ₹2,000 re-confirmation uses the final total. For group orders the budget is the host's budget × people.


## Requirement coverage (honest status)

| Req | Status | Where |
|---|---|---|
| M1 auth + profile (diet, allergens, city, budget) | done, editable in the 👤 profile modal | `service.py`, `web/app.js` |
| M2 commerce API (filters, ETA = prep + travel, lifecycle, closed = no orders) | done | `service.py`, `app.py` |
| M3 MCP (Streamable HTTP `/mcp`, typed schemas, bearer auth, real client test) | done; 14 tools incl. the 8 required | `tools.py`, `tests/` |
| M4 Genie (multi-turn edits, one clarifying question, preview before "yes") | done | `agent.py` |
| M5 guardrails in code (allergen, diet, >₹2,000 re-ask, injected text ignored) | done, single rulebook in `service.py` | `service.py` |
| M6 evals (53 intents) | done, results in `evals/RESULTS.md` (synthetic data, offline brain) | `evals/` |
| G1 streaming + tool trace / G2 "your usual" chip + preferences / G3 order status pushed into the chat as it changes | done | `web/app.js` |
| Bonus: voice in + 🔊 read-aloud toggle, group link, time-of-day + weather suggestions (open-meteo, best effort), match-day deals, live cart strip in Genie, price filter, show-closed toggle | done (Hinglish: basic keywords only) | |

Simulated: payments, riders and rider GPS, the match-day fixture. Seed data is synthetic and city-flavoured (Hyderabad is biryani-heavy, Chennai/Bengaluru South Indian, Delhi North Indian + chaat, Mumbai street food). The DB re-seeds itself when `SEED_VERSION` changes.

## MCP Inspector
Transport **Streamable HTTP**, URL `http://localhost:8000/mcp`, Custom Header `Authorization: Bearer <token>`. If your client cannot set headers use `http://localhost:8000/mcp?token=<token>` (also accepted: `x-api-key`). Get a token with `POST /api/eval/token`. Missing/invalid token returns a plain 401 (no OAuth hints), so Inspector will not try dynamic client registration.

## Troubleshooting Genie
Genie calls tools through the in-process MCP server and silently falls back to the same tool registry if your `mcp` SDK version behaves differently (set `TWIGGY_AGENT_VIA_MCP=0` to force it). Errors are logged in the terminal and shown in the trace.
## Data and simulated features
- Restaurants and dishes: the official Twiggy Genie dataset (v1): 120 restaurants, 3,000 dishes, 6 cities. See data/OFFICIAL_DATASET.md.
- Simulated: payments, riders, rider movement and match-day offers.
- Allergy checks use the dataset tags plus name rules and Indian Food 101. Do not rely on them for a real allergy.
