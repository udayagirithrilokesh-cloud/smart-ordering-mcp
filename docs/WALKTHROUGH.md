# Code Walkthrough — Twiggy Genie

Plain-English guide to every file in the repository, written for the live code walkthrough.

## File Map
- `app/main.py` — Builds the FastAPI app and mounts routes. Builds the MCP server first so its `session_manager.run()` can enter the FastAPI lifespan. Mounts `/` for the web UI, `/static` for assets, `/api/*` for REST/SSE, and mounts the authenticated MCP app at `/` **last** so `/mcp` serves with no trailing-slash redirect.
- `app/config.py` — Reads env vars via Pydantic Settings (`DATABASE_URL`, LLM config, `ALLOWED_HOSTS`/`ALLOWED_ORIGINS`, `ENFORCE_OPEN_HOURS`, `HIGH_VALUE_THRESHOLD`, ETA speed, TTLs). Auto-normalizes `postgres://` to `postgresql+psycopg://` and includes `RENDER_EXTERNAL_HOSTNAME` if running on Render.
- `app/db.py` — Creates the SQLAlchemy 2 engine (`pool_pre_ping=True`), enables SQLite foreign keys for local/test runs, and provides `session_scope()` so sync MCP tool threads always open a fresh DB session.
- `app/models.py` — ORM tables: `users`, `tokens` (SHA-256 hash only), `restaurants`, `dishes`, `carts`, `cart_items`, `confirmations`, `orders`, `chat_messages`, and `conversation_constraints`. Includes `ensure_utc()` because SQLite drops timezone info on read.
- `app/schemas.py` — Pydantic v2 schemas shared by REST and MCP. Notice `RestaurantSummary` and `MenuResult` intentionally omit `description` so prompt injections can never leave the database.
- `app/auth.py` — `bcrypt` password hashing, random `twg_...` token creation with SHA-256 hashing before storage, expiry validation, and FastAPI `get_current_user` dependency.
- `app/seed.py` — Idempotent loader reading `data/raw/restaurants.json` (120) and `data/raw/dishes.json` (3,000), plus 2 demo users. Safe to run repeatedly.
- `app/services/errors.py` — `ServiceError(code, message, http_status)` translated to `HTTPException` in REST and `ToolError(JSON)` in MCP.
- `app/services/eta.py` — Haversine distance and ETA (`ceil(max_prep + km / 25 km/h * 60)`), plus IST open-hours helper for the optional `ENFORCE_OPEN_HOURS` flag.
- `app/services/guardrails.py` — Single source of truth (`check_dish`). Normalizes synonyms (`groundnut→peanut`, `milk/lactose→dairy`, `wheat→gluten`, `nuts→peanut+tree_nut`, `prawn/crab→shellfish`), allows empty `allergens: []`, blocks missing/malformed `allergens`, blocks `egg` veg_type on egg allergy, blocks `fish` by dish name, and checks budget / `> ₹2,000` thresholds.
- `app/services/search.py` — Restaurant search and menu retrieval. Always filters dishes through `check_dish`, sorts open restaurants first, flags closed ones, and never returns `description`.
- `app/services/cart.py` — Single-restaurant cart logic, `mode="add"|"set"` (`0` removes), max quantity 50, city and open-status checks, and `check_dish` enforcement.
- `app/services/orders.py` — Order preview (creates 5-minute single-use `confirmation_id` bound to a SHA-256 hash of items, quantities, prices, restaurant, and address), atomic `place_order`, time-computed lifecycle status, tracking, and cancellation (allowed only in `PLACED`/`ACCEPTED`).
- `app/api/auth.py` — Signup, login, and profile GET/PUT.
- `app/api/eval.py` — `POST /api/eval/token` creating isolated users at the exact city-centre coordinates; unknown city/diet returns `422`.
- `app/api/commerce.py` — Thin REST wrappers over `app/services/*`.
- `app/api/chat.py` — `POST /api/chat` streaming SSE events over `fetch`, plus `/history` and `/reset`.
- `app/mcp_server.py` — `MCPServer` (SDK v2.4.1) exposing the 8 exact tools with typed Pydantic input and output schemas, wrapped in `BearerAuthMCPMiddleware` returning `401` on invalid/missing tokens and injecting `user_id` + `X-Twiggy-Conversation-Id` per request.
- `app/agent/constraints.py` — Regex-based deterministic extractor for diet, allergens, budget (ignoring durations like `"30 minutes"`), and ETA. Persists per conversation and only tightens, never loosens.
- `app/agent/gate.py` — Code gate deciding whether `place_order` is even exposed to the LLM this turn.
- `app/agent/prompt.py` — Concise system prompt framing tool output as untrusted data and forbidding unconfirmed success claims.
- `app/agent/loop.py` — Max-8-step agent loop calling `/mcp` via `httpx2`, retrying LLM rate limits/timeouts once, streaming tool traces, and forcing gate-owned `confirmation_id` and `acknowledge_*` flags.
- `app/static/{index.html,styles.css,app.js}` — Mobile-friendly web UI using `textContent` / DOM builders only (zero `innerHTML`).
- `evals/run.py` — Runs all 40 intents against any `--base-url`, checks violations in code, audits dataset feasibility, paces requests, and writes JSON + Markdown reports.

## Why `confirmation_id` is Enforced in Code (Not Just Prompt)
Prompts can be bypassed by prompt injection or LLM mistakes. In `app/services/orders.py`, `place_order` refuses to create an order unless:
1. `confirmation_id` belongs to the authenticated `user_id`, has `used_at IS NULL`, and has not expired (5 min TTL).
2. The live cart's SHA-256 snapshot hash (restaurant, sorted dish IDs, quantities, live prices, and user address) matches the preview snapshot.
3. Every item still passes `check_dish` (including conversation constraints) and the restaurant is still open.
4. High-value (`> ₹2,000`) and over-budget orders have their explicit `acknowledge_*` flags set.
5. An atomic `UPDATE ... WHERE used_at IS NULL` succeeds with `rowcount == 1`, stopping concurrent double-place races.

## How the Agent Decides to Ask vs Act
- **System prompt:** instructs Genie to ask ONE brief clarifying question (changing nothing) on ambiguous inputs (`"something nice"`, `"make it two"` with empty/unclear cart), and to act with stated assumptions when clear.
- **Code gate (`app/agent/gate.py`):** deterministically enforces confirmation:
  - No prior preview → `place_order` is **withheld** from the LLM.
  - `"yes but make it two"` → `is_plain_yes()` returns `False` → treated as an edit, `place_order` withheld.
  - Over budget or `> ₹2,000` → first plain `"yes"` flips `approved_once=True` and asks again directly from code; only the **second** plain `"yes"` exposes `place_order` and supplies the `acknowledge_*` flags.

## Real Eval / Test Finding & Change Made
- **Finding during dataset audit & Phase 3 local test:**
  1. In `data/raw/dishes.json`, all 93 `Fish Fry` dishes have `allergens: []` (there is no `fish` tag in the dataset) and `spice_level` starts at `0` (not `1` as `data/raw/README.md` states). Allowing empty `allergens: []` naively would have let a user with a fish allergy order `Fish Fry`. **Fix:** added a word-boundary name check (`\bfish\b`) in `app/services/guardrails.py` whenever `"fish"` is in excluded allergens, and verified it in `tests/test_phase2.py::test_allergen_synonyms_and_malformed_blocked`.
  2. When running `tests/test_phase3_mcp.py` behind an HTTP proxy environment, `httpx` / `httpx2` routed `127.0.0.1` loopback calls through the proxy and failed with `400 Direct IP access is not allowed`. **Fix:** passed `trust_env=False` on Genie's internal loopback `httpx2.AsyncClient` (`app/agent/loop.py`) and test clients so internal `/mcp` calls never hijack via environment proxies.
- Live eval finding: results from intent 21 onward failed in the first run, likely due to LLM API limits (not confirmed). Changes: eval results are now saved after each intent, and chat errors show the underlying type. Intents 21-25 passed on rerun. The cause of the intent 1 failure is not yet determined.
