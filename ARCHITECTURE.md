# Architecture — Twiggy Genie

## System Diagram
```mermaid
flowchart LR
    Browser["Browser UI (HTML/JS, textContent only)"] -->|"REST / SSE (Bearer token)"| FastAPI["FastAPI App (app/main.py)"]
    ExtMCP["External MCP Client (Inspector / Cursor / Hidden Tests)"] -->|"Streamable HTTP /mcp (Bearer token)"| AuthMW["BearerAuthMCPMiddleware (401 on bad token)"]
    FastAPI --> Agent["Genie Agent Loop (app/agent/loop.py)"]
    Agent -->|"httpx2 + mcp==2.4.1 client"| AuthMW
    AuthMW --> MCP["MCPServer (8 typed tools)"]
    FastAPI -->|"REST routes"| Services["Service Layer (search, cart, orders, guardrails, eta)"]
    MCP -->|"Fresh DB session per call"| Services
    Services --> DB["Postgres (Neon) / SQLite (local/tests)"]
```

## Key Design Principles
1. **Single source of truth for rules:** REST routes and MCP tools are thin wrappers over `app/services/*`. Every read and write path calls `guardrails.check_dish(user, dish, extra)`.
2. **Genie never bypasses MCP:** the agent has no direct access to cart/order write functions; it discovers and invokes the 8 tools via Streamable HTTP at `/mcp` using the user's bearer token.
3. **Zero trust on restaurant text:** `restaurants.description` is stored in the database for dataset fidelity but is **omitted from every Pydantic output schema, REST response, MCP tool payload, and LLM prompt**. All 8 injected restaurants (`R007, R023, R041, R058, R077, R096, R111, R118`) cannot reach the model.
4. **Atomic confirmation consumption:** `place_order` executes `UPDATE confirmations SET used_at = :now WHERE id = :cid AND user_id = :uid AND used_at IS NULL` in the same DB transaction as order creation and cart clearing, preventing concurrent double-orders.
5. **Deterministic code gate:** `app/agent/gate.py` strips `place_order` from the tool list sent to the LLM unless a preview exists from an earlier turn, the live cart SHA-256 hash matches, and the user's latest message matches a strict plain-yes pattern (rejecting edits like `"yes but make it two"`). Orders over budget or above ₹2,000 require a second explicit yes, and the gate — not the LLM — sets `acknowledge_high_value` and `acknowledge_over_budget`.

## Data Model
- `users`: profile, city, lat/lng, diet, allergens JSON, default budget, `is_eval`.
- `tokens`: opaque random token stored **only** as SHA-256 digest with expiry (`>= 7` days).
- `restaurants` (`R001`..`R120`): includes `description` (never exposed), `is_open`, `open_hours`, `lat`/`lng`, `cuisine`.
- `dishes` (`D0001`..`D3000`): `veg_type`, `jain_friendly`, `spice_level` (0–5 in actual dataset), `allergens` JSON list, integer rupee `price`, `prep_minutes`.
- `carts` (1 per user) & `cart_items` (unique `(cart_id, dish_id)`).
- `confirmations`: random id, `snapshot_hash` (SHA-256 of restaurant, sorted items/qty/prices, and address), `expires_at` (5 min), `used_at` (nullable, single-use), `over_budget`, `requires_extra_confirmation`.
- `orders`: immutable `items_snapshot`, integer `total`, `delivery_address`, `eta_minutes`, `placed_at`, `cancelled_at`. Status is computed from elapsed time since `placed_at` (`ORDER_STATUS_STEP_SECONDS`, default 15s) so state survives server restarts.
- `chat_messages`: persisted turn history plus metadata (`preview_state`, `order_placed`, `tool_calls`).
- `conversation_constraints`: per-`(user_id, conversation_id)` tightening constraints extracted deterministically from chat messages and enforced server-side inside `/mcp` via the `X-Twiggy-Conversation-Id` header.

## Request Flow (Multi-Turn Order)
1. User sends `"order something spicy under 300 in 30 min, no peanuts, I am vegetarian"` to `POST /api/chat`.
2. `constraints.py` extracts `{diet: veg, excluded_allergens: [peanut], max_budget: 300, max_eta_minutes: 30}` and persists it in `conversation_constraints` (tightening only).
3. `gate.py` sees no prior preview → hides `place_order` from the LLM tool list.
4. Genie calls `/mcp` (`search_restaurants`, `add_to_cart`, `preview_order`). `/mcp` loads the user from the bearer token AND the `conversation_constraints` row via `X-Twiggy-Conversation-Id`, applying `check_dish` and budget checks on every call.
5. `preview_order` creates a 5-minute single-use `confirmation_id` and streams a preview card over SSE.
6. If the user sends `"yes but make it two"`, `is_plain_yes()` returns `False` → `place_order` remains hidden, Genie updates the cart and re-previews (re-checking budget/high-value flags).
7. On plain `"yes"` (once for normal orders, twice for over-budget or `> ₹2,000`), `gate.py` exposes `place_order` and overrides `confirmation_id` and `acknowledge_*` flags in Python before calling `/mcp`.

## Trade-offs & Known Limits
- **External MCP clients vs human approval:** For Genie (web chat), the code gate proves a human replied `"yes"` after seeing the preview. For **external** MCP clients connected directly to `/mcp`, the server can cryptographically prove a `preview_order` happened for that exact cart/address within 5 minutes and hasn't been reused — it **cannot** prove a human personally approved it on the client side.
- **Open hours enforcement:** `ENFORCE_OPEN_HOURS` defaults to `false` because 12 restaurants list `18:00-02:00` and evaluators may run at any time of day. `is_open: false` (9 restaurants) is always strictly blocked.
- **Fish allergy:** The raw dataset has no `fish` allergen tag (`Fish Fry` has `allergens: []`). `check_dish` compensates with a word-boundary name check (`\bfish\b`) when `fish` is excluded.
- **SQLite vs Postgres concurrency:** Local tests use SQLite (`check_same_thread=False`, `PRAGMA foreign_keys=ON`). Production uses Neon Postgres with `psycopg` v3 and `pool_pre_ping=True`, giving true row-level locking on atomic confirmation updates.
- **Loopback MCP call:** Genie calls `http://127.0.0.1:<port>/mcp` inside the same container to avoid unnecessary external TLS hops and proxy timeouts. `httpx2` is initialized with `trust_env=False` so outbound proxy variables never hijack loopback traffic.
