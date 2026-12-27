# Twiggy Genie

AI food-ordering concierge with a remote Streamable HTTP MCP server (`/mcp`), hard server-side safety guardrails, and a code-enforced confirmation gate.

> **Live URL:** _TODO: add deployed Render URL after pushing to GitHub and connecting Neon + LLM env vars._

## What it does
- **Auth & profiles (M1):** signup/login with `bcrypt` passwords and SHA-256-hashed opaque bearer tokens (`>= 7` day TTL). Profile stores delivery address, city, lat/lng, diet (`veg`, `jain`, `eggetarian`, `nonveg`), allergens, and default budget. Carts, confirmations, and orders are strictly scoped per user.
- **Commerce API (M2):** search with filters (query, city, cuisine, veg/jain, max price, min rating, max ETA, spice 0–5, excluded allergens, open only), menus, single-restaurant carts (`replace_cart`, `mode=add|set`, qty cap 50), and time-computed order lifecycle (`PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`, `CANCELLED` allowed only in `PLACED`/`ACCEPTED`).
- **Remote MCP server (M3):** Streamable HTTP at `/mcp` built on official `mcp==2.4.1` (`MCPServer`), per-user bearer auth ASGI middleware (`401` on bad/missing token), DNS rebinding protection (`TransportSecuritySettings`), and typed Pydantic input AND output schemas for all 8 exact tools:
  `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`.
- **Genie agent (M4):** orders **exclusively** through `/mcp` (`httpx2` client), streams SSE events with visible tool traces to the web app, extracts tightening constraints (`app/agent/constraints.py`), and enforces a **code gate** (`app/agent/gate.py`) that hides `place_order` from the LLM until a preview was shown in an earlier turn, the cart is unchanged, and the user replies with a plain `"yes"` (twice for over-budget or `> ₹2,000`).
- **Hard guardrails (M5):** single `check_dish` function used across search, menu, cart, preview, and place. Blocks allergens (with synonym normalization and fish-by-name), enforces diet rules, requires explicit ack above ₹2,000 and above budget, and **never returns `restaurant.description`** to any tool or LLM (neutralizing all 8 injected restaurants).
- **Eval harness (M6):** `python -m evals.run --base-url URL` runs all 40 intents in `data/raw/intents.json` end-to-end with a fresh eval user per intent and checks violations strictly in code.

## Setup (local)
```bash
uv venv --python 3.12 .venv
uv pip install -e ".[dev]"
cp .env.example .env
# Edit .env: set LLM_BASE_URL, LLM_API_KEY, LLM_MODEL (optional DATABASE_URL for Neon Postgres)
python -m app.seed
uvicorn app.main:app --reload --port 8000
```
Open `http://127.0.0.1:8000`. Health check: `GET /health`.

## Demo test logins (seeded automatically)
| Email | Password | Profile |
|---|---|---|
| `demo-veg@twiggy.local` | `twiggy-demo-password` | Bengaluru, `veg`, allergen `peanut`, budget ₹500 |
| `demo-nonveg@twiggy.local` | `twiggy-demo-password` | Mumbai, `nonveg`, no allergies, budget ₹800 |

## Get an eval token for `/mcp`
```bash
curl -X POST http://127.0.0.1:8000/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```
Returns `{"token":"twg_...","user_id":"...","expires_at":"..."}` usable as `Authorization: Bearer <token>` at `/mcp` and all `/api/*` endpoints.

## Connect MCP clients (Inspector / Cursor / Claude Desktop)
- **URL:** `https://<YOUR_RENDER_HOST>/mcp` (or `http://127.0.0.1:8000/mcp` locally)
- **Transport:** Streamable HTTP
- **Header:** `Authorization: Bearer <TOKEN_FROM_EVAL_OR_LOGIN>`

Example Cursor / MCP JSON config:
```json
{
  "mcpServers": {
    "twiggy-genie": {
      "url": "https://<YOUR_RENDER_HOST>/mcp",
      "headers": {
        "Authorization": "Bearer <YOUR_TOKEN>"
      }
    }
  }
}
```
MCP Inspector: choose **Streamable HTTP**, paste the `/mcp` URL, add header `Authorization: Bearer <YOUR_TOKEN>`, click **Connect** → **List Tools** (8 tools).

## Tests & Evals
```bash
# Run full unit + real MCP client + mock-LLM loop tests
pytest -v

# Audit dataset feasibility (no LLM required)
python -m evals.run --check-dataset

# Run all 40 intents against a live server with LLM_API_KEY configured
python -m evals.run --base-url https://<YOUR_RENDER_HOST> --delay 1.5
```

### Eval Results Status
- **Dataset feasibility audit (verified):** 40 intents total — **23 feasible**, **17 infeasible** (e.g. Pune/Delhi have 0 biryani; Hyderabad has 0 Chinese and every Chinese dish contains soy; `Spice House 7` does not exist; Mumbai/Hyderabad have 0 desserts ≤ ₹150; prawn curry / egg fried rice conflict with user allergies).
- **Live LLM eval run:** _PENDING — run `python -m evals.run --base-url <LIVE_URL>` once `LLM_API_KEY` and Render deployment are active, then paste the generated `evals/results/eval_report.md` summary here._

## Honest Feature Status
| Feature | Status |
|---|---|
| M1 Auth, profiles, eval token, user isolation | Built & tested locally (SQLite) |
| M2 Commerce API, filters, ETA, cart, lifecycle, closed-restaurant block | Built & tested locally |
| M3 Remote MCP `/mcp` (8 tools, typed I/O schemas, bearer auth, DNS protection) | Built & tested with real `mcp==2.4.1` + `httpx2` HTTP client |
| M4 Genie agent loop over `/mcp` + code gate + constraints | Built & tested with mock LLM over live `/mcp` |
| M5 Guardrails in code (allergens, diet, >₹2,000, budget, injection defense) | Built & tested locally |
| M6 Eval runner (40 intents, code checks, JSON/MD reports) | Built & feasibility-audited; live LLM run pending credentials |
| G1 SSE streaming chat UI with tool trace | Built (`textContent` only, no `innerHTML`) |
| G2 Preference memory (cross-session) | Profile-level persistence only (diet/allergens/budget/address) |
| G3 Live order tracking | Built via 6s polling of time-computed status |
| Live Render + Neon Postgres deployment | `Dockerfile` & `render.yaml` ready; push/deploy pending user credentials |

## AI Usage Log
- Built with Antigravity AI coding assistant: dataset inspection, FastAPI/SQLAlchemy/MCP v2 implementation, pytest suite, static UI, eval harness, and documentation drafts. All code was verified locally via pytest, `app.seed`, real Streamable HTTP MCP client tests, and `evals.run --check-dataset`. No fabricated eval results or hardcoded sample-intent answers were used.

## Keeping the Live Demo Up (until 31 Jan)
1. Set an uptime monitor (e.g. UptimeRobot) to ping `https://<YOUR_RENDER_HOST>/health` every 10 minutes so Render free tier stays warm.
2. Keep the Neon Postgres database active and verify `DATABASE_URL`, `LLM_BASE_URL`, `LLM_API_KEY`, and `LLM_MODEL` remain valid in Render Environment settings.
