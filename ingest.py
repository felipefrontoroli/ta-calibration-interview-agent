#!/usr/bin/env python3
"""Turn a plain-text or PDF resume into a candidates.json record.

Heuristic and intentionally simple: it looks for section headings (Summary,
Experience, Achievements, Skills...) and joins lines that a PDF wrapped. A person
must check the resulting JSON before running the agent, because quotes in the
brief can only be as accurate as this conversion.

PDF support uses the `pdftotext` command (poppler-utils) if it is installed;
otherwise convert the PDF to text first.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

HEADINGS = {
    "summary": "summary", "profile": "summary", "about": "summary", "about me": "summary",
    "professional summary": "summary",
    "experience": "experience", "work experience": "experience", "professional experience": "experience",
    "employment": "experience", "employment history": "experience",
    "highlights": "highlights", "achievements": "highlights", "key achievements": "highlights",
    "accomplishments": "highlights",
    "skills": "skills", "technical skills": "skills", "core skills": "skills",
}
BULLET = re.compile(r"^\s*([\u2022\u25aa\u25cf\u00b7*\-\u2013]+)\s*")


class IngestError(Exception):
    pass


def read_resume(path: Path) -> str:
    if path.suffix.lower() == ".pdf":
        exe = shutil.which("pdftotext")
        if not exe:
            raise IngestError("pdftotext is not installed. Install poppler-utils, or convert the PDF to .txt first.")
        proc = subprocess.run([exe, "-layout", str(path), "-"], capture_output=True, text=True, timeout=60)
        if proc.returncode != 0 or not proc.stdout.strip():
            raise IngestError("Could not extract text from the PDF (it may be a scan that needs OCR).")
        return proc.stdout
    return path.read_text(encoding="utf-8")


def parse_resume_text(text: str, cand_id: str, name: str, role: str,
                      avg_tenure_months: float | None = None) -> tuple[dict, list[str]]:
    buckets: dict[str, list[str]] = {"summary": [], "experience": [], "highlights": [], "skills": []}
    warnings: list[str] = []
    section = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        key = line.lower().rstrip(":").strip()
        if key in HEADINGS:
            section = HEADINGS[key]
            continue
        has_bullet = bool(BULLET.match(line))
        line = BULLET.sub("", line).strip()
        if not line:
            continue
        target = section or "experience"
        if section is None:
            warnings.append(f"Line before any heading treated as experience: {line[:60]}")
        if target == "skills":
            buckets["skills"] += [s.strip() for s in re.split(r"[,;|]", line) if s.strip()]
        elif target == "summary":
            buckets["summary"].append(line)
        elif buckets[target] and not has_bullet and line[0].islower():
            buckets[target][-1] += " " + line          # wrapped continuation line
        else:
            buckets[target].append(line)

    summary = " ".join(buckets["summary"]).strip()
    if not summary:
        if not buckets["experience"]:
            raise IngestError("No summary or experience found; check the headings in the resume.")
        summary = buckets["experience"][0]
        warnings.append("No summary section; first experience line used as summary.")
    candidate = {
        "id": cand_id, "name": name, "current_role": role, "summary": summary,
        "experience": buckets["experience"], "highlights": buckets["highlights"], "skills": buckets["skills"],
    }
    if avg_tenure_months is not None:
        candidate["avg_tenure_months"] = avg_tenure_months
    return candidate, warnings


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("resume", type=Path)
    p.add_argument("--id", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--role", required=True, help="Current role/title as stated by the candidate")
    p.add_argument("--avg-tenure-months", type=float, help="Entered by a recruiter; not parsed from dates")
    p.add_argument("--append", type=Path, help="candidates.json to append to (otherwise prints JSON)")
    a = p.parse_args()
    try:
        candidate, warnings = parse_resume_text(read_resume(a.resume), a.id, a.name, a.role, a.avg_tenure_months)
        for w in warnings:
            print(f"WARNING: {w}", file=sys.stderr)
        if a.append:
            existing = json.loads(a.append.read_text(encoding="utf-8")) if a.append.exists() else []
            if any(c.get("id") == a.id for c in existing):
                raise IngestError(f"Candidate id {a.id} already exists in {a.append}.")
            existing.append(candidate)
            a.append.write_text(json.dumps(existing, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            print(f"Added {a.id} to {a.append}. Review the record before running the agent.")
        else:
            print(json.dumps(candidate, indent=2, ensure_ascii=False))
        return 0
    except (IngestError, OSError, subprocess.TimeoutExpired) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
