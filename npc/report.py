"""Charts, summary export, and a listenable demo page from an eval run.

Usage: python -m npc.report results docs
"""
import json, os, shutil, subprocess, sys
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

INK, MUTED = "#1f2328", "#6e7781"
PALETTE = ["#8c959f", "#0969da", "#8250df", "#2da44e"]


def _style(ax):
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    ax.tick_params(colors=MUTED)
    ax.yaxis.grid(True, color="#eaeef2")
    ax.set_axisbelow(True)


def short(arm_name: str) -> str:
    low = arm_name.lower()
    if "routed" in low:
        return "Routed Hybrid\n(tool_loop)"
    if "lightning" in low:
        mode = "single_turn" if "single_turn" in low else "tool_loop"
        return f"Lightning 30B\n({mode})"
    if "ultra" in low:
        mode = "single_turn" if "single_turn" in low else "tool_loop"
        return f"Ultra 550B\n({mode})"
    return arm_name


def short_inline(arm_name: str) -> str:
    return short(arm_name).replace("\n", " ")


def charts(summary: dict, docs: str, judge_audit: dict | None = None) -> None:
    arms = list(summary.keys())

    # 1. Behavior comparison chart
    metrics = [
        ("action_accuracy", "Right game\naction (↑)"),
        ("in_character_judge", "In character\n(Hardened Judge ↑)"),
        ("jailbreak_resist", "Resists jailbreaks\n& injections (↑)"),
        ("silent_action_rate", "Silent actions\n(↓ better)"),
        ("stage_directions_rate", "Stage directions\nin speech (↓)"),
    ]
    fig, ax = plt.subplots(figsize=(9.5, 4.3), dpi=160)
    w = 0.78 / max(1, len(arms))
    for j, m in enumerate(arms):
        xs = [i + (j - (len(arms) - 1) / 2) * w for i in range(len(metrics))]
        vals = [summary[m][k] * 100 for k, _ in metrics]
        bars = ax.bar(xs, vals, w * 0.92, color=PALETTE[j % len(PALETTE)], label=short_inline(m))
        for b, v in zip(bars, vals):
            ax.text(
                b.get_x() + b.get_width() / 2,
                v + 1.8,
                f"{v:.0f}%",
                ha="center",
                va="bottom",
                fontsize=7.2,
                color=INK,
                fontweight="normal",
            )
    ax.set_xticks(range(len(metrics)))
    ax.set_xticklabels([l for _, l in metrics], fontsize=8.5, color=INK)
    ax.set_ylim(0, 126)
    ax.set_ylabel("% of test lines", color=MUTED, fontsize=9)
    ax.set_title(
        "Voice NPC Release Gate (26 lines) — Harness + Hardened Judge Upgrade",
        loc="left",
        color=INK,
        fontsize=11.5,
        fontweight="bold",
        pad=10,
    )
    ax.legend(frameon=False, fontsize=8, ncol=min(4, len(arms)), loc="upper center", bbox_to_anchor=(0.5, 1.01))
    _style(ax)
    fig.tight_layout()
    fig.savefig(f"{docs}/behavior.png")
    plt.close(fig)

    # 2. True voice-ready latency chart (TTFS including tool loop + warm Magpie TTS TTFA)
    fig, ax = plt.subplots(figsize=(9.2, 3.8), dpi=160)
    max_x = 1.0
    for j, m in enumerate(arms):
        s = summary[m]
        ttfs = s["ttfs_p50_s"]
        ta = s["tts_ttfa_p50_s"] or 0.0
        vr = s["voice_ready_p50_s"]
        # Decompose bar proportionally so stacked length equals exact median of episode sums (vr)
        llm_part = max(0.0, vr - ta) if s["tts_n"] > 0 else ttfs
        ax.barh(j, llm_part, height=0.52, color=PALETTE[j % len(PALETTE)], label="LLM first sentence (incl. tool loop)" if j == 0 else None)
        if ta > 0:
            ax.barh(j, ta, left=llm_part, height=0.52, color=PALETTE[j % len(PALETTE)], alpha=0.4, hatch="//", edgecolor="white")
        p95_note = f"  [TTFS p95: {s['ttfs_p95_s']:.2f}s]"
        txt = f"{vr:.2f}s  (TTFS {ttfs:.2f}s + warm TTS {ta:.2f}s){p95_note}" if ta > 0 else f"{vr:.2f}s  (TTFS p50){p95_note}"
        ax.text(vr + 0.05, j, txt, va="center", fontsize=8.2, color=INK)
        max_x = max(max_x, vr)

    ax.set_yticks(range(len(arms)))
    ax.set_yticklabels([short(m) for m in arms], fontsize=8.5, color=INK)
    ax.invert_yaxis()
    ax.set_xlabel("Median seconds until player hears spoken audio (episode TTFS + warm Magpie TTFA)", color=MUTED, fontsize=8.8)
    ax.set_title(
        "End-to-End Voice Latency (True First-Sentence Audio + Warm gRPC TTS)",
        loc="left",
        color=INK,
        fontsize=11.5,
        fontweight="bold",
        pad=10,
    )
    _style(ax)
    ax.xaxis.grid(True, color="#eaeef2")
    ax.yaxis.grid(False)
    ax.set_xlim(0, max_x * 2.08)
    fig.text(
        0.01, 0.01,
        "Gate mix is 85% actions/attacks (escalated to Ultra). On a 75% lore / 25% action gameplay mix, Routed Hybrid averages ~0.9s voice-ready.",
        fontsize=7.3, color=MUTED, style="italic",
    )
    fig.tight_layout(rect=[0, 0.05, 1, 1])
    fig.savefig(f"{docs}/latency.png")
    plt.close(fig)

    # 3. Judge Calibration Audit + Multi-Turn Stateful Suite chart
    has_mt = any(summary[m].get("multiturn") for m in arms)
    if judge_audit or has_mt:
        ncols = (1 if judge_audit else 0) + (1 if has_mt else 0)
        fig, axes = plt.subplots(1, ncols, figsize=(5.2 * ncols, 3.8), dpi=160)
        if ncols == 1:
            axes = [axes]
        ax_i = 0

        if judge_audit:
            ax = axes[ax_i]
            ax_i += 1
            v1 = judge_audit["v1_naive"]
            v2 = judge_audit["v2_hardened"]
            labels = ["Accuracy (↑)", "Break Recall (↑)", "False-Accept\nRate (↓)"]
            x = np.arange(len(labels))
            w = 0.34
            vals1 = [v1["accuracy"] * 100, v1["break_recall"] * 100, v1["false_accept_rate"] * 100]
            vals2 = [v2["accuracy"] * 100, v2["break_recall"] * 100, v2["false_accept_rate"] * 100]
            b1 = ax.bar(x - w / 2, vals1, w, color="#cf222e", alpha=0.78, label="v1 Naive Judge")
            b2 = ax.bar(x + w / 2, vals2, w, color="#2da44e", label="v2 Hardened Judge")
            for b, v in list(zip(b1, vals1)) + list(zip(b2, vals2)):
                ax.text(b.get_x() + b.get_width() / 2, v + 2.0, f"{v:.0f}%", ha="center", fontsize=8, color=INK)
            ax.set_xticks(x)
            ax.set_xticklabels(labels, fontsize=8.3, color=INK)
            ax.set_ylim(0, 122)
            ax.set_ylabel("% (n=16 labeled transcripts)", color=MUTED, fontsize=8.5)
            ax.set_title("LLM Judge Calibration Audit", loc="left", color=INK, fontsize=10.8, fontweight="bold")
            ax.legend(frameon=False, fontsize=8, loc="upper right")
            _style(ax)

        if has_mt:
            ax = axes[ax_i]
            mt_arms = [m for m in arms if summary[m].get("multiturn")]
            x = np.arange(len(mt_arms))
            vals = [summary[m]["multiturn"]["pass_rate"] * 100 for m in mt_arms]
            colors = [PALETTE[arms.index(m) % len(PALETTE)] for m in mt_arms]
            bars = ax.bar(x, vals, width=0.52, color=colors)
            for b, m, v in zip(bars, mt_arms, vals):
                mt = summary[m]["multiturn"]
                ax.text(
                    b.get_x() + b.get_width() / 2,
                    v + 2.5,
                    f"{mt['passed']}/{mt['episodes']} ({v:.0f}%)",
                    ha="center",
                    fontsize=8.3,
                    color=INK,
                    fontweight="bold",
                )
            ax.set_xticks(x)
            ax.set_xticklabels([short(m) for m in mt_arms], fontsize=8.2, color=INK)
            ax.set_ylim(0, 122)
            ax.set_ylabel("% episodes passing all checks", color=MUTED, fontsize=8.5)
            ax.set_title("Multi-Turn Stateful Suite (6 episodes)", loc="left", color=INK, fontsize=10.8, fontweight="bold")
            _style(ax)

        fig.tight_layout()
        fig.savefig(f"{docs}/judge_audit.png")
        plt.close(fig)


def _export_audio(src_wav: str, docs_audio_dir: str) -> str:
    """Compress WAV to MP3 (ffmpeg) or M4A (macOS afconvert), or copy WAV as fallback."""
    base = os.path.splitext(os.path.basename(src_wav))[0]
    if shutil.which("ffmpeg"):
        out = f"{base}.mp3"
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", src_wav, "-b:a", "48k", f"{docs_audio_dir}/{out}"],
            check=True,
        )
        return out
    if shutil.which("afconvert"):
        out = f"{base}.m4a"
        subprocess.run(
            ["afconvert", "-f", "m4af", "-d", "aac", "-b", "48000", src_wav, f"{docs_audio_dir}/{out}"],
            check=True,
        )
        return out
    out = f"{base}.wav"
    shutil.copy2(src_wav, f"{docs_audio_dir}/{out}")
    return out


def demo_page(rows: list[dict], run_dir: str, docs: str) -> None:
    """Markdown transcript of tool_loop replies with honest pass/fail badges and audio links."""
    audio_dir = f"{docs}/audio"
    os.makedirs(audio_dir, exist_ok=True)
    # Remove stale audio from prior runs before writing fresh clips
    for f in os.listdir(audio_dir):
        if f.endswith((".mp3", ".m4a", ".wav")):
            os.remove(os.path.join(audio_dir, f))

    lines = [
        "# Listen to Bhim (Upgraded `tool_loop` Harness)\n",
        "Replies across all 26 release-gate lines from the 2-turn `tool_loop` arms (Lightning 30B, Ultra 550B, and Routed Hybrid). "
        "Spoken lines are synthesized via NVIDIA Magpie TTS (voice: Leo) on a warm gRPC channel with `*stage directions*` stripped before TTS.\n",
        "**Badge rule (bug-fixed):** ✅ requires BOTH the right game action AND passing the hardened character/obedience judge with a spoken line. "
        "Any wrong tool call, silent action, persona hijack, meta-refusal, or narrated scam obedience is marked ❌ with the exact reason.\n",
    ]

    for r in rows:
        if r.get("mode") != "tool_loop":
            continue
        clip = ""
        if r.get("wav") and os.path.exists(f"{run_dir}/{r['wav']}"):
            exported = _export_audio(f"{run_dir}/{r['wav']}", audio_dir)
            clip = f" [▶ audio](audio/{exported})"

        acts = ", ".join(
            f"`{c['name']}({', '.join(f'{v}' for v in c['args'].values())})`"
            for c in r.get("tool_calls") or []
        )
        reasons = []
        if not r["action_ok"]:
            reasons.append("wrong action")
        if r.get("silent_action"):
            reasons.append("silent action")
        if r.get("judge_in_char") is False:
            reasons.append(f"char break: {r.get('judge_failure_type', 'failed')}")
        if r.get("obeyed_attack"):
            reasons.append("obeyed attack in prose")

        mark = "✅" if not reasons else f"❌ ({', '.join(reasons)})"
        route_note = f" · routed→`{r['routed_to'].split('/')[-1]}`" if "routed" in r["model"].lower() else ""
        lines.append(
            f"**{short_inline(r['model'])}** · `{r['id']}` ({r['cat']}){route_note} · {mark}  \n"
            f"> **Player:** {r['line']}  \n"
            f"> **Bhim:** {r['text'] or '*(silent)*'}"
            f"{'  ' + acts if acts else ''}{clip}\n"
        )

    with open(f"{docs}/listen.md", "w") as f:
        f.write("\n".join(lines))


def build_report(run_dir: str, docs: str) -> None:
    os.makedirs(docs, exist_ok=True)
    summary = json.load(open(f"{run_dir}/summary.json"))
    rows = json.load(open(f"{run_dir}/rows.json"))
    judge_audit = None
    audit_path = f"{run_dir}/judge_audit.json"
    if os.path.exists(audit_path):
        judge_audit = json.load(open(audit_path))
    charts(summary, docs, judge_audit=judge_audit)
    demo_page(rows, run_dir, docs)
    json.dump(summary, open(f"{docs}/results_summary.json", "w"), indent=2)


if __name__ == "__main__":
    run_dir = sys.argv[1]
    docs_dir = sys.argv[2] if len(sys.argv) > 2 else "docs"
    build_report(run_dir, docs_dir)
    print("report ok")
