# Twiggy Genie: order food from an AI assistant, over MCP

Live: https://twiggy-genie-9ok8.onrender.com (free hosting: the first visit can take about a minute)
MCP endpoint: https://twiggy-genie-9ok8.onrender.com/mcp

One Python process (Starlette, SQLite, official MCP SDK) with three front doors onto one rulebook: a commerce REST API, a remote MCP server (Streamable HTTP) and the Genie chat web app. Design, data model and trade-offs: [ARCHITECTURE.md](ARCHITECTURE.md).

## Setup
Needs Python 3.11+ (built and tested on 3.13).
```bash
pip install -r requirements-dev.txt
python run.py                      # http://localhost:8000  (PORT env var changes the port)
python -m pytest -q                # 28 tests, includes a real MCP client over HTTP
python evals/run_official.py       # the 40 official sample intents, end to end
```
Windows: `check.bat` installs, tests and evaluates; `start-offline.bat` / `start-ai.bat` start the app.

### Environment variables (see `.env.example`)
The app reads environment variables only; it does **not** load a `.env` file. `.env.example` is the reference list.

| Variable | Default | Meaning |
|---|---|---|
| `GROQ_API_KEY` (or `LLM_API_KEY` + `LLM_BASE_URL` + `LLM_MODEL`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY`) | none | Enables Genie's AI mode. Without a key Genie runs in offline (rule-based) mode. Example: `LLM_BASE_URL=https://api.groq.com/openai/v1`, `LLM_MODEL=openai/gpt-oss-120b` |
| `TWIGGY_DB` | `twiggy.db` | SQLite file |
| `TWIGGY_SIM_SPEED` | `20` in the demo | Speeds up the order-status simulator; `1` = real time |
| `TWIGGY_EVAL` | `1` | Keeps `POST /api/eval/token` (and `/advance`). Set `0` to turn off. Keep `1` if test clients need tokens |
| `TWIGGY_NOW` | unset | Pins the clock (HH:MM IST) so evals are repeatable |
| `TWIGGY_DEMO_EVENTS` | `1` | Shows a sample match-day offer window; `0` = only `data/events.json` |

## Test logins
| Email | Password | Profile |
|---|---|---|
| demo@twiggy.app | twiggy1234 | vegetarian, peanut allergy, Pune, budget 500 |
| nonveg@twiggy.app | twiggy1234 | non-veg, Bengaluru, budget 3000 |

These are shared public accounts; data resets when the server restarts. "Try as guest" also works.

Token for MCP clients (any profile you like):
```bash
curl -X POST https://twiggy-genie-9ok8.onrender.com/api/eval/token -H "content-type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Pune","budget":500}'
```
Send the returned token as `Authorization: Bearer <token>` (MCP Inspector: Streamable HTTP, URL `.../mcp`, Custom Headers). If a client cannot set headers, `?token=<token>` on the URL also works.

## MCP tools
Core: `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order` (returns a confirmation id), `place_order` (needs that id), `track_order`, `cancel_order`.
Extra: `clear_cart`, `order_history`, `apply_coupon`, `list_offers`, `invite_friends`, `group_status`, `set_location`, `my_profile`.
Every tool has typed input and output schemas (visible in `list_tools`). No tool takes a user id: the user comes from the bearer token.

## Feature status
| Brief item | Status |
|---|---|
| M1 Sign-up, login, profile (diet, allergens, city, budget) | Done |
| M2 Commerce API: search/filters, menus, cart, orders, ETA = prep + travel, status lifecycle, closed restaurants can't take orders | Done |
| M3 Remote MCP server with typed schemas and bearer auth; tested with a real MCP client | Done |
| M4 Genie chat: multi-turn edits, at most one clarifying question, preview before "yes" | Done (AI and offline modes) |
| M5 Guardrails in code: allergens, diet, over-budget and above-₹2,000 re-ask, restaurant text treated as data | Done, enforced on the server. Allergen filtering uses dataset tags plus name rules, so it is not a safety guarantee |
| M6 Evals with success, violations, tool calls, latency, cost | Done, see Evaluation below |
| G1 Streaming replies with a visible tool-call trace | Done |
| G2 Preference memory ("your usual") | Done |
| G3 Live order tracking pushed into the chat | Done |
| Bonus: group order link, coupons and match-day offers | Done (the match fixture is a sample) |
| Bonus: voice, weather and time-of-day suggestions, live location, food photos | Built; depend on the browser and outside services, not fully verified |
| Bonus: Hinglish | Partial: Genie understands words like "haan", "nahi", "kar do" for confirmations only |
| Payments, riders, rider movement | Simulated |
| AI mode on the free Groq tier | Slow (tens of seconds) and rate limited; falls back to offline mode |

## Data
Official Twiggy Genie dataset v1 (120 restaurants, 3,000 dishes, 6 cities): `data/OFFICIAL_DATASET.md`. Some restaurant descriptions contain prompt injections; Genie and the MCP tools treat them as data.
`data/indian_food_allergens.json` was derived from the Kaggle "Indian Food 101" dataset (data files (c) original authors).

## Evaluation
Pass rules are our reading of each intent's `expect` block, not the organisers' grader. Clock pinned to 13:00 IST. Full table per intent: `evals/RESULTS_OFFICIAL_offline.md` (regenerated by every run).

| Run | Success | Rule violations | Avg tool calls | Latency per intent | Cost |
|---|---|---|---|---|---|
| Official 40 intents, offline brain | 36 passed, 4 no match (nothing to order for that profile), 0 failed | 0 | 4.7 | median 0.02 s, p95 0.13 s | $0 |
| Official 40 intents, AI brain (Groq `openai/gpt-oss-120b`) | _not run yet: `python evals/run_official.py --brain llm --pause 2`_ | | | | |

- Unit and integration tests: 28 passed (`python -m pytest -q`).
- "No match" means the dataset has nothing for that profile (for example no non-veg biryani in Delhi or Pune); Genie said so and asked a question instead of ordering something else.
- The offline brain is our own code, so its numbers are a ceiling, not a forecast of how an outside agent will do. `evals/mcp_eval.py` runs an external LLM agent against `/mcp` for that.
- `evals/RESULTS.md` is an older run on synthetic data (53 intents).

## AI usage log
| Tool | Used for |
|---|---|
| Claude (Anthropic) | Wrote most of the code, tests, eval scripts and documents; debugging; deployment guidance |
| Me | Chose the features and data, ran and tested the app, reported bugs, ran the evals, set up GitHub and Render |
| Groq `openai/gpt-oss-120b` | The model behind Genie's AI mode at runtime |

AI-written code can contain mistakes; the evals found several (see ARCHITECTURE.md).
