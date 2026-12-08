# Risks, data protection and fairness

This is a prototype. Nothing here is legal advice; HR, legal and the data protection officer should review any pilot before real candidate data is used.

## 1. Where candidate data goes

| Step | Data | Location | Notes |
|---|---|---|---|
| Ingestion | Full resume text | Local machine running `ingest.py` | Resume files should stay in the ATS / approved storage, not in this repo (`.gitignore` should cover any working folder). |
| Demo mode | Candidate JSON | Local only | No network calls. |
| LLM mode | Role, summary, experience, highlights, skills, candidate ID | External LLM provider | Name and tenure are removed before sending. Resume text can still contain personal details (employer names, locations), so this is minimisation, not anonymisation. |
| Outputs | Scores, quotes, guidance, questions | Local files | These are records about candidates and fall under the same retention and access rules as other interview notes. |

## 2. Data protection (LGPD)
Before using real profiles, confirm with legal and the DPO:
- **Legal basis and transparency.** Candidates are told that automated tools help prepare interviews, and what the tool does and doesn't do.
- **Right to review.** LGPD gives people the right to request review of decisions based solely on automated processing. The design keeps a human decision-maker, and that must stay true in practice, not just on paper.
- **International transfer and vendor terms.** An LLM provider outside Brazil means an international data transfer and a processor agreement. Prefer settings or contracts where inputs are not retained or used for training.
- **Retention and access.** Who can see the briefs, and when they are deleted.
- **Minimisation.** Send only what the assessment needs (the code already drops name and tenure).

## 3. Fairness and adverse-impact testing
The design avoids known bias sources (no protected attributes, tenure kept out of scoring, absent evidence not scored low, behavioral questions). That reduces risk but does not show the tool is fair. Specific risks:
- **Writing-style bias.** Candidates who describe their work in the same vocabulary as the rubric get more evidence credited, which can favour native-English, resume-coached or larger-company candidates.
- **Profile length.** Shorter resumes reach lower coverage and get Hold more often.
- **Automation bias.** Interviewers may defer to the guidance label.

Before a pilot:
1. Run `evaluate.py` against blind recruiter calibration on a representative set of profiles (aim for 20+).
2. With HR holding any demographic data separately, compare the rate of Advance / Focus / Hold across groups. A common screening heuristic is to investigate when one group's favourable-outcome rate is below 80% of the highest group's, but small samples make this unreliable, so treat it as a prompt for review rather than a test.
3. Check whether Hold rates differ by resume length or language.
4. Repeat whenever the rubric, prompt or model changes.

## 4. Regulatory context
AI used in recruitment is treated as high-risk in the EU AI Act, and Brazil's proposed AI framework (PL 2338/2023) has also treated employment uses as high-risk in its drafts. Its status should be checked with legal. Either way, expect requirements around human oversight, documentation, logging and bias testing. This prototype is built to make those easier (human decision, traceable quotes, deterministic aggregates, tests), but it does not satisfy them by itself.

## 5. Controls before any pilot
- [ ] Legal / DPO sign-off on data flow, LLM vendor and candidate notice
- [ ] Agreement report against blind human calibration reviewed with TA leads
- [ ] Adverse-impact comparison done and reviewed
- [ ] Interviewers briefed that guidance is preparation, not a verdict
- [ ] Decision on whether `Hold` candidates always get a human screen
- [ ] Logging of which model and prompt version produced each brief
