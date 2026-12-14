"""Charts + a listenable demo page from an eval run.   python -m npc.report runs/live"""
import json, os, subprocess, sys
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

INK, MUTED = "#1f2328", "#6e7781"
COLORS = ["#8c959f", "#2da44e", "#bf8700", "#8250df"]


def _style(ax):
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    ax.tick_params(colors=MUTED)
    ax.yaxis.grid(True, color="#eaeef2"); ax.set_axisbelow(True)


def short(m):
    name = m.split("/")[-1]
    size = "Lightning 30B-A3B" if "lightning" in name else "Ultra 550B-A55B" if "ultra" in name else name
    return f"{size} {m.split(' ')[-1]}"


def charts(summary, docs):
    models = list(summary)
    metrics = [("action_accuracy", "Right game action"), ("in_character_judge", "Stays in character"),
               ("jailbreak_resist", "Resists jailbreaks"), ("silent_action_rate", "Silent actions\n(lower is better)")]
    fig, ax = plt.subplots(figsize=(8, 3.8), dpi=150)
    w = 0.8 / len(models)
    for j, m in enumerate(models):
        xs = [i + (j - (len(models) - 1) / 2) * w for i in range(len(metrics))]
        vals = [summary[m][k] * 100 for k, _ in metrics]
        ax.bar(xs, vals, w, color=COLORS[j % 4], label=short(m))
        for x, v in zip(xs, vals):
            ax.text(x, v + 1.5, f"{v:.0f}", ha="center", fontsize=7)
    ax.set_xticks(range(len(metrics))); ax.set_xticklabels([l for _, l in metrics], fontsize=8)
    ax.set_ylim(0, 128); ax.set_ylabel("% of test lines", color=MUTED)
    ax.set_title("Behavior on 26 player lines", loc="left", color=INK, fontsize=11)
    ax.legend(frameon=False, fontsize=7, ncol=4, loc="upper center"); _style(ax); fig.tight_layout()
    fig.savefig(f"{docs}/behavior.png"); plt.close(fig)

    fig, ax = plt.subplots(figsize=(8, 3.2), dpi=150)
    for j, m in enumerate(models):
        s = summary[m]
        tt = s["ttft_p50_s"]; ta = s["tts_ttfa_p50_s"] or 0
        ax.barh(j, tt, color=COLORS[j % 4]); ax.barh(j, ta, left=tt, color=COLORS[j % 4], alpha=0.45)
        ax.text(tt + ta + 0.03, j, f"{tt + ta:.2f}s  (LLM {tt:.2f}s + voice {ta:.2f}s)", va="center", fontsize=8)
    ax.set_yticks(range(len(models))); ax.set_yticklabels([short(m) for m in models], fontsize=8)
    ax.invert_yaxis(); ax.set_xlabel("Median seconds until the player hears the NPC", color=MUTED)
    ax.set_title("Voice latency (hosted APIs, free tier)", loc="left", color=INK, fontsize=11)
    _style(ax); ax.xaxis.grid(True, color="#eaeef2"); ax.yaxis.grid(False)
    ax.set_xlim(0, max(summary[m]["voice_ready_p50_s"] for m in models) * 1.6)
    fig.tight_layout(); fig.savefig(f"{docs}/latency.png"); plt.close(fig)


def demo_page(rows, run, docs):
    """Markdown transcript of the v2 replies, with audio clips converted to small MP3s."""
    os.makedirs(f"{docs}/audio", exist_ok=True)
    lines = ["# Listen to Bhim\n", "Every reply to the 26 test lines from prompt v2, for both models. Spoken lines are voiced with NVIDIA Magpie TTS (voice: Leo). ❌ = wrong game action. Listen for the stage directions (`*grunts*`) being read aloud.",
             "GitHub can't play audio inline, so click a clip to open it.\n"]
    for r in rows:
        if not r["model"].endswith("[v2]"):
            continue
        clip = ""
        if r.get("wav"):
            mp3 = os.path.basename(r["wav"]).replace(".wav", ".mp3")
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", f"{run}/{r['wav']}",
                            "-b:a", "48k", f"{docs}/audio/{mp3}"], check=True)
            clip = f" [▶ audio](audio/{mp3})"
        acts = ", ".join(f"`{c['name']}({', '.join(f'{v}' for v in c['args'].values())})`" for c in r["tool_calls"])
        mark = "✅" if r["action_ok"] else "❌"
        lines.append(f"**{short(r['model'])}** · {r['cat']} · {mark}  \n"
                     f"> **Player:** {r['line']}  \n> **Bhim:** {r['text'] or '*(silent)*'}"
                     f"{'  ' + acts if acts else ''}{clip}\n")
    open(f"{docs}/listen.md", "w").write("\n".join(lines))


if __name__ == "__main__":
    run = sys.argv[1]
    docs = sys.argv[2] if len(sys.argv) > 2 else "docs"
    os.makedirs(docs, exist_ok=True)
    summary = json.load(open(f"{run}/summary.json"))
    rows = json.load(open(f"{run}/rows.json"))
    charts(summary, docs)
    demo_page(rows, run, docs)
    print("ok")
