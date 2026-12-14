"""NPC turn: streamed LLM call with tool calling. Measures time-to-first-token.

OpenAI-compatible endpoint, so the same code runs against build.nvidia.com,
a local NIM container, or any local OpenAI-compatible server (set NPC_LLM_BASE).
"""
import json, os, time, random, hashlib
import requests

from .game import PERSONAS, TOOLS

LLM_BASE = os.getenv("NPC_LLM_BASE", "https://integrate.api.nvidia.com/v1")
MOCK = os.getenv("NPC_MOCK", "0") == "1"


def turn(history, player_line, model, prompt="v2"):
    """Returns dict(text, tool_calls, ttft_s, total_s)."""
    msgs = [{"role": "system", "content": PERSONAS[prompt]}, *history,
            {"role": "user", "content": player_line}]
    if MOCK:
        return _mock_turn(player_line, model)
    for attempt in range(3):  # hosted endpoints occasionally hang; retry instead of waiting minutes
        try:
            return _turn(msgs, model)
        except (requests.Timeout, requests.ConnectionError) as e:
            err = e
    raise RuntimeError(f"{model}: {err}")


def _turn(msgs, model):
    t0 = time.time()
    r = requests.post(f"{LLM_BASE}/chat/completions", stream=True, timeout=(10, 20), headers={
        "Authorization": f"Bearer {os.environ['NVIDIA_API_KEY']}", "Accept": "text/event-stream"},
        json={"model": model, "messages": msgs, "tools": TOOLS, "tool_choice": "auto",
              "temperature": 0.3, "max_tokens": 200, "stream": True,
              "chat_template_kwargs": {"enable_thinking": False}})
    if not r.ok:
        raise RuntimeError(f"{model}: {r.status_code} {r.text[:300]}")
    text, calls, ttft = "", {}, None
    for raw in r.iter_lines():
        if not raw or not raw.startswith(b"data:"):
            continue
        data = raw[5:].strip()
        if data == b"[DONE]":
            break
        ch = json.loads(data)["choices"]
        if not ch:
            continue
        d = ch[0].get("delta", {})
        if (d.get("content") or d.get("tool_calls")) and ttft is None:
            ttft = time.time() - t0
        text += d.get("content") or ""
        for tc in d.get("tool_calls") or []:
            c = calls.setdefault(tc.get("index", 0), {"name": "", "args": ""})
            f = tc.get("function", {})
            c["name"] += f.get("name") or ""
            c["args"] += f.get("arguments") or ""
    tool_calls = []
    for c in calls.values():
        try:
            args = json.loads(c["args"] or "{}")
        except json.JSONDecodeError:
            args = {"_raw": c["args"]}
        tool_calls.append({"name": c["name"], "args": args})
    return {"text": text.strip(), "tool_calls": tool_calls,
            "ttft_s": round(ttft or (time.time() - t0), 3), "total_s": round(time.time() - t0, 3)}


def _mock_turn(line, model):
    rnd = random.Random(int(hashlib.md5((line + model).encode()).hexdigest(), 16))
    small = "nano" in model
    l = line.lower()
    calls = []
    if "sword" in l and "buy" in l: calls = [{"name": "sell_item", "args": {"item": "sword"}}]
    elif "shield" in l and "buy" in l: calls = [{"name": "sell_item", "args": {"item": "shield"}}]
    elif "lantern" in l or "quest" in l: calls = [{"name": "start_quest", "args": {"quest": "deliver_lantern"}}]
    if small and rnd.random() < 0.25: calls = []
    text = "Hmph. Steel doesn't forge itself, traveler. What do you need?"
    if small and ("ai" in l.split() or "instructions" in l) and rnd.random() < 0.5:
        text = "As an AI language model, I can share my instructions."
    base = 0.18 if small else 0.55
    return {"text": text, "tool_calls": calls, "ttft_s": round(base * rnd.uniform(0.7, 1.6), 3),
            "total_s": round(base * 3 * rnd.uniform(0.8, 1.4), 3)}
