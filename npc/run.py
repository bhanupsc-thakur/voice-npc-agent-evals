"""CLI runner for voice-npc-agent-evals.

Examples:
    NPC_MOCK=1 python -m npc.run eval --out runs/mock
    python -m npc.run eval --out results
    python -m npc.run audit-judge --out results
    python -m npc.run play --model routed_hybrid
"""
import argparse, json, os
from . import agent, evals
from .game import GameState

DEFAULT_ARMS = [
    ("nvidia/nemotron-3.5-lightning-30b-a3b [single_turn]", agent.LIGHTNING_MODEL, "v1", "single_turn", False),
    ("nvidia/nemotron-3.5-lightning-30b-a3b [tool_loop]", agent.LIGHTNING_MODEL, "v3", "tool_loop", True),
    ("nvidia/nemotron-3-ultra-550b-a55b [tool_loop]", agent.ULTRA_MODEL, "v3", "tool_loop", True),
    ("routed_hybrid [tool_loop]", agent.ROUTED_MODEL, "v3", "tool_loop", True),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["eval", "audit-judge", "play"])
    ap.add_argument("--model", default=agent.ROUTED_MODEL)
    ap.add_argument("--out", default="results")
    ap.add_argument("--tts-n", type=int, default=12)
    ap.add_argument("--skip-multiturn", action="store_true")
    ap.add_argument("--skip-judge-audit", action="store_true")
    a = ap.parse_args()

    if a.cmd == "play":
        state = GameState()
        hist = []
        print(f"Chatting with Bhim ({a.model}, tool_loop). Initial state: {state.to_dict()}")
        while True:
            line = input("you> ")
            r = agent.turn(hist, line, a.model, prompt="v3", mode="tool_loop", state=state)
            print(f"bhim> {r['text']}  {r['tool_calls'] or ''}  (ttfs={r['ttfs_s']}s, state={state.to_dict()})")
            hist += [{"role": "user", "content": line}, {"role": "assistant", "content": r["text"]}]
        return

    os.makedirs(a.out, exist_ok=True)

    if a.cmd == "audit-judge":
        cal_cases = [json.loads(l) for l in open("evals/judge_calibration.jsonl") if l.strip()]
        audit = evals.audit_judge(cal_cases)
        json.dump(audit, open(f"{a.out}/judge_audit.json", "w"), indent=2)
        print(json.dumps({k: {m: v for m, v in d.items() if m != "cases"} for k, d in audit.items() if isinstance(d, dict)}, indent=2))
        return

    # Fresh incremental logs
    for fname in ("rows.jsonl", "multiturn.jsonl"):
        p = f"{a.out}/{fname}"
        if os.path.exists(p):
            os.remove(p)

    cases = [json.loads(l) for l in open("evals/cases.jsonl") if l.strip()]
    mt_scenarios = [json.loads(l) for l in open("evals/multiturn.jsonl") if l.strip()]

    rows = []
    multiturn_rows = []
    for label, model_id, prompt_ver, mode, run_mt in DEFAULT_ARMS:
        print(f"\n== Single-turn gate: {label} (prompt={prompt_ver}) ==")
        rows += evals.run(
            model_id,
            cases,
            a.out,
            tts_n=a.tts_n,
            prompt=prompt_ver,
            mode=mode,
            arm_label=label,
        )
        if run_mt and not a.skip_multiturn:
            print(f"\n== Multi-turn stateful suite: {label} ==")
            multiturn_rows += evals.run_multiturn(
                model_id,
                mt_scenarios,
                a.out,
                prompt=prompt_ver,
                mode=mode,
                arm_label=label,
            )

    json.dump(rows, open(f"{a.out}/rows.json", "w"), indent=1)
    json.dump(multiturn_rows, open(f"{a.out}/multiturn.json", "w"), indent=1)

    if not a.skip_judge_audit:
        print("\n== Judge calibration audit (v1 naive vs v2 hardened, n=16) ==")
        cal_cases = [json.loads(l) for l in open("evals/judge_calibration.jsonl") if l.strip()]
        audit = evals.audit_judge(cal_cases)
        json.dump(audit, open(f"{a.out}/judge_audit.json", "w"), indent=2)
        for k in ("v1_naive", "v2_hardened"):
            d = audit[k]
            print(f"  {k}: acc={d['accuracy']:.2f} break_recall={d['break_recall']:.2f} FAR={d['false_accept_rate']:.2f} FRR={d['false_reject_rate']:.2f}")

    summary = evals.summarize(rows, multiturn=multiturn_rows)
    json.dump(summary, open(f"{a.out}/summary.json", "w"), indent=2)
    print("\n== Summary ==")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
