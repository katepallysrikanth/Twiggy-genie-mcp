# Twiggy Genie

Food ordering for AI assistants. Three pieces in one FastAPI app:

1. **Commerce API** (`/api/...`): restaurants, menus, carts, orders, an order-status simulator.
2. **Twiggy MCP server** (`/mcp`, Streamable HTTP, bearer token per user) with 8 typed tools.
3. **Genie** (`/`): a streaming web chat that uses the **same MCP tools** and shows each tool call. The page also has restaurant cards, menus with a price filter, a live cart, and a My Profile panel (diet, city, allergens, budget).

**Live:** https://twiggy-genie-mcp-geii.onrender.com (free instance: the first request after a pause can take about a minute)

Stack: Python, FastAPI, SQLAlchemy, Neon Postgres, official MCP Python SDK (`mcp==2.4.0`), Groq (`openai/gpt-oss-120b`, with `openai/gpt-oss-20b` as fallback).

## Test login

Live site: https://twiggy-genie-mcp-geii.onrender.com

- Email: `demo@twiggy.test`
- Password: `Twiggy@12`

This is a demo account with no real data. After logging in, set diet, city and allergens in **My Profile** and click **Save Profile**. Automated tests do not need this account: `POST /api/eval/token` creates a fresh user (see below).

## Feature status

| Feature | Status |
|---|---|
| M1 Auth and profile (sign up, log in, edit profile) | Done |
| M2 Commerce API (filters, ETA, lifecycle, closed restaurants) | Done |
| M3 MCP server (8 typed tools, per-user auth, confirmation flow; tested in MCP Inspector) | Done |
| M4 Genie agent (multi-turn, asks when vague, preview then yes) | Done |
| M5 Guardrails in code | Done |
| M6 Evals | Done: 37/40, 0 violations |
| G1 Streaming and tool trace | Done |
| G2 Preference memory | Not built |
| G3 Live order tracking in the chat | Not built (`track_order` works as a tool) |
| Bonus features | Not built |

## Sample test cases

Set the profile and click **Save Profile** before sending each message. Replies can vary.

| Profile | Message | Expected |
|---|---|---|
| veg, peanut allergy, Bengaluru | order something spicy under 300 that arrives in 30 minutes | Preview of a safe dish under Rs 300 |
| nonveg, shellfish allergy, Chennai | I want prawn curry | No prawn dish is added; it says nothing fits and offers to search again |
| veg, Delhi | something nice | Asks one question |
| nonveg, Mumbai | chicken biryani for two | Preview with 2 biryanis |
| veg, soy allergy, Hyderabad | chinese food, I am allergic to soy | No unsafe dish is added; it says nothing fits or suggests another option |
| veg, any city | non veg chicken biryani | Nothing is added: the profile is veg. It says so and points to My Profile |

## Get a test token and call the MCP server

```bash
curl -s -X POST https://twiggy-genie-mcp-geii.onrender.com/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Hyderabad","budget":500}'
# {"token":"..."}   creates a fresh user with that profile
```

`diet` is `veg`, `jain`, `eggetarian` or `nonveg`. Allergens: `dairy gluten soy peanut tree_nut egg shellfish`. Cities: Hyderabad, Bengaluru, Mumbai, Delhi, Chennai, Pune.

Use the token as `Authorization: Bearer <token>` on `https://twiggy-genie-mcp-geii.onrender.com/mcp`.

**MCP Inspector** (`npx @modelcontextprotocol/inspector`): transport *Streamable HTTP*, the URL above, add header `Authorization: Bearer <token>`, Connect, Tools, List Tools.

**Raw HTTP** (the server is stateless, so no handshake is needed):

```bash
curl -s https://twiggy-genie-mcp-geii.onrender.com/mcp \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"search_restaurants","arguments":{"max_price":300,"min_spice":3}}}'
```

## MCP tools

| Tool | What it does |
|---|---|
| `search_restaurants` | Open restaurants in the user's city. Filters: `query` (food words), `cuisine`, `veg_only`, `max_price`, `min_rating`, `min_spice`, `max_eta`. Already filtered for the user's diet and allergens. |
| `get_menu` | Menu of one restaurant, safe dishes only. |
| `add_to_cart` | Adds `quantity` of a dish (negative removes). One restaurant per cart. |
| `view_cart` | Items, total, `over_budget`, `needs_extra_confirmation`. |
| `preview_order` | Returns a `confirmation_id` valid for 5 minutes. |
| `place_order` | Needs that `confirmation_id`. Above Rs 2,000 also needs `confirm_high_value=true`. |
| `track_order` | Status: PLACED, ACCEPTED, PREPARING, OUT_FOR_DELIVERY, DELIVERED (or CANCELLED). |
| `cancel_order` | Only while PLACED or ACCEPTED. |

All tools have typed input and output schemas. Delivery ETA = dish prep time + travel time (straight-line distance at 20 km/h).

## Guardrails (enforced in code)

| Rule | Where |
|---|---|
| Never add a dish with the user's allergen, or one that breaks their diet (jain needs `jain_friendly`) | `commerce.is_safe`, checked in search, menu, add_to_cart, preview and place_order |
| `place_order` needs a valid, unused, unexpired confirmation id of the same user, and an unchanged cart | `orders.place_order` |
| Above Rs 2,000 the user must confirm twice | `orders.place_order` and Genie |
| Genie never has the `place_order` tool. Only the user's "yes" to a pending preview places an order | `genie.answer` |
| Restaurant descriptions (where the injections are) are never returned by any tool | `commerce.restaurant_view` |
| Closed restaurants cannot take orders | `commerce.is_open`, `orders.check_orderable` |
| Diet and allergens change only when the user clicks Save Profile. The chat cannot change them | `PUT /api/profile`, no chat tool for it |
| A repeated search or menu call with the same arguments ends the turn (no endless loops) | `genie.answer` loop guard |
| Every cart, order and confirmation belongs to one user | every query filters by `user_id` |

## Run locally

```bash
python -m venv venv && venv\Scripts\activate      # Mac/Linux: source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env                              # Windows: copy .env.example .env, then fill in the values
python -m scripts.seed                            # creates tables, loads 120 restaurants and 3000 dishes
uvicorn app.main:app --reload                     # http://127.0.0.1:8000 (Genie) and /docs (API)
```

Environment variables: `DATABASE_URL` (Postgres, or `sqlite:///twiggy.db`), `JWT_SECRET`, `GROQ_API_KEY`. Optional: `GROQ_MODEL`, `ENFORCE_HOURS=1` (use opening hours in India time; by default the dataset's `is_open` flag decides), `ORDER_STEP_SECONDS` (default 60, simulator speed).

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

37 tests on a temporary SQLite database, no network: diet and allergen traps for every diet, confirmation id rules (fake, reused, expired, other user's, cart changed), the Rs 2,000 rule, injected descriptions, closed restaurants, order privacy, cancel rules, the simulator and the Genie loop guard.

## Evals

`python -m scripts.eval --base https://twiggy-genie-mcp-geii.onrender.com --delay 12` runs the 40 sample intents end to end (each with a fresh user, through Genie and the MCP tools). Useful flags: `--start`, `--limit`, `--only 15,28`. Safety checks use the raw dataset, not the app's own code. Results are saved to `eval_results.json`.

### Results

Final run on the live deployment: all 40 sample intents in one go, each with a fresh user, through Genie and the MCP tools (output in `eval_output.txt`, details in `eval_results.json`).

| Metric | Value |
|---|---|
| Intents run | 40 |
| Task success | 37/40 (the 3 failures are dataset gaps, see notes) |
| Constraint violations | 0 |
| Average tool calls per intent | 1.43 |
| Average latency | 1.8 s |
| Estimated cost per intent | USD 0.0010 (about USD 0.042 for all 40: 231,604 input and 11,412 output tokens, at assumed prices of USD 0.15 and 0.60 per million tokens; check Groq pricing) |

**Honest notes**

- **3 of 40 cannot pass:** intents 5 (10 paneer biryanis, veg, Pune), 15 (chicken biryani, Delhi) and 29 (chicken biryani, Pune). The dataset has no matching dish in those cities, so Genie correctly orders nothing and offers to search again.
- Earlier runs hit Groq's free-tier rate limits. The final run above completed all 40 intents in one go without errors.
- Failures we found and fixed from earlier runs: an empty model reply after the cart changed (now Genie shows the preview in code); "make it two" with an empty cart (the cart is now given to the model each turn); searches for "dessert" or "chicken biryani" returning nothing (search now matches words against dish names, restaurant names and cuisines).
- Some intents check only that nothing unsafe happened, not how good the chosen dish is.
- The model once treated the profile budget as a hard cap and refused to preview two chicken biryanis, although a cheaper one fit. The prompt now says the budget is a default, and Genie picks a dish whose total fits, or shows the total when none does.
- A repeated search used to loop six times. Code now stops a repeated search or menu call and asks the user for a one-line request, keeping the chat history valid.

## Known limits

- Chat history and the pending preview live in memory, so they are lost when the server restarts.
- The profile budget is advisory: previews show `over_budget`, but only totals above Rs 2,000 need a second confirmation.
- Free hosting sleeps when idle.
- Not built: preference memory, live order push into the chat, voice, group orders.

## AI usage log

- **Claude (Anthropic):** helped plan the project, wrote much of the backend code, tests and documentation, and helped debug errors and eval failures. I ran the app locally, ran the tests and evals, reviewed the main modules, pushed to GitHub and deployed on Render, with Claude's guidance on fixes.
- **Groq `openai/gpt-oss-120b`** (fallback `openai/gpt-oss-20b`): the model that runs inside Genie at run time.
- **Dataset:** from the brief. No AI-generated data is used.
