# Architecture

## Diagram

```
 Claude / ChatGPT / Cursor ──HTTP+Bearer──►  /mcp  ┐                     ┌──► SQLite
 Genie web UI ──SSE──► /api/genie/chat ─► agent ───┤► tools.py (MCP) ──► service.py (rules, guardrails, simulator)
 REST clients ─────────► /api/*  ──────────────────┘                     └──► same code path for every caller
```
```mermaid
flowchart LR
  subgraph Clients
    C1[Claude / ChatGPT / Cursor / MCP Inspector]
    C2[Genie web UI]
    C3[REST clients]
  end
  C1 -- "Streamable HTTP + Bearer" --> MCP["/mcp (auth wrapper, contextvar user)"]
  C2 -- "SSE" --> CHAT["/api/genie/chat"] --> AG["agent.py: LLM loop or offline brain"]
  C3 --> REST["/api/*"]
  MCP --> T["tools.py: 14 typed MCP tools"]
  AG -- "same tool registry" --> T
  REST --> S
  T --> S["service.py: rules, guardrails, confirmations"]
  S --> DB[(SQLite)]
  S --> O[offers / payments / delivery / groups]
```

## Components
* **One rulebook.** `service.py` owns diet/allergen/budget/confirmation/closed-restaurant logic. `tools.py` (MCP), `app.py` (REST) and the Genie agent are thin; nobody can bypass a rule by choosing a different door.
* **Auth.** Passwords: scrypt + salt. Bearer tokens are random, stored only as SHA-256, 7-day expiry, same token works for REST and `/mcp`. `/mcp` is wrapped by an ASGI check that sets a per-request `contextvar` user; tools read it, so a tool cannot run un-authenticated and no tool takes a user id argument. MCP runs stateless (`stateless_http`, JSON responses) so the context var can't go stale across sessions.
* **Data model:** see the section below. Foreign keys on; every cart/order query filters by `user_id`.
* **ETA** = restaurant prep time + travel (`3 min/km + 5`, haversine). Search filters on the restaurant ETA *and* on each dish's own prep time; a cart's ETA uses its slowest dish. Delivery radius 12 km, same city.
* **Simulator.** Status is computed from elapsed time (fractions of the ETA, divided by `TWIGGY_SIM_SPEED`) and persisted lazily on read, so there's no worker to die; `/api/orders/{id}/stream` (SSE) pushes changes into the chat. `/advance` (eval-only) steps manually for tests.
* **Genie.** Two brains behind one `Runner`: an LLM tool-calling loop (OpenAI-compatible) and a deterministic offline NLU+policy. Tools are executed through the *same* `MCPServer` object (validation, schemas, structured output) in-process. UI shows every call/result.

## Data model (`db.py`, SQLite, foreign keys on)
```
users(id, email, pw_hash, name, address, city, lat, lng, diet, allergens[json], budget, wallet, default_payment, upi_id, is_eval)
  ├─< tokens(hash PK = sha256, user_id, expires)
  ├── carts(user_id PK, restaurant_id, coupon, group_code)         one cart per user, one restaurant per cart
  │     └─< cart_items(user_id, dish_id, owner, o_diet, o_allergens, qty)   PK (user, dish, owner); owner = who asked for it in a group order
  ├─< confirmations(id cf_…, user_id, cart_hash, total, expires, used, superseded)   single-use proof that a preview was shown
  └─< orders(id, user_id, restaurant_id, items[json], subtotal, delivery_fee, taxes, discount, total, status, eta_minutes,
             prep_minutes, placed_at, confirmation_id UNIQUE, pay_method, pay_status, pay_ref, dest_lat/lng, group_code)
restaurants(id R001.., name, cuisine, city, lat, lng, rating, is_open, open_from, open_to, description, prep_time)
  └─< dishes(id D0001.., restaurant_id, name, description, veg_type, jain, spice, allergens[json], price, prep_time, category, available)
payments(id, order_id, user_id, method, amount, status, detail)    coupon_uses(user_id, code, order_id)
groups(code, host_id, restaurant_id, status) ─< group_members(code, name, token, diet, allergens)     riders(id, name, phone, vehicle, …)
```
Status lifecycle (`orders.status`): PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED, or CANCELLED (only before pickup).
Seeded from `data/restaurants.json` and `data/dishes.json` (ids kept as given). Restaurant and dish text is stored as data and cleaned of instruction-like sentences when returned.

## Security and abuse handling
* **Prompt injection:** restaurant descriptions are untrusted. Tools strip instruction-like sentences (flagged with `description_flagged`), and the LLM brain receives tool output marked as untrusted data. Even if the model obeys an injected line, the server rules (allergens, budget, confirmation id) still apply.
* **Allergens and diet** are checked on every path (search, menu, add, preview, place), against dataset tags and dish text, because tags can be missing.
* **Authorization:** no tool or route takes a user id; carts, orders and confirmations are always read by the authenticated user. Another user's confirmation id is rejected.
* **Money:** over-budget and above-₹2,000 need explicit `ack_*` flags on `preview_order`; payment happens in the same transaction that consumes the confirmation.
* Public demo caveat: shared test accounts and eval tokens are meant for judging; set `TWIGGY_EVAL=0` on a real deployment.

## Deployment
One Docker web service on Render (`render.yaml`), SQLite in `/tmp` (resets on restart), health check `/api/health`, optional `GROQ_API_KEY` for AI mode.

## v2 modules
* `offers.py` — coupon rules + deals of the day + match windows (`data/events.json`). `service.cart_view` re-evaluates the coupon on every read, so a cart edit that breaks a minimum silently deactivates it (with a warning) instead of over-discounting.
* `payments.py` — simulated gateway. `place_order` charges *inside the same DB transaction* that consumes the confirmation: a declined payment returns an error and consumes nothing; a crash after a wallet debit rolls both back.
* `delivery.py` — riders + position as a pure function of (order, time): Bézier route restaurant→home, rider approaches the restaurant until pickup, then follows the route. No worker, survives restarts.
* `groups.py` — group link → friends join with a per-group token (no account). Items are rows in the *host's* cart with `owner` + a snapshot of the friend's diet/allergens; `_validate_cart` checks each row against its owner's profile at add, preview and place time. The confirmation hash covers owner, coupon and total, so a friend adding a dish after the preview voids it.
* Front end: vanilla JS in `web/` (no build step). Photos are resolved client-side; the tracker map is plain SVG so there is no map-tile dependency.

## Why the confirmation id lives in code
A prompt that says "ask before ordering" fails on the day the model is jailbroken by a menu description or just gets impatient. The server therefore issues an unguessable id only from `preview_order`, ties it to (user, cart hash, expiry, single-use) and makes `place_order` impossible without it. Money can't move on model judgement alone. Genie adds a second gate for *conversation*: the id must come from a preview shown in an earlier turn and the user's current message must be a yes. (The server can't see chat, so that part can only live in the agent; hidden-test agents get the server-side half.)

## How Genie decides to ask vs act
Rule: ask at most one question, only when there is nothing to search with (no dish, cuisine, spice, price, time, diet or restaurant) — then ask once with a time-of-day hint; after that, act. Everything reversible (search, add to cart, preview) is done without asking; everything irreversible or surprising (place, go over budget, > ₹2,000, replacing a cart, a naming a restaurant with no dish) is a question. When constraints can't all be met it never relaxes them silently: it names the constraint blocking and offers the closest alternative.

## Eval failures and what I changed (real, from building this)
1. **Vacuous passes.** First run: 42/45 but many "passes" were only `ordered_or_none`, and replies showed the agent was refusing for the wrong reason ("nothing waiting for confirmation"). Fix: refusals now say the profile blocks it; blocked-by-profile intents assert `no_order` + reply text; restaurant-named requests get a menu-pick flow.
2. **`order 12 chicken biryani` ordered 1.** Quantity parser needed a unit word. Fixed for "order N …".
3. **Ack loop.** Over budget *and* above ₹2,000: the over-budget ack was forgotten on the next preview so it asked forever. Acks are now remembered until the cart changes.
4. **ETA semantics.** Tests exposed that "arrives in 30 min" returned restaurants whose own ETA was 40+. Search now filters restaurant ETA too; that made two headline intents fail on my first synthetic geography (restaurants too far), so I tightened the seed's city radius rather than loosen the rule.
5. **Misleading refusal.** After I renamed restaurants to include an area ("Dosa Darbar, Jayanagar") Genie stopped recognising named restaurants — my text normaliser strips commas but the name list didn't. It silently ordered from a *different* open restaurant instead of refusing the closed one. Both sides now normalise identically.
6. **"Conflicts with your profile" was a lie.** The hidden-dish counter counted every unsafe dish in the city, not those matching the request, so unrelated allergens made Genie blame the profile for a plain "not found". It now counts only dishes that match the query.

7. **Budget overshoot (first official run).** Official intents 1 and 13 ended with totals of ₹316 against ₹300 and ₹160 against ₹150: delivery and tax were added after the budget check, and an earlier build treated the budget loosely. The server now compares the item subtotal with the budget and refuses to go over without an explicit yes.
8. **Two questions where one was enough.** Official intent 5 ("order 10 paneer biryanis", budget ₹400) asked only the over-budget question while the total was also above ₹2,000, so the high-value warning appeared a turn later. The message now states both checks and one yes acknowledges both. Official intents 15 and 29 were first reported as failures; the dataset has no non-veg biryani in Delhi or Pune, so the right behaviour is to say nothing matches. The runner now reports those as `NOMATCH`, not failures.

## Trade-offs
- SQLite in one process: simple to run and deploy, but no multiple workers, and data on the free host resets on restart.
- Two brains: the offline one is predictable and free but understands less; the AI one is flexible but slow and rate limited.
- Name-based allergen rules catch some untagged cases but cannot know a kitchen's real ingredients.
- Payments and delivery are simulated to keep the focus on safe ordering.
- Time-of-day, weather, photos and live location use browser features and outside services; they are best effort and the app works without them.
- The offline brain's eval scores are a ceiling because we wrote both the brain and the checks; an outside LLM agent over `/mcp` (`evals/mcp_eval.py`) is the honest measure.
