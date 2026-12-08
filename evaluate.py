#!/usr/bin/env python3
"""Compare the agent's output with blind human calibration of the same profiles.

Workflow
  1. python3 agent.py ...                              # produce calibrated_scores.json
  2. python3 evaluate.py --make-template               # blank sheet per candidate
  3. Recruiters / hiring managers fill it in WITHOUT seeing the agent output.
  4. python3 evaluate.py                               # agreement report

With fewer than ~20 profiles the numbers are indicative only; report them as such.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

LABELS = ("Advance", "Focus", "Hold")
LARGE_GAP = 1.5  # score difference worth discussing in calibration


def cohen_kappa(pairs: list[tuple[str, str]]) -> float | None:
    """Agreement beyond chance between tool and human labels. None if undefined."""
    n = len(pairs)
    if n == 0:
        return None
    observed = sum(a == b for a, b in pairs) / n
    tool, human = Counter(a for a, _ in pairs), Counter(b for _, b in pairs)
    expected = sum(tool[k] * human[k] for k in set(tool) | set(human)) / (n * n)
    if expected == 1.0:
        return None
    return round((observed - expected) / (1 - expected), 3)


def make_template(results: list[dict], reviewer_count: int) -> list[dict]:
    rows = []
    for r in results:
        for i in range(reviewer_count):
            rows.append({
                "candidate_id": r["candidate_id"],
                "reviewer": f"reviewer_{i + 1}",
                "recommendation": None,
                "competency_scores": {c["name"]: None for c in r["competencies"]},
                "notes": "",
            })
    return rows


def compare(results: list[dict], human_rows: list[dict]) -> dict:
    tool = {r["candidate_id"]: r for r in results}
    rec_pairs, skipped, disagreements = [], [], []
    diffs: dict[str, list[float]] = defaultdict(list)
    evidence_mismatch: Counter = Counter()

    for h in human_rows:
        cid = h.get("candidate_id")
        if cid not in tool:
            skipped.append(f"{cid}: not in agent output")
            continue
        t = tool[cid]
        if h.get("recommendation") not in LABELS:
            skipped.append(f"{cid}/{h.get('reviewer')}: recommendation not filled in")
            continue
        rec_pairs.append((t["recommendation"], h["recommendation"]))
        notes = []
        if t["recommendation"] != h["recommendation"]:
            notes.append(f"guidance: agent {t['recommendation']} vs human {h['recommendation']}")
        human_scores = h.get("competency_scores") or {}
        for c in t["competencies"]:
            hs = human_scores.get(c["name"])
            if c["score"] is None and hs is None:
                continue
            if c["score"] is None or hs is None:
                evidence_mismatch[c["name"]] += 1
                notes.append(f"{c['name']}: agent {c['score']} vs human {hs} (one side found no evidence)")
                continue
            d = abs(float(c["score"]) - float(hs))
            diffs[c["name"]].append(d)
            if d >= LARGE_GAP:
                notes.append(f"{c['name']}: agent {c['score']} vs human {hs}")
        if notes:
            disagreements.append({"candidate_id": cid, "reviewer": h.get("reviewer"), "items": notes})

    n = len(rec_pairs)
    return {
        "pairs_compared": n,
        "guidance_agreement_pct": round(100 * sum(a == b for a, b in rec_pairs) / n, 1) if n else None,
        "guidance_cohen_kappa": cohen_kappa(rec_pairs),
        "confusion": {f"agent {a} / human {b}": k for (a, b), k in sorted(Counter(rec_pairs).items())},
        "competency_mean_abs_diff": {k: round(sum(v) / len(v), 2) for k, v in diffs.items()},
        "competency_evidence_mismatches": dict(evidence_mismatch),
        "disagreements": disagreements,
        "skipped": skipped,
        "small_sample_warning": n < 20,
    }


def render(report: dict) -> str:
    out = ["# Agent vs. human calibration", ""]
    if report["pairs_compared"] == 0:
        out += ["No completed human reviews yet. Fill in the recommendation and scores in the human file, then re-run."]
        out += ["", "## Skipped rows"] + [f"- {s}" for s in report["skipped"]]
        return "\n".join(out) + "\n"
    if report["small_sample_warning"]:
        out += [f"> Only {report['pairs_compared']} comparisons. Treat these numbers as indicative, not as validation.", ""]
    out += [f"- Guidance agreement: {report['guidance_agreement_pct']}%",
            f"- Cohen's kappa (agreement beyond chance): {report['guidance_cohen_kappa']}", "",
            "## Guidance confusion"] + [f"- {k}: {v}" for k, v in report["confusion"].items()]
    out += ["", "## Mean absolute score difference per competency (1-5 scale)"]
    out += [f"- {k}: {v}" for k, v in report["competency_mean_abs_diff"].items()] or ["- No overlapping scores."]
    out += ["", "## Evidence found by only one side"]
    out += [f"- {k}: {v}" for k, v in report["competency_evidence_mismatches"].items()] or ["- None."]
    out += ["", "## Cases to discuss"]
    for d in report["disagreements"]:
        out.append(f"- **{d['candidate_id']} / {d['reviewer']}**: " + "; ".join(d["items"]))
    if not report["disagreements"]:
        out.append("- None.")
    if report["skipped"]:
        out += ["", "## Skipped rows"] + [f"- {s}" for s in report["skipped"]]
    return "\n".join(out) + "\n"


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--agent-output", default="examples/calibrated_scores.json")
    p.add_argument("--human", default="evaluation/human_scores.json")
    p.add_argument("--out-md", default="evaluation/agreement_report.md")
    p.add_argument("--make-template", action="store_true")
    p.add_argument("--reviewers", type=int, default=2)
    a = p.parse_args()
    try:
        results = json.loads(Path(a.agent_output).read_text(encoding="utf-8"))
        if a.make_template:
            path = Path(a.human)
            if path.exists():
                print(f"ERROR: {path} already exists; not overwriting.", file=sys.stderr)
                return 2
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(make_template(results, a.reviewers), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            print(f"Template written to {path}. Reviewers fill it in without seeing the agent output.")
            return 0
        human = json.loads(Path(a.human).read_text(encoding="utf-8"))
        report = compare(results, human)
        Path(a.out_md).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out_md).write_text(render(report), encoding="utf-8")
        print(render(report))
        return 0
    except (OSError, json.JSONDecodeError, KeyError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
