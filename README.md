# Twiggy Genie: order food from an AI assistant, over MCP

Live: https://twiggy-genie-9ok8.onrender.com (free hosting: the first visit can take about a minute)
MCP endpoint: https://twiggy-genie-9ok8.onrender.com/mcp

One Python process (Starlette, SQLite, official MCP SDK): commerce API, a remote MCP server and the Genie chat web app. See ARCHITECTURE.md.

## Setup
```bash
pip install -r requirements-dev.txt
python run.py            # http://localhost:8000
python -m pytest -q
python evals/run_official.py
```
Without a key, Genie runs in offline (rule-based) mode. For AI mode set environment variables, as listed in `.env.example` (the file is a reference; the app does not load `.env`):
`LLM_API_KEY`, `LLM_BASE_URL=https://api.groq.com/openai/v1`, `LLM_MODEL=openai/gpt-oss-120b`, or just `GROQ_API_KEY`.

## Test logins
| Email | Password | Profile |
|---|---|---|
| demo@twiggy.app | twiggy1234 | vegetarian, peanut allergy, Pune, budget 500 |
| nonveg@twiggy.app | twiggy1234 | non-veg, Bengaluru, budget 3000 |

These are shared public accounts; data resets when the server restarts. "Try as guest" also works.

Test token for MCP clients:
```bash
curl -X POST https://twiggy-genie-9ok8.onrender.com/api/eval/token -H "content-type: application/json" -d '{"diet":"veg","allergens":["peanut"],"city":"Pune","budget":500}'
```
Send it as `Authorization: Bearer <token>`.

## MCP tools
Core: `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`.
Extra: `clear_cart`, `order_history`, `apply_coupon`, `list_offers`, `invite_friends`, `group_status`, `set_location`, `my_profile`.

## Feature status
| Feature | Status |
|---|---|
| Sign-up, profile (diet, allergens, city, budget) | Done |
| Search, filters (veg + non-veg, veg only, non-veg only), menus, cart | Done |
| MCP server with bearer auth | Done |
| Genie chat, AI and offline modes, visible tool calls | Done |
| Confirmation before ordering, budget and above-2000 checks | Done, enforced on the server |
| Allergy filtering | Dataset tags and name rules. Not a safety guarantee |
| Group order link, coupons, order history | Done |
| Payments, riders, rider movement, match-day offers | Simulated |
| Voice, weather suggestions, live location, food photos | Built; depend on the browser and outside services, not fully verified |
| AI mode on the free Groq tier | Slow (tens of seconds) and rate limited; falls back to offline mode |

## Data
Official Twiggy Genie dataset v1 (120 restaurants, 3,000 dishes, 6 cities): data/OFFICIAL_DATASET.md.
`data/indian_food_allergens.json` was derived from the Kaggle "Indian Food 101" dataset (data files (c) original authors).

## Evaluation
- Unit and integration tests: 28 passed.
- Official sample intents, offline mode: 35 passed, 2 had nothing to order, 3 marked failed (biryani requests where Genie reported no matching dish), of 40. The pass rules are ours, not the organisers' grader.
- `evals/RESULTS.md` is an older run on synthetic data.

## AI usage log
| Tool | Used for |
|---|---|
| Claude (Anthropic) | Wrote most of the code, tests, eval scripts and documents; debugging; deployment guidance |
| Me | Chose features and data, ran and tested the app, reported bugs, set up GitHub and Render |
| Groq `openai/gpt-oss-120b` | The model behind Genie's AI mode |
