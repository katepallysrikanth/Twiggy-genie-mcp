# Architecture

```
 Browser (Genie page)            Any MCP client (Claude Desktop, Inspector, graders)
        |  SSE chat                          |  Streamable HTTP + bearer token
        v                                    v
 +--------------------------- FastAPI app (one service) ---------------------------+
 |  /api/chat  Genie agent --MCP over localhost--> /mcp  MCP server (8 tools)       |
 |  /api/...   REST commerce API (same rules)                                       |
 |                    \                       /                                     |
 |                     commerce.py + orders.py   <- all business rules live here    |
 +----------------------------------------|-----------------------------------------+
                                          v
                                   Neon Postgres
                         users, restaurants, dishes, cart_items,
                         confirmations, orders
```

## Principles

1. **One set of rules.** `commerce.py` (search, safety, ETA) and `orders.py` (cart, preview, place, cancel) are used by the REST API and the MCP tools. Genie goes through the MCP tools, so it has no private shortcut around them.
2. **The server is the guardrail, not the prompt.** The prompt only guides the model. If the model is wrong or tricked, the tools still refuse.
3. **Untrusted data never reaches the model.** Restaurant descriptions contain injected instructions, so no tool returns them.

## Data model

| Table | Notes |
|---|---|
| `users` | email, password hash (argon2), diet, allergens (JSON), city, address, lat/lng, budget |
| `restaurants`, `dishes` | loaded from the dataset by `scripts/seed.py` |
| `cart_items` | primary key (user_id, dish_id), so a cart is simply a user's rows |
| `confirmations` | random id, user, snapshot of the cart, total, expiry, `used` flag |
| `orders` | user, restaurant, items snapshot, total, status, created time |

Dates are stored with time zones.

## Auth

Signup and login return a signed JWT (30 days, HS256, secret from the environment). Every REST route and every `/mcp` request needs `Authorization: Bearer <token>`. A middleware answers 401 before the MCP server sees an unauthenticated request. The tools then resolve the user from the same token. `POST /api/eval/token` creates a fresh user from a profile and returns a token.

## Ordering flow and the confirmation id

1. `add_to_cart` validates every dish: user's city, diet, allergens, restaurant open, one restaurant per cart.
2. `preview_order` re-validates the whole cart, then stores a `confirmation` with a snapshot of the cart and a 5 minute expiry, and returns its random id.
3. `place_order(confirmation_id)` succeeds only if the id exists, belongs to the caller, is unused and unexpired, the cart still equals the snapshot, and (above Rs 2,000) the second confirmation flag is set. The `used` flag is flipped with a conditional UPDATE, so two simultaneous calls cannot create two orders. The order is created and the cart cleared in the same transaction.

**Why the id lives in code:** a model can be wrong or manipulated by text in its input. A server-issued, single-use, expiring id means "a preview of exactly this cart was produced for this user" is a fact the server checks, not something the model claims.

## Genie agent

- Streams from Groq (tool-calling model). Each tool call is sent to the page as it happens, giving a readable trace, and the cart panel refreshes after each one.
- **The model never gets `place_order`.** After `preview_order`, Genie writes the preview text itself, from the tool result, and stores the pending confirmation. If the next message is a plain "yes", code calls `place_order`. Any other message cancels the pending preview. Above Rs 2,000 code asks for a second "yes".
- If the model changes the cart but forgets to preview, code calls `preview_order` and shows it.
- **Ask or act:** the prompt tells the model to ask one question only when a request has no usable filter ("something nice") or edits an empty cart ("make it two"). The current cart is given to the model each turn. A meal, style, diet, price, time or cuisine is enough to search and act.
- Model fallback: on a rate limit (429) the next model in the list is tried. Only the model request is retried, never a tool call.

## Search and ETA

`search` filters by city, cuisine, price, rating, spice and ETA, matches each query word against dish names, restaurant names and cuisines, then drops closed restaurants and unsafe dishes. ETA = prep minutes + travel minutes (haversine distance at 20 km/h from the user's location; defaults to the middle of the city's restaurants).

## Order simulator

Status is computed from the order's age (one step per `ORDER_STEP_SECONDS`, default 60) whenever it is read, and saved. No background worker is needed, and it survives restarts.

## Trade-offs

- One service keeps deployment simple. The chat calls its own `/mcp` over localhost.
- Chat memory is in process: simple, but lost on restart and not shared between instances.
- Opening hours by clock are optional (`ENFORCE_HOURS=1`). By default the dataset's `is_open` flag decides, so tests at night do not see every restaurant closed.
- Budget is a warning, not a block.
