# TA Calibration & Structured Interview Brief Agent — Independent AI Prototype

**Problem.** Interview preparation is repetitive, and unstructured resume walkthroughs make it hard to compare candidates consistently or to make sure must-have competencies are actually tested.

**What the prototype does.** Given a weighted competency rubric and candidate profiles, it produces a per-candidate brief: which competencies the profile evidences (quoting the exact lines), which must-haves are not yet demonstrated, and three behavioral interview questions targeted at those gaps and at claims worth checking. Missing information is marked `not_evidenced` rather than scored low, a skill that only appears in a skills list is treated as a claim to verify, and the output is interview-preparation guidance (`Advance`, `Focus`, `Hold`). A person makes every hiring decision.

**Inputs.** A rubric (`role_rubric.json`: weights summing to 100%, must-have flags, evidence signals, a behavioral question per competency) and candidate profiles, which can be generated from plain-text or PDF resumes with `ingest.py`.

**Outputs.** `calibrated_scores.json` (per-competency status, score, quotes and the signal each supports, coverage, flags, questions) and `calibrated_interview_brief.md` for interviewers.

**How it is built.** Python standard library only. The LLM only judges individual competencies; coverage, the overall score and the guidance label are computed in code. Every model response is checked: quotes must be copied from a single profile line, be at least five words, name the rubric signal they support, and cannot come from the skills list alone; questions must be behavioral and must not name the competency. Candidate names and tenure are not sent to the model. An offline demo mode runs the full workflow using keyword matching so it can be shown without an API key. 23 automated tests cover these rules.

**What has and hasn't been shown.** The workflow and safeguards work and are tested. The demo's keyword matching is a stand-in and does not assess competence. LLM mode has been tested with mocked responses but not yet on a live model with real profiles. The prototype includes `evaluate.py` to compare its output against blind recruiter calibration, and `RISKS.md` covers data protection (LGPD), fairness testing and regulatory considerations.

**Proposed next step.** A small, consented pilot: run LLM mode on ~20 past profiles for one role, compare with blind calibration by two recruiters, check outcome rates for adverse impact, and measure interview-prep time saved. Decide on wider use based on those results.
