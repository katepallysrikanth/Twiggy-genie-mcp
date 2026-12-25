"""Genie loop guard: a repeated search ends the turn and leaves a valid history."""
import asyncio
import json
from types import SimpleNamespace

from app import genie

TOOLS = ["search_restaurants", "get_menu", "add_to_cart", "view_cart",
         "preview_order", "place_order", "track_order", "cancel_order"]


class FakeMCP:
    def __init__(self):
        self.calls = []

    async def list_tools(self):
        return SimpleNamespace(tools=[SimpleNamespace(
            name=n, description=n, input_schema={"type": "object", "properties": {}}) for n in TOOLS])

    async def call_tool(self, name, args):
        self.calls.append(name)
        data = ({"restaurants": []} if name == "search_restaurants" else
                {"items": [], "total": 0, "over_budget": False,
                 "needs_extra_confirmation": False, "restaurant_id": None})
        return SimpleNamespace(is_error=False, structured_content=data, content=[])


def tool_call(name, args, n):
    return {"role": "assistant", "content": "", "tool_calls": [
        {"id": f"c{n}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


def run(monkeypatch, replies, diet="veg"):
    queue = iter(replies)

    async def fake_llm(messages, tools):
        yield "message", next(queue)

    monkeypatch.setattr(genie, "llm", fake_llm)
    mcp, state = FakeMCP(), {"history": []}
    user = SimpleNamespace(diet=diet, allergens=[], budget=500)

    async def collect():
        return [e async for e in genie.answer(mcp, user, state, "I want chicken")]

    return asyncio.run(collect()), mcp, state["history"]


def history_is_valid(history):
    """Every tool call in the history has its answer, or the next AI request would fail."""
    for i, message in enumerate(history):
        for call in message.get("tool_calls", []):
            answered = {m.get("tool_call_id") for m in history[i + 1:] if m["role"] == "tool"}
            if call["id"] not in answered:
                return False
    return True


def test_repeated_search_stops_and_asks_for_one_line(monkeypatch):
    replies = [tool_call("search_restaurants", {"query": "chicken"}, n) for n in range(6)]
    events, mcp, history = run(monkeypatch, replies)
    text = " ".join(e.get("text", "") for e in events if e["type"] == "text")
    assert "Please say it in one line" in text and "My Profile" in text
    assert mcp.calls.count("search_restaurants") == 1
    assert history_is_valid(history)


def test_argument_order_does_not_hide_a_repeat(monkeypatch):
    replies = [tool_call("search_restaurants", {"query": "chicken", "max_price": 300}, 1),
               tool_call("search_restaurants", {"max_price": 300, "query": "chicken"}, 2)]
    events, mcp, _ = run(monkeypatch, replies)
    assert mcp.calls.count("search_restaurants") == 1
    assert any("one line" in e.get("text", "") for e in events)


def test_different_searches_are_allowed(monkeypatch):
    replies = [tool_call("search_restaurants", {"query": "paneer"}, 1),
               tool_call("search_restaurants", {"query": "dosa"}, 2),
               {"role": "assistant", "content": "Nothing matched."}]
    events, mcp, _ = run(monkeypatch, replies)
    assert mcp.calls.count("search_restaurants") == 2
    assert not any("one line" in e.get("text", "") for e in events)


def test_repeating_view_cart_is_not_blocked(monkeypatch):
    replies = [tool_call("view_cart", {}, 1), tool_call("view_cart", {}, 2),
               {"role": "assistant", "content": "Your cart is empty."}]
    events, _, _ = run(monkeypatch, replies)
    assert not any("one line" in e.get("text", "") for e in events)
