# Twiggy Genie

AI food-ordering agent with a remote Streamable HTTP MCP server (`/mcp`), server-side safety guardrails and a code-enforced confirmation gate.

- **Live URL:** https://smart-ordering-mcp.onrender.com (free tier; the first request can take about a minute)
- **MCP endpoint:** https://smart-ordering-mcp.onrender.com/mcp
- **Design:** see `ARCHITECTURE.md`

## What it does
- **Auth and profiles:** signup/login with bcrypt passwords and SHA-256-hashed bearer tokens. Profile holds address, location, diet (veg, jain, eggetarian, nonveg), allergens and default budget. Carts and orders are scoped per user.
- **Commerce API:** search filters, menus, single-restaurant carts, ETA from prep time plus distance, and a time-based order lifecycle (PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED).
- **MCP server:** `mcp==2.4.1`, per-user bearer auth, typed input and output schemas for `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`.
- **Genie agent:** orders only through `/mcp`, streams tool calls, and hides `place_order` from the LLM until a preview has been shown and the user says yes (twice when over budget or above ₹2,000).
- **Guardrails in code:** allergen and diet checks, closed restaurants, budget and ₹2,000 acknowledgements. Restaurant descriptions are never sent to the LLM or returned by tools.

## Setup (local)
```bash
uv venv --python 3.12 .venv
uv pip install -e ".[dev]"
cp .env.example .env
# set LLM_BASE_URL, LLM_API_KEY, LLM_MODEL (and DATABASE_URL for Postgres)
python -m app.seed
uvicorn app.main:app --reload --port 8000
```

## Demo logins (seeded)
| Email | Password | Profile |
|---|---|---|
| `demo-veg@twiggy.local` | `twiggy-demo-password` | Bengaluru, veg, peanut allergy, ₹500 |
| `demo-nonveg@twiggy.local` | `twiggy-demo-password` | Mumbai, nonveg, ₹800 |

## Get a test token
```bash
curl -X POST https://smart-ordering-mcp.onrender.com/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

## Connect an MCP client
In MCP Inspector (`npx @modelcontextprotocol/inspector`) choose **Streamable HTTP**, enter the MCP endpoint, add the header `Authorization: Bearer <TOKEN>`, then Connect → List Tools. For Cursor:
```json
{"mcpServers":{"twiggy-genie":{"url":"https://smart-ordering-mcp.onrender.com/mcp","headers":{"Authorization":"Bearer <TOKEN>"}}}}
```

## Tests
```bash
pytest -v
python -m evals.run --base-url https://smart-ordering-mcp.onrender.com --delay 30
```

## Eval results
Model: `openai/gpt-oss-120b` (Groq free tier), run against the live URL.

| Metric | Intents 1-25 |
|---|---|
| Task success | 24/25 (96%) |
| Constraint violations reported | 0 |
| Average tool calls | 1.08 |
| Average latency | 8.8 s (slow cases likely include rate-limit waits) |
| Cost | $0 (free tier) |

Failed: intent #1. Intents were taken in order, in two batches (1-20 and 21-25). The first attempt from #21 onward failed, likely due to API limits, so 21-25 were rerun. Batch 1 figures come from terminal output because its saved report was overwritten. Intents 26-40 have no valid results.

## Feature status
| Feature | Status |
|---|---|
| Auth, profiles, eval token, user isolation | Built, tested locally |
| Commerce API and order lifecycle | Built; ordering and delivery status seen live |
| MCP server | Live check: 8 tools listed, fake confirmation id rejected |
| Genie agent | Live ordering works |
| Guardrails | Covered by local tests |
| Streaming chat with tool trace | Built; trace detail boxes can appear empty |
| Preference memory from past orders | Not built (profile settings only) |
| Live order tracking | Orders panel only, not pushed into chat |
| Bonus features | Not built |

## Known issues
- Chat depends on a free LLM quota and can fail or be slow when it is exhausted. The MCP server does not use the LLM.
- Some replies show raw Markdown symbols.

## AI usage log
- Claude: planning, dataset analysis, build prompt, debugging and deployment guidance.
- Antigravity: implementation, tests, web UI, eval script and documentation drafts.