# TA Calibration & Structured Interview Brief Agent (prototype, v5)

A human-in-the-loop prototype for Talent Acquisition. Given a weighted competency rubric and candidate profiles, it produces, for each candidate, a record of which competencies the profile actually evidences (with the exact lines quoted), what is missing, and three behavioral interview questions aimed at the gaps and at claims worth checking.

It does not make hiring decisions. Its guidance labels (`Advance`, `Focus`, `Hold`) are about how to prepare the interview, and a person owns every decision.

All candidate data in `examples/` is synthetic.

## What this prototype does and does not show

| | Status |
|---|---|
| Workflow, output format and safeguards (evidence rules, must-have handling, coverage gate, tenure neutrality, behavioral questions) | Implemented and covered by 23 automated tests |
| Demo mode (`--mode demo`) | A **keyword-matching test harness**. It shows the workflow end to end without an API key. It does **not** assess competence: it misses evidence phrased differently from its keywords and can credit keywords used in unrelated contexts. |
| LLM mode (`--mode llm`) | Where the real assessment would happen. Validation logic is tested with mocked responses; **it has not yet been run against a live model on real profiles.** |
| Agreement with human recruiters | Not yet measured. `evaluate.py` is the harness for doing so (see below). |
| Reduction in interviewer bias or prep time | Not yet measured. These are hypotheses for a pilot, not results. |

## How it works

```
resume (.txt / .pdf) ──ingest.py──▶ candidates.json ─┐
                                                     ├─▶ agent.py ─▶ calibrated_scores.json
                        role_rubric.json ────────────┘             calibrated_interview_brief.md
                                                                          │
                   blind human scores (evaluation/human_scores.json) ─────┴─▶ evaluate.py ─▶ agreement report
```

### Evidence rules
- A quote must be copied exactly from **one line** of the profile (a summary, experience, highlight or skill entry). Quotes stitched across lines are rejected.
- A quote that supports a score must come from summary, experience or highlights and have at least 5 words. A bare keyword is not evidence.
- A competency that appears **only in the skills list** is `unverified_claim`: it gets no score, does not count toward coverage, and triggers a question.
- In LLM mode, every quote must name which of the competency's `evidence_signals` it supports.
- Absent evidence is `not_evidenced`, never a low score.

### Guidance rules (always computed in code, never by the model)
- **Hold** — evidence covers less than 60% of the rubric weight. No overall score is shown. Hold means "gather more information," not "reject."
- **Focus** — any must-have competency is not demonstrated, or the evidence is mixed. The rationale lists the must-haves to cover first.
- **Advance** — coverage ≥ 80%, weighted score ≥ 4.0, and every must-have demonstrated.

The overall score is averaged over the competencies that have evidence, so it is always shown next to its coverage. The candidate overview is listed in submission order and deliberately not sorted, so the brief does not read as a shortlist.

### Interview questions
Each rubric competency carries a behavioral `interview_question` and `listen_for` guide written by the hiring team. Questions never name the competency (the rubric validator and LLM validator both enforce this), so candidates can't simply echo the rubric. One slot is kept for validating a stated achievement when the profile has one.

## Quickstart

Python 3.10+, standard library only.

```bash
python3 agent.py --mode demo                 # writes examples/calibrated_scores.json and .md
python3 -m unittest discover -s tests -v     # 23 tests
```

### Adding a real resume
```bash
python3 ingest.py path/to/resume.pdf --id CAND-201 --name "Full Name" --role "Current Title" \
        --avg-tenure-months 20 --append examples/candidates.json
```
Parsing is heuristic (section headings and wrapped lines). **Check the generated record before running the agent**; quotes in the brief can only be as accurate as this conversion. PDF support needs `pdftotext` (poppler-utils); scanned PDFs need OCR first. Tenure is entered by a recruiter, not parsed from dates.

### LLM mode
```bash
export LLM_API_KEY="..."  LLM_BASE_URL="https://api.openai.com/v1"  LLM_MODEL="gpt-4o-mini"
python3 agent.py --mode llm
```
Before anything is sent, the candidate's name and tenure are removed and only the rubric fields the model needs are included. Responses that break any evidence, schema or question rule are rejected. Read `RISKS.md` before using real candidate data.

### Measuring agreement with recruiters
```bash
python3 evaluate.py --make-template          # evaluation/human_scores.json, one row per candidate per reviewer
# reviewers fill it in WITHOUT seeing the agent output
python3 evaluate.py                          # evaluation/agreement_report.md
```
Reports guidance agreement, Cohen's kappa, score differences per competency, competencies where only one side found evidence, and the specific cases to discuss. Below ~20 profiles the numbers are indicative only.

## Project structure
```text
agent.py          calibration engine, LLM adapter, validator, report renderer
ingest.py         resume (.txt/.pdf) → candidate record
evaluate.py       agent vs. blind human calibration
RISKS.md          data protection, fairness testing and regulatory notes
SUBMISSION.md     short description for the internal proposal
examples/         synthetic rubric, candidates, sample resume and generated outputs
evaluation/       blank human scoring template
tests/            23 unit tests (demo rules, LLM validator, mocked API call, evaluation, ingestion)
```

## Known limitations
- Demo-mode keywords decide the demo results; the synthetic profiles partly use rubric wording, which flatters the demo.
- LLM mode is unvalidated on live models; one invalid response stops the batch (no retry yet).
- The ingestion parser expects conventional section headings.
- No adverse-impact testing has been done (see `RISKS.md`).
