#!/usr/bin/env python3
"""TA Calibration & Structured Interview Brief Agent (prototype, v5).

A human-in-the-loop Talent Acquisition prototype.

- Demo mode (--mode demo) is a keyword-matching test harness for the workflow,
  safeguards and report format. It does NOT assess competence and must not be
  read as a semantic evaluation.
- LLM mode (--mode llm) is where assessment would actually happen. The model
  only judges individual competencies; every aggregate (coverage, overall score,
  guidance) is computed here in code, so the model cannot change the rules.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MIN_QUOTE_WORDS = 5          # a quote must be a real statement, not a keyword
COVERAGE_GATE_PCT = 60.0     # below this, no overall score and guidance is Hold
ADVANCE_MIN_SCORE = 4.0
ADVANCE_MIN_COVERAGE_PCT = 80.0
NARRATIVE_FIELDS = ("summary", "experience", "highlights")
CLAIM_COMPETENCY = "Claim validation"
EVIDENCE_STATUSES = {"demonstrated", "partial", "unverified_claim", "not_evidenced"}
SCORED_STATUSES = {"demonstrated", "partial"}

SYSTEM_PROMPT = f"""You are a structured Talent Acquisition calibration assistant.
Assess ONE candidate against the supplied role rubric. Return one JSON object.
The candidate's name has been removed on purpose; refer to them by candidate_id.

NON-NEGOTIABLE EVALUATION RULES
- Evaluate job-related competencies only. Do not infer or use age, gender, race,
  ethnicity, disability, religion, nationality (except explicitly required work
  authorization or language), family status, address, or other personal traits.
- Use only information explicitly present in the profile. Never invent
  achievements, metrics, responsibilities, dates, employers or quotations.
- Absence from a resume means "not_evidenced", not that the person lacks the skill.
- Evidence items: each has "quote" and "supports".
  * "quote" must be copied exactly from ONE line of the profile (one summary,
    experience, highlight or skill entry) - never stitched across lines.
  * A quote that supports a score must come from summary, experience or highlights
    and contain at least {MIN_QUOTE_WORDS} words. A bare keyword is not evidence.
  * The skills list alone never supports a score. A competency evidenced only by
    the skills list is "unverified_claim".
  * "supports" must be copied exactly from that competency's evidence_signals,
    naming which signal the quote shows.
- Statuses and scores:
  * "demonstrated": specific, relevant evidence. Score 1-5.
  * "partial": evidence exists but scope, ownership or outcome is missing. Score 1-5.
  * "unverified_claim": claimed (e.g. skills list) but not described. score=null, at least one evidence item.
  * "not_evidenced": nothing relevant. score=null, evidence=[].
- Confidence (low|medium|high) reflects evidence quality, not the person.
- Do not compute an overall score or a recommendation; the system does that.
- Provide exactly three interview questions. Each must be behavioral ("Tell me
  about a time...", "Walk me through...") and must NOT contain any competency
  name, so the candidate cannot mirror the rubric. Tie each to a specific claim
  or evidence gap. "competency" must be a rubric competency name or "{CLAIM_COMPETENCY}".
- Return valid JSON only, in this shape:
{{
 "candidate_id":"string",
 "competencies":[{{"name":"string","weight":number,"score":number|null,
   "evidence_status":"demonstrated|partial|unverified_claim|not_evidenced",
   "confidence":"low|medium|high",
   "evidence":[{{"quote":"exact profile line text","supports":"exact evidence signal"}}],
   "what_is_missing":["string"],"assessment":"string"}}],
 "interview_questions":[{{"competency":"string","question":"string",
   "why_this_question":"string","what_to_listen_for":["string"]}}]
}}
"""


class AgentError(Exception):
    pass


# ---------------------------------------------------------------- inputs

def load_json(path: str | Path) -> Any:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def validate_inputs(rubric: dict, candidates: list) -> None:
    if not isinstance(rubric, dict) or not rubric.get("role_title"):
        raise AgentError("Rubric must contain role_title.")
    comps = rubric.get("competencies")
    if not isinstance(comps, list) or not comps:
        raise AgentError("Rubric must contain a non-empty competencies list.")
    seen, total = set(), 0.0
    for c in comps:
        name = c.get("name")
        if not name:
            raise AgentError("Every rubric competency must have a non-empty name.")
        if name in seen:
            raise AgentError(f"Duplicate competency name in rubric: {name}")
        seen.add(name)
        w = float(c.get("weight", 0))
        if w <= 0:
            raise AgentError(f"Competency '{name}' must have a positive weight.")
        total += w
        if not c.get("evidence_signals"):
            raise AgentError(f"Competency '{name}' needs at least one evidence_signal.")
        q = c.get("interview_question", "")
        if not q:
            raise AgentError(f"Competency '{name}' needs a behavioral interview_question.")
        if name.lower() in q.lower():
            raise AgentError(f"interview_question for '{name}' must not name the competency.")
        if not c.get("listen_for"):
            raise AgentError(f"Competency '{name}' needs a non-empty listen_for list.")
    if abs(total - 1.0) > 0.001:
        raise AgentError(f"Competency weights must sum to 1.0 (currently {total:.3f}).")
    if not any(c.get("must_have") for c in comps):
        print("WARNING: rubric has no must-have competencies.", file=sys.stderr)
    if not isinstance(candidates, list) or not candidates:
        raise AgentError("Candidates input must be a non-empty JSON array.")
    ids = set()
    for c in candidates:
        for field in ("id", "name", "current_role", "summary"):
            if not c.get(field):
                raise AgentError(f"Candidate record is missing required field: {field}")
        if c["id"] in ids:
            raise AgentError(f"Duplicate candidate id: {c['id']}")
        ids.add(c["id"])


def profile_segments(candidate: dict) -> list[tuple[str, str]]:
    """The profile as (field, line) pairs. Quotes must sit inside one line."""
    segs: list[tuple[str, str]] = []
    if candidate.get("summary"):
        segs.append(("summary", str(candidate["summary"])))
    for field in ("experience", "highlights", "skills"):
        for item in candidate.get(field) or []:
            if item:
                segs.append((field, str(item)))
    return segs


def profile_text(candidate: dict) -> str:
    return "\n".join(text for _, text in profile_segments(candidate))


def locate_quote(quote: str, segments: list[tuple[str, str]]) -> str | None:
    """Field of the first narrative line containing the quote, else skills, else None."""
    found = [field for field, text in segments if quote in text]
    for field in found:
        if field in NARRATIVE_FIELDS:
            return field
    return found[0] if found else None


def word_count(text: str) -> int:
    return len(re.findall(r"[\w][\w'/.-]*", text))


# ------------------------------------------------------- shared calculations

def compute_summary(rows: list[dict], rubric: dict) -> dict:
    """Coverage, overall score and guidance. Always computed in code, never by the model."""
    must = {c["name"] for c in rubric["competencies"] if c.get("must_have")}
    coverage = weighted = 0.0
    for r in rows:
        if r["score"] is not None:
            coverage += float(r["weight"])
            weighted += float(r["score"]) * float(r["weight"])
    coverage_pct = round(coverage * 100, 1)
    overall = round(weighted / coverage, 2) if coverage_pct >= COVERAGE_GATE_PCT and coverage > 0 else None
    unmet = [r["name"] for r in rows if r["name"] in must and r["evidence_status"] != "demonstrated"]

    if overall is None:
        rec = "Hold"
        why = ("Too little documented evidence to calibrate fairly. Hold means gather more "
               "job-related information (e.g. a recruiter screen), not reject.")
    elif unmet:
        rec = "Focus"
        why = ("Must-have competencies not yet demonstrated in the profile: " + "; ".join(unmet)
               + ". Cover these first in the interview before weighing anything else.")
    elif overall >= ADVANCE_MIN_SCORE and coverage_pct >= ADVANCE_MIN_COVERAGE_PCT:
        rec = "Advance"
        why = ("Profile evidence covers the rubric well and every must-have is demonstrated; "
               "run the structured interview and validate the claims.")
    else:
        rec = "Focus"
        why = "Run a focused interview on the evidence gaps and validate claimed scope and outcomes."
    return {
        "overall_weighted_score": overall,
        "evidence_coverage_pct": coverage_pct,
        "must_haves_not_demonstrated": unmet,
        "recommendation": rec,
        "recommendation_rationale": why,
    }


def tenure_flag(rubric: dict, candidate: dict) -> list[dict]:
    tenure = candidate.get("avg_tenure_months")
    threshold = rubric.get("tenure_context_prompt_below_months")
    if isinstance(tenure, (int, float)) and isinstance(threshold, (int, float)) and tenure < threshold:
        return [{
            "type": "context_to_clarify",
            "severity": "info",
            "note": (f"Average tenure is listed as {tenure} months. If relevant, invite the candidate to "
                     "give context on career moves. This did not affect scores or guidance."),
        }]
    return []


def finalize(rubric: dict, candidate: dict, rows: list[dict], flags: list[dict],
             questions: list[dict], mode: str, limitations: list[str]) -> dict:
    result = {"candidate_id": candidate["id"], "candidate_name": candidate["name"]}
    result.update(compute_summary(rows, rubric))
    result.update({
        "competencies": rows,
        "verification_flags": flags + tenure_flag(rubric, candidate),
        "interview_questions": questions,
        "evaluation_mode": mode,
        "limitations": limitations,
    })
    return result


# ------------------------------------------------------------- demo mode

def phrase_pattern(phrase: str) -> re.Pattern:
    """Whole-word match, optional plural: 'SLO' matches 'SLOs' but not 'slow'."""
    return re.compile(r"(?<![A-Za-z0-9])" + re.escape(phrase) + r"(?:s|es)?(?![A-Za-z0-9])", re.I)


def behavioral_question(comp: dict, why: str) -> dict:
    return {
        "competency": comp["name"],
        "question": comp["interview_question"],
        "why_this_question": why,
        "what_to_listen_for": list(comp["listen_for"]),
    }


def claim_question(claim: str) -> dict:
    return {
        "competency": CLAIM_COMPETENCY,
        "question": (f"You mention: \u201c{claim.rstrip('.')}.\u201d Walk me through it: what was the starting point, "
                     "what did you personally do, how was the result measured, and what did you trade off?"),
        "why_this_question": "Validates a specific achievement stated in the profile.",
        "what_to_listen_for": [
            "Baseline and how the result was measured",
            "Individual contribution versus team result",
            "Trade-offs, timeframe and attribution",
        ],
    }


def build_questions(rubric: dict, rows: list[dict], candidate: dict) -> list[dict]:
    comps = {c["name"]: c for c in rubric["competencies"]}
    highlights = [h for h in candidate.get("highlights") or [] if h]
    gaps = [r for r in rows if r["evidence_status"] != "demonstrated"]
    gaps.sort(key=lambda r: (not comps[r["name"]].get("must_have", False), -r["weight"]))
    gap_slots = 2 if highlights else 3   # keep one slot to validate a stated achievement

    questions, used = [], set()
    for r in gaps[:gap_slots]:
        status_text = {"not_evidenced": "absent", "partial": "incomplete",
                       "unverified_claim": "only a listed skill"}[r["evidence_status"]]
        must = " (must-have)" if comps[r["name"]].get("must_have") else ""
        questions.append(behavioral_question(
            comps[r["name"]],
            f"Profile evidence for this area{must} is {status_text}. The question is behavioral and does "
            "not name the competency, so the answer reflects experience rather than rubric wording."))
        used.add(r["name"])
    for claim in highlights:
        if len(questions) >= 3:
            break
        questions.append(claim_question(claim))
    for c in sorted(rubric["competencies"], key=lambda c: -float(c["weight"])):
        if len(questions) >= 3:
            break
        if c["name"] not in used:
            questions.append(behavioral_question(
                c, "Probes the depth behind evidence already in the profile."))
            used.add(c["name"])
    return questions[:3]


def demo_assess(rubric: dict, candidate: dict) -> dict:
    """Keyword-matching test harness. Not an assessment of competence."""
    segments = profile_segments(candidate)
    rows, flags = [], []
    for comp in rubric["competencies"]:
        phrases = comp.get("demo_phrases", [])
        patterns = [(p, phrase_pattern(p)) for p in phrases]
        quotable_hits: dict[str, list[str]] = {}   # narrative line -> phrases found in it
        skill_hits: list[tuple[str, str]] = []
        for field, text in segments:
            found = [p for p, pat in patterns if pat.search(text)]
            if not found:
                continue
            if field == "skills":
                skill_hits += [(p, text) for p in found]
            elif word_count(text) >= MIN_QUOTE_WORDS:
                quotable_hits[text] = found
        narrative_phrases = sorted({p for ps in quotable_hits.values() for p in ps}, key=phrases.index)
        must_have = bool(comp.get("must_have"))

        if narrative_phrases:
            score = round(min(5.0, 2.5 + 2.5 * len(narrative_phrases) / max(1, len(phrases))), 1)
            status = "demonstrated" if score >= 4.0 else "partial"
            ranked = sorted(quotable_hits.items(), key=lambda kv: -len(kv[1]))[:3]
            evidence = [{"quote": text, "source_field": locate_quote(text, segments),
                         "supports": "demo keyword match: " + ", ".join(found)} for text, found in ranked]
            assessment = "Keyword signal found in a described responsibility or achievement; verify scope, ownership and outcome."
        elif skill_hits:
            score, status = None, "unverified_claim"
            evidence = [{"quote": text, "source_field": "skills", "supports": "listed skill only: " + p}
                        for p, text in skill_hits[:3]]
            assessment = ("Appears only in the skills list, not in described work. Treated as a claim to "
                          "verify, not as scored evidence.")
            if must_have:
                flags.append({"type": "claim_to_verify", "severity": "review",
                              "note": f"Must-have '{comp['name']}' appears only as a listed skill. Ask for a concrete example."})
        else:
            score, status, evidence = None, "not_evidenced", []
            assessment = ("No configured keyword appears in the profile. This is not evidence that the "
                          "candidate lacks the competency.")
            if must_have:
                flags.append({"type": "missing_must_have", "severity": "review",
                              "note": (f"No profile evidence for must-have '{comp['name']}'. Clarify with the "
                                       "candidate; absence from a resume is not proof of inability.")})
        rows.append({
            "name": comp["name"],
            "weight": float(comp["weight"]),
            "must_have": must_have,
            "score": score,
            "evidence_status": status,
            "confidence": "medium" if status == "demonstrated" else "low",
            "evidence": evidence,
            "what_is_missing": [p for p in phrases if p not in narrative_phrases],
            "assessment": assessment,
        })

    return finalize(rubric, candidate, rows, flags, build_questions(rubric, rows, candidate),
                    "demo_keyword_harness", [
                        "Demo mode is a keyword-matching harness for testing the workflow. It does not assess competence.",
                        "It misses evidence phrased differently from the configured keywords and can credit keywords used in unrelated contexts.",
                        "A missing keyword is not evidence of missing competence.",
                        "Human review is required; this output must not be used for automated rejection.",
                    ])


# -------------------------------------------------------------- LLM mode

def llm_payload(rubric: dict, candidate: dict) -> dict:
    """Data minimisation: no name, no tenure, no demo keywords sent to the model."""
    rubric_out = {
        "role_title": rubric["role_title"],
        "competencies": [{k: c[k] for k in ("name", "weight", "must_have", "definition", "evidence_signals") if k in c}
                         for c in rubric["competencies"]],
    }
    cand_out = {k: candidate[k] for k in ("id", "current_role", "summary", "experience", "highlights", "skills")
                if k in candidate}
    return {"rubric": rubric_out, "candidate": cand_out}


def call_llm(rubric: dict, candidate: dict) -> dict:
    api_key = os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise AgentError("LLM_API_KEY (or OPENAI_API_KEY) is not set. Use --mode demo, or configure the LLM adapter.")
    endpoint = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint += "/chat/completions"
    payload = {
        "model": os.getenv("LLM_MODEL", "gpt-4o-mini"),
        "temperature": 0.1,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(llm_payload(rubric, candidate), ensure_ascii=False)},
        ],
    }
    req = urllib.request.Request(
        endpoint, data=json.dumps(payload).encode(), method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as response:
            body = json.loads(response.read().decode("utf-8"))
        raw = json.loads(body["choices"][0]["message"]["content"])
    except (urllib.error.URLError, KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
        raise AgentError(f"LLM request failed or returned invalid JSON: {exc}") from exc

    validate_llm_result(raw, rubric, candidate)
    segments = profile_segments(candidate)
    must = {c["name"] for c in rubric["competencies"] if c.get("must_have")}
    rows, flags = [], []
    for item in raw["competencies"]:
        evidence = [{"quote": e["quote"], "source_field": locate_quote(e["quote"], segments), "supports": e["supports"]}
                    for e in item["evidence"]]
        rows.append({**{k: item[k] for k in ("name", "score", "evidence_status", "confidence", "assessment")},
                     "weight": float(item["weight"]), "must_have": item["name"] in must, "evidence": evidence,
                     "what_is_missing": list(item.get("what_is_missing") or [])})
        if item["name"] in must and item["evidence_status"] == "not_evidenced":
            flags.append({"type": "missing_must_have", "severity": "review",
                          "note": f"No profile evidence for must-have '{item['name']}'. Clarify with the candidate."})
        elif item["name"] in must and item["evidence_status"] == "unverified_claim":
            flags.append({"type": "claim_to_verify", "severity": "review",
                          "note": f"Must-have '{item['name']}' is claimed but not described. Ask for a concrete example."})
    return finalize(rubric, candidate, rows, flags, raw["interview_questions"], "llm", [
        "LLM output requires human review and source verification.",
        "Must not be used for automated rejection.",
    ])


def validate_llm_result(result: dict, rubric: dict, candidate: dict) -> None:
    """Rejects responses that break identity, rubric, evidence or question rules."""
    if not isinstance(result, dict):
        raise AgentError("LLM response must be a JSON object.")
    if result.get("candidate_id") != candidate["id"]:
        raise AgentError("LLM response candidate_id does not match input.")

    comps = {c["name"]: c for c in rubric["competencies"]}
    returned = result.get("competencies")
    if not isinstance(returned, list) or len(returned) != len(comps):
        raise AgentError("LLM response must include exactly one result per rubric competency.")
    segments = profile_segments(candidate)
    seen = set()
    for item in returned:
        if not isinstance(item, dict):
            raise AgentError("Each competency entry must be an object.")
        name = item.get("name")
        if name not in comps:
            raise AgentError(f"LLM returned unknown competency name: {name}")
        if name in seen:
            raise AgentError(f"LLM returned duplicate competency: {name}")
        seen.add(name)
        weight = item.get("weight")
        if isinstance(weight, bool) or not isinstance(weight, (int, float)) or abs(float(weight) - float(comps[name]["weight"])) > 0.001:
            raise AgentError(f"LLM weight mismatch for competency '{name}'.")
        if item.get("confidence") not in {"low", "medium", "high"}:
            raise AgentError(f"LLM returned invalid confidence for '{name}'.")
        status = item.get("evidence_status")
        if status not in EVIDENCE_STATUSES:
            raise AgentError(f"LLM returned invalid evidence_status for '{name}'.")
        score = item.get("score")
        if status in SCORED_STATUSES:
            if isinstance(score, bool) or not isinstance(score, (int, float)) or not 1 <= score <= 5:
                raise AgentError(f"'{name}' ({status}) needs a numeric score between 1 and 5.")
        elif score is not None:
            raise AgentError(f"'{name}' ({status}) must have score=null.")

        evidence = item.get("evidence")
        if not isinstance(evidence, list):
            raise AgentError(f"'{name}' evidence must be a list.")
        signals = set(comps[name]["evidence_signals"])
        narrative_ok = False
        for e in evidence:
            if not isinstance(e, dict) or not isinstance(e.get("quote"), str) or not e["quote"].strip():
                raise AgentError(f"'{name}' evidence items need a non-empty quote.")
            field = locate_quote(e["quote"], segments)
            if field is None:
                raise AgentError(f"Evidence quote for '{name}' is not copied exactly from a single profile line.")
            if e.get("supports") not in signals:
                raise AgentError(f"Evidence for '{name}' must name one of its evidence_signals in 'supports'.")
            if field in NARRATIVE_FIELDS:
                if word_count(e["quote"]) < MIN_QUOTE_WORDS:
                    raise AgentError(f"Evidence quote for '{name}' is shorter than {MIN_QUOTE_WORDS} words.")
                narrative_ok = True
        if status == "not_evidenced" and evidence:
            raise AgentError(f"not_evidenced competency '{name}' cannot have evidence.")
        if status in SCORED_STATUSES and not narrative_ok:
            raise AgentError(f"Scored competency '{name}' needs a quote from summary, experience or highlights; "
                             "the skills list alone cannot support a score.")
        if status == "unverified_claim" and not evidence:
            raise AgentError(f"unverified_claim competency '{name}' must cite the claimed text.")

    questions = result.get("interview_questions")
    if not isinstance(questions, list) or len(questions) != 3:
        raise AgentError("LLM must return exactly three interview questions.")
    allowed = set(comps) | {CLAIM_COMPETENCY}
    texts = set()
    for q in questions:
        if not isinstance(q, dict) or not q.get("question") or not q.get("why_this_question"):
            raise AgentError("Each interview question needs non-empty question and why_this_question.")
        if q.get("competency") not in allowed:
            raise AgentError(f"Interview question competency must be a rubric competency or '{CLAIM_COMPETENCY}'.")
        if not isinstance(q.get("what_to_listen_for"), list) or not q["what_to_listen_for"]:
            raise AgentError("Each interview question needs a non-empty what_to_listen_for list.")
        lowered = q["question"].lower()
        for cname in comps:
            if cname.lower() in lowered:
                raise AgentError(f"Interview question names the competency '{cname}'; questions must be behavioral.")
        if lowered in texts:
            raise AgentError("Interview questions must be distinct.")
        texts.add(lowered)


# --------------------------------------------------------------- report

def md_cell(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def render_report(rubric: dict, results: list[dict], mode: str) -> str:
    lines = [
        f"# TA Calibration Brief \u2014 {rubric['role_title']}",
        f"_Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} \u00b7 Mode: {mode}_",
        "",
        "> **Human review required.** This is interview preparation, not a hiring or rejection decision. "
        "Missing resume evidence is not proof of missing ability.",
    ]
    if mode == "demo":
        lines += ["", "> **Demo mode:** results come from keyword matching and exist to show the workflow. "
                      "They are not an assessment of the candidates."]
    lines += [
        "",
        "## Candidates (listed in submission order \u2014 this is not a ranking)",
        "",
        "| Candidate | Evidence coverage | Must-haves demonstrated | Guidance |",
        "|---|---:|---:|---|",
    ]
    for r in results:
        must_total = sum(1 for c in r["competencies"] if c.get("must_have"))
        must_ok = must_total - len(r["must_haves_not_demonstrated"])
        lines.append(f"| {md_cell(r['candidate_name'])} | {r['evidence_coverage_pct']:.1f}% | "
                     f"{must_ok}/{must_total} | **{r['recommendation']}** |")

    for r in results:
        overall = (f"{r['overall_weighted_score']:.2f}/5 (over the {r['evidence_coverage_pct']:.0f}% of the rubric with evidence)"
                   if r["overall_weighted_score"] is not None else "not calculated \u2014 too little evidence")
        lines += [
            "", f"## {md_cell(r['candidate_name'])}",
            f"**Guidance:** {r['recommendation']} \u2014 {r['recommendation_rationale']}",
            "",
            f"**Evidence coverage:** {r['evidence_coverage_pct']:.1f}% \u00b7 **Weighted score:** {overall}",
            "", "### Competency assessment", "",
            "| Competency | Weight | Score | Evidence status | Evidence (source) | To clarify |",
            "|---|---:|---:|---|---|---|",
        ]
        for c in r["competencies"]:
            name = c["name"] + (" \u2605" if c.get("must_have") else "")
            score = f"{c['score']}/5" if c["score"] is not None else "\u2014"
            ev = "<br>".join(f"\u201c{md_cell(e['quote'])}\u201d ({e.get('source_field')})" for e in c["evidence"]) \
                or "No evidence in supplied profile"
            missing = md_cell(", ".join(c.get("what_is_missing") or [])) or "\u2014"
            lines.append(f"| {md_cell(name)} | {c['weight']:.0%} | {score} | {c['evidence_status']} | {ev} | {missing} |")
        lines += ["", "\u2605 = must-have", "", "### Verification and context flags"]
        lines += [f"- **{f['type']} ({f['severity']}):** {f['note']}" for f in r["verification_flags"]] or ["- None."]
        lines += ["", "### Interview questions"]
        for i, q in enumerate(r["interview_questions"], 1):
            lines += [
                f"{i}. **{q['question']}**",
                f"   - Area (for the interviewer, not the candidate): {q['competency']}",
                f"   - Why: {q['why_this_question']}",
                f"   - Listen for: {'; '.join(q['what_to_listen_for'])}",
            ]
        lines += ["", "### Review note",
                  "Validate evidence directly with the candidate. Do not use this report as the sole basis for a hiring decision."]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="TA Calibration & Structured Interview Brief Agent")
    parser.add_argument("--rubric", default="examples/role_rubric.json")
    parser.add_argument("--candidates", default="examples/candidates.json")
    parser.add_argument("--out-md", default="examples/calibrated_interview_brief.md")
    parser.add_argument("--out-json", default="examples/calibrated_scores.json")
    parser.add_argument("--mode", choices=["demo", "llm"], default="demo")
    args = parser.parse_args()
    try:
        rubric = load_json(args.rubric)
        candidates = load_json(args.candidates)
        validate_inputs(rubric, candidates)
        assess = demo_assess if args.mode == "demo" else call_llm
        results = [assess(rubric, c) for c in candidates]
        for p in (args.out_json, args.out_md):
            Path(p).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out_json).write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        Path(args.out_md).write_text(render_report(rubric, results, args.mode), encoding="utf-8")
        print(f"Generated briefs for {len(results)} candidate profiles in {args.mode} mode.")
        print(f"JSON: {args.out_json}\nMarkdown: {args.out_md}")
        if args.mode == "demo":
            print("NOTE: demo mode is a keyword-matching harness, not an assessment of competence.")
        return 0
    except (AgentError, OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
