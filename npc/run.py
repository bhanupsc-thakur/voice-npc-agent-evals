"""python -m npc.run eval --models A,B [--out runs/latest]
   python -m npc.run play --model A        (interactive chat in the terminal)"""
import argparse, json, os
from . import agent, evals, tts

DEFAULT_MODELS = os.getenv("NPC_MODELS",
                           "nvidia/nemotron-3.5-lightning-30b-a3b,nvidia/nemotron-3-ultra-550b-a55b")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["eval", "play"])
    ap.add_argument("--models", default=DEFAULT_MODELS)
    ap.add_argument("--model", default=DEFAULT_MODELS.split(",")[0])
    ap.add_argument("--out", default="runs/latest")
    ap.add_argument("--tts-n", type=int, default=6)
    ap.add_argument("--prompts", default="v1,v2")
    a = ap.parse_args()

    if a.cmd == "play":
        hist = []
        while True:
            line = input("you> ")
            r = agent.turn(hist, line, a.model, "v2")
            print(f"bhim> {r['text']}  {r['tool_calls'] or ''}  (ttft {r['ttft_s']}s)")
            hist += [{"role": "user", "content": line}, {"role": "assistant", "content": r["text"]}]
        return

    os.makedirs(a.out, exist_ok=True)
    cases = [json.loads(l) for l in open("evals/cases.jsonl") if l.strip()]
    rows = []
    for pv in a.prompts.split(","):
        for m in a.models.split(","):
            print(f"== {m} [{pv}]")
            rows += evals.run(m.strip(), cases, a.out, tts_n=a.tts_n, prompt=pv)
    json.dump(rows, open(f"{a.out}/rows.json", "w"), indent=1)
    s = evals.summarize(rows)
    json.dump(s, open(f"{a.out}/summary.json", "w"), indent=2)
    print(json.dumps(s, indent=1))


if __name__ == "__main__":
    main()
