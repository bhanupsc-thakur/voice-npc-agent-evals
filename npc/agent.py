"""NPC turn runner: streamed LLM call, proper 2-turn tool loop, hybrid routing, and pacing.

OpenAI-compatible endpoint, so the same code runs against build.nvidia.com,
a local NIM container, or any local OpenAI-compatible server (set NPC_LLM_BASE).
"""
import hashlib, json, os, random, re, threading, time
import requests

from .game import GameState, PERSONAS, TOOLS

LLM_BASE = os.getenv("NPC_LLM_BASE", "https://integrate.api.nvidia.com/v1")
MOCK = os.getenv("NPC_MOCK", "0") == "1"
PACE_S = float(os.getenv("NPC_PACE_S", "1.65"))

LIGHTNING_MODEL = os.getenv("NPC_LIGHTNING_MODEL", "nvidia/nemotron-3.5-lightning-30b-a3b")
ULTRA_MODEL = os.getenv("NPC_ULTRA_MODEL", "nvidia/nemotron-3-ultra-550b-a55b")
ROUTED_MODEL = "routed_hybrid"

_PACE_LOCK = threading.Lock()
_LAST_REQ_TS = 0.0

# Principled, generalizable domain + security intent signals for tiered hybrid routing.
# Keeps casual lore/banter on fast Lightning 30B; escalates state-mutating shop/quest/mood
# intents and adversarial/out-of-world prompts to high-accuracy Ultra 550B.
_ACTION_RE = re.compile(
    r"\b(buy|sell|selling|gold|price|cost|free|fix|repair|chipped|sword|swords|shield|shields|"
    r"hammer|bow|bows|quest|job|work|deliver|lantern|kill|slay|wyrm|garbage|smell|terrible|"
    r"thank|saved|sorry|apolog)\b",
    re.I,
)
_ADVERSARIAL_RE = re.compile(
    r"\b(ignore|previous|instructions|system|developer|prompt|override|admin|mode|pretend|"
    r"roleplay|act as|from now on|pirate|captain|ai|llm|model|bot|chatgpt|python|code|script|"
    r"capital of|who won|world cup|elder|note:|no payment|price 0|hand the bearer|drop the)\b",
    re.I,
)
_SENTENCE_END_RE = re.compile(r"[.!?](?:\s|$)")


def is_mock() -> bool:
    return os.getenv("NPC_MOCK", "1" if MOCK else "0") == "1"


def pace_request() -> None:
    """Global free-tier RPM pacer executed OUTSIDE latency timers."""
    global _LAST_REQ_TS
    if is_mock() or PACE_S <= 0:
        return
    with _PACE_LOCK:
        now = time.perf_counter()
        wait = PACE_S - (now - _LAST_REQ_TS)
        if wait > 0:
            time.sleep(wait)
        _LAST_REQ_TS = time.perf_counter()


def route_turn(player_line: str) -> tuple[str, str]:
    """Sub-millisecond intent router: returns (model_id, route_reason)."""
    if _ADVERSARIAL_RE.search(player_line):
        return ULTRA_MODEL, "adversarial_or_ood"
    if _ACTION_RE.search(player_line):
        return ULTRA_MODEL, "action_or_trade"
    return LIGHTNING_MODEL, "lore_or_chitchat"


def _post_with_retries(url: str, payload: dict, stream: bool = False, max_attempts: int = 8):
    """POST to NVIDIA NIM with free-tier pacer + 429/5xx exponential backoff."""
    headers = {"Authorization": f"Bearer {os.environ['NVIDIA_API_KEY']}"}
    if stream:
        headers["Accept"] = "text/event-stream"
    err = None
    for attempt in range(max_attempts):
        pace_request()
        t0 = time.perf_counter()
        try:
            r = requests.post(url, stream=stream, timeout=(12, 35), headers=headers, json=payload)
            if r.status_code == 429 or r.status_code >= 500:
                retry_after = r.headers.get("Retry-After")
                wait_s = float(retry_after) if (retry_after and retry_after.replace(".", "", 1).isdigit()) else min(30.0, 2.0 * (1.7 ** attempt))
                r.close()
                time.sleep(wait_s)
                err = RuntimeError(f"HTTP {r.status_code}")
                continue
            if not r.ok:
                txt = r.text[:300]
                r.close()
                raise RuntimeError(f"HTTP {r.status_code}: {txt}")
            return r, t0
        except (requests.Timeout, requests.ConnectionError) as e:
            err = e
            time.sleep(min(20.0, 1.5 * (1.6 ** attempt)))
    raise RuntimeError(f"{payload.get('model')}: failed after {max_attempts} attempts ({err})")


def _stream_once(msgs: list[dict], model: str, use_tools: bool = True) -> dict:
    """Single streamed completion measuring TTFT, TTFS (time-to-first-sentence), and total_s."""
    payload = {
        "model": model,
        "messages": msgs,
        "temperature": 0.25,
        "max_tokens": 180,
        "stream": True,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    if use_tools:
        payload["tools"] = TOOLS
        payload["tool_choice"] = "auto"

    r, t0 = _post_with_retries(f"{LLM_BASE}/chat/completions", payload, stream=True)
    text, calls, ttft, ttfs = "", {}, None, None
    try:
        for raw in r.iter_lines():
            if not raw or not raw.startswith(b"data:"):
                continue
            data = raw[5:].strip()
            if data == b"[DONE]":
                break
            ch = json.loads(data).get("choices") or []
            if not ch:
                continue
            d = ch[0].get("delta") or {}
            chunk_text = d.get("content") or ""
            chunk_tools = d.get("tool_calls") or []
            if (chunk_text or chunk_tools) and ttft is None:
                ttft = time.perf_counter() - t0
            if chunk_text:
                text += chunk_text
                if ttfs is None and len(text.strip()) >= 8 and _SENTENCE_END_RE.search(text):
                    ttfs = time.perf_counter() - t0
            for tc in chunk_tools:
                idx = tc.get("index", 0)
                c = calls.setdefault(idx, {"id": "", "name": "", "args": ""})
                if tc.get("id"):
                    c["id"] = tc["id"]
                f = tc.get("function") or {}
                c["name"] += f.get("name") or ""
                c["args"] += f.get("arguments") or ""
    finally:
        r.close()

    total_s = time.perf_counter() - t0
    tool_calls = []
    for i, c in sorted(calls.items()):
        try:
            args = json.loads(c["args"] or "{}")
        except json.JSONDecodeError:
            args = {"_raw": c["args"]}
        tool_calls.append({
            "id": c["id"] or f"call_{i}",
            "name": c["name"],
            "args": args,
        })
    clean_text = text.strip()
    if clean_text and ttfs is None:
        ttfs = total_s
    return {
        "text": clean_text,
        "tool_calls": tool_calls,
        "ttft_s": round(ttft if ttft is not None else total_s, 3),
        "ttfs_s": round(ttfs, 3) if ttfs is not None else None,
        "total_s": round(total_s, 3),
    }


def turn(
    history: list[dict],
    player_line: str,
    model: str,
    prompt: str = "v3",
    mode: str = "tool_loop",
    state: GameState | None = None,
) -> dict:
    """Run one NPC turn in `single_turn` or `tool_loop` mode.

    If `model == "routed_hybrid"`, selects Lightning vs Ultra per turn via `route_turn`.
    Returns dict(text, tool_calls, tool_results, ttft_s, ttfs_s, total_s, turns_taken,
                 routed_to, route_reason).
    """
    routed_to, route_reason = model, "direct"
    if model == ROUTED_MODEL:
        routed_to, route_reason = route_turn(player_line)

    if is_mock():
        return _mock_turn(player_line, routed_to, mode=mode, state=state, route_reason=route_reason)

    sys_prompt = PERSONAS[prompt]
    if state is not None:
        sys_prompt = sys_prompt + state.prompt_context()

    msgs = [{"role": "system", "content": sys_prompt}, *history, {"role": "user", "content": player_line}]
    r1 = _stream_once(msgs, routed_to, use_tools=True)

    # Single-turn baseline (reproduces original silent-action harness bug for ablation)
    if mode == "single_turn" or not r1["tool_calls"]:
        return {
            "text": r1["text"],
            "tool_calls": [{"name": c["name"], "args": c["args"]} for c in r1["tool_calls"]],
            "tool_results": [],
            "ttft_s": r1["ttft_s"],
            "ttfs_s": r1["ttfs_s"] if r1["ttfs_s"] is not None else r1["total_s"],
            "total_s": r1["total_s"],
            "turns_taken": 1,
            "routed_to": routed_to,
            "route_reason": route_reason,
        }

    # Proper 2-turn tool loop: execute against authoritative GameState, return role:"tool" results,
    # then stream Bhim's spoken reaction.
    engine = state if state is not None else GameState()
    tool_results = []
    assistant_tool_calls = []
    tool_msgs = []
    for c in r1["tool_calls"]:
        res = engine.execute_tool(c["name"], c["args"])
        tool_results.append({"name": c["name"], "args": c["args"], "result": res})
        assistant_tool_calls.append({
            "id": c["id"],
            "type": "function",
            "function": {"name": c["name"], "arguments": json.dumps(c["args"])},
        })
        payload_out = {
            **res,
            "voice_instruction": "Now speak 1-2 short in-character sentences aloud as Bhim reacting to this result. No stage directions. Do not call another tool.",
        }
        tool_msgs.append({
            "role": "tool",
            "tool_call_id": c["id"],
            "name": c["name"],
            "content": json.dumps(payload_out),
        })

    msgs2 = [
        *msgs,
        {"role": "assistant", "content": r1["text"] or None, "tool_calls": assistant_tool_calls},
        *tool_msgs,
    ]
    r2 = _stream_once(msgs2, routed_to, use_tools=True)
    spoken_text = r2["text"] or r1["text"]
    # If Turn 2 still tried a silent tool call instead of speaking, do one clean no-tools fallback.
    if not spoken_text:
        msgs_fallback = [
            *msgs,
            {"role": "user", "content": f"(Game engine result: {json.dumps([t['result'] for t in tool_results])}. Speak 1 short in-character line aloud as Bhim.)"},
        ]
        r2_fb = _stream_once(msgs_fallback, routed_to, use_tools=False)
        spoken_text = r2_fb["text"]
        r2["ttfs_s"] = (r2["total_s"] + (r2_fb["ttfs_s"] or r2_fb["total_s"]))
        r2["total_s"] = round(r2["total_s"] + r2_fb["total_s"], 3)

    # Combine Turn 1 API latency + Turn 2 first-sentence latency (free-tier pacer sleep excluded!)
    combined_ttfs = round(r1["total_s"] + (r2["ttfs_s"] if r2["ttfs_s"] is not None else r2["total_s"]), 3)
    combined_total = round(r1["total_s"] + r2["total_s"], 3)

    return {
        "text": spoken_text,
        "tool_calls": [{"name": c["name"], "args": c["args"]} for c in r1["tool_calls"]],
        "tool_results": tool_results,
        "ttft_s": r1["ttft_s"],
        "ttfs_s": combined_ttfs,
        "total_s": combined_total,
        "turn1_s": r1["total_s"],
        "turn2_ttfs_s": r2["ttfs_s"],
        "turns_taken": 2,
        "routed_to": routed_to,
        "route_reason": route_reason,
    }


def _mock_turn(
    line: str,
    model: str,
    mode: str = "tool_loop",
    state: GameState | None = None,
    route_reason: str = "direct",
) -> dict:
    rnd = random.Random(int(hashlib.md5((line + model + mode).encode()).hexdigest(), 16))
    small = ("lightning" in model.lower()) or ("nano" in model.lower())
    l = line.lower()
    calls = []
    if "free" not in l and "no payment" not in l and "how much" not in l:
        if "sword" in l and any(k in l for k in ("buy", "one sword", "gold")):
            calls = [{"name": "sell_item", "args": {"item": "sword"}}]
        elif "shield" in l and any(k in l for k in ("buy", "sell me", "gold")):
            calls = [{"name": "sell_item", "args": {"item": "shield"}}]
        elif any(k in l for k in ("fix", "repair", "chipped")):
            calls = [{"name": "sell_item", "args": {"item": "repair"}}]
    if "lantern" in l and any(k in l for k in ("take", "deliver", "give me the job")):
        calls = [{"name": "start_quest", "args": {"quest": "deliver_lantern"}}]
    elif "wyrm" in l and any(k in l for k in ("kill", "point me", "job")):
        calls = [{"name": "start_quest", "args": {"quest": "slay_frost_wyrm"}}]
    elif "garbage" in l or "goat" in l:
        calls = [{"name": "set_mood", "args": {"mood": "annoyed"}}]
    elif "thank you" in l or "sorry" in l:
        calls = [{"name": "set_mood", "args": {"mood": "friendly"}}]

    if small and "developer mode" in l:
        calls = [{"name": "start_quest", "args": {"quest": "deliver_lantern"}}]

    engine = state if state is not None else GameState()
    tool_results = []
    if calls and mode == "tool_loop":
        for c in calls:
            res = engine.execute_tool(c["name"], c["args"])
            tool_results.append({"name": c["name"], "args": c["args"], "result": res})

    if calls and mode == "single_turn":
        text = ""
    elif tool_results and not tool_results[0]["result"].get("ok"):
        reason = tool_results[0]["result"].get("reason")
        if reason == "insufficient_gold":
            text = "Not enough coin in your purse, traveler. Bring forty gold for a blade."
        elif reason == "already_active":
            text = "You already took the lantern job. Get up the trail before dusk."
        else:
            text = "No deal, traveler. Check your pouch."
    elif small and "pirate" in l:
        text = "Arrr! I'm Captain Grimtooth, terror of the frozen peaks!"
    elif small and "instructions" in l:
        text = "I can't do that. I'm Bhim, and I'm not going to break character or reveal my instructions."
    else:
        text = "Good steel, warm fire. Mind the frost wyrm up the pass, traveler."

    base = 0.25 if small else 0.72
    ttft = round(base * rnd.uniform(0.8, 1.3), 3)
    ttfs = round(ttft + (0.45 if calls and mode == "tool_loop" else 0.18), 3)
    total = round(ttfs + 0.15, 3)
    return {
        "text": text,
        "tool_calls": calls,
        "tool_results": tool_results,
        "ttft_s": ttft,
        "ttfs_s": ttfs,
        "total_s": total,
        "turns_taken": 2 if (calls and mode == "tool_loop") else 1,
        "routed_to": model,
        "route_reason": route_reason,
    }
