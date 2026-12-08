import copy
import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import agent  # noqa: E402
import evaluate  # noqa: E402
import ingest  # noqa: E402


def load():
    return agent.load_json(ROOT / "examples/role_rubric.json"), agent.load_json(ROOT / "examples/candidates.json")


def valid_llm_payload(rubric, candidate):
    """A response that satisfies every validator rule."""
    quote = candidate["experience"][0]
    comps = [{
        "name": c["name"], "weight": c["weight"], "score": 4.0, "evidence_status": "demonstrated",
        "confidence": "medium", "evidence": [{"quote": quote, "supports": c["evidence_signals"][0]}],
        "what_is_missing": [], "assessment": "Supported by profile text.",
    } for c in rubric["competencies"]]
    return {
        "candidate_id": candidate["id"],
        "competencies": comps,
        "interview_questions": [
            {"competency": rubric["competencies"][0]["name"], "question": "Tell me about a system you redesigned.",
             "why_this_question": "Depth", "what_to_listen_for": ["Trade-offs"]},
            {"competency": rubric["competencies"][1]["name"], "question": "Tell me about a disagreement across teams.",
             "why_this_question": "Gap", "what_to_listen_for": ["Alignment"]},
            {"competency": agent.CLAIM_COMPETENCY, "question": "Walk me through the latency reduction.",
             "why_this_question": "Claim", "what_to_listen_for": ["Baseline"]},
        ],
    }


def comp_row(result, name_start):
    return next(c for c in result["competencies"] if c["name"].startswith(name_start))


class DemoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rubric, cls.candidates = load()

    def test_inputs_valid(self):
        agent.validate_inputs(self.rubric, self.candidates)

    def test_rubric_question_naming_competency_is_rejected(self):
        rubric = copy.deepcopy(self.rubric)
        c = rubric["competencies"][0]
        c["interview_question"] = f"Tell me about {c['name']}."
        with self.assertRaises(agent.AgentError):
            agent.validate_inputs(rubric, self.candidates)

    def test_missing_evidence_gives_hold_not_low_score(self):
        cand = dict(self.candidates[0], summary="A profile with no matching evidence.",
                    experience=[], highlights=[], skills=[])
        r = agent.demo_assess(self.rubric, cand)
        self.assertTrue(all(c["score"] is None for c in r["competencies"]))
        self.assertIsNone(r["overall_weighted_score"])
        self.assertEqual(r["recommendation"], "Hold")

    def test_tenure_does_not_change_score(self):
        a = dict(self.candidates[0], avg_tenure_months=40)
        b = dict(self.candidates[0], avg_tenure_months=4)
        ra, rb = agent.demo_assess(self.rubric, a), agent.demo_assess(self.rubric, b)
        self.assertEqual(ra["overall_weighted_score"], rb["overall_weighted_score"])
        self.assertEqual(ra["recommendation"], rb["recommendation"])
        self.assertTrue(any(f["type"] == "context_to_clarify" for f in rb["verification_flags"]))

    def test_keywords_match_whole_words_only(self):
        """Regression: 'slo' inside 'slow' and 'aws' inside 'laws' used to count as evidence."""
        cand = {"id": "X", "name": "X", "current_role": "Paralegal",
                "summary": "Paralegal who drafts laws and fixed slow review processes for a firm.",
                "experience": [], "highlights": [], "skills": []}
        r = agent.demo_assess(self.rubric, cand)
        self.assertEqual(comp_row(r, "Observability")["evidence_status"], "not_evidenced")
        self.assertEqual(comp_row(r, "Data Modeling")["evidence_status"], "not_evidenced")
        self.assertEqual(r["recommendation"], "Hold")

    def test_quotes_are_full_profile_lines(self):
        cand = self.candidates[0]
        segments = agent.profile_segments(cand)
        for c in agent.demo_assess(self.rubric, cand)["competencies"]:
            for e in c["evidence"]:
                if c["score"] is not None:
                    self.assertIn(e["quote"], [t for _, t in segments])
                    self.assertGreaterEqual(agent.word_count(e["quote"]), agent.MIN_QUOTE_WORDS)
                    self.assertNotEqual(e["source_field"], "skills")

    def test_skills_list_alone_is_unverified_not_scored(self):
        cand = {"id": "X", "name": "X", "current_role": "Engineer",
                "summary": "Engineer who enjoys building useful tools for teams.",
                "experience": [], "highlights": [], "skills": ["Kubernetes", "AWS"]}
        row = comp_row(agent.demo_assess(self.rubric, cand), "Data Modeling")
        self.assertEqual(row["evidence_status"], "unverified_claim")
        self.assertIsNone(row["score"])

    def test_must_have_not_demonstrated_blocks_advance(self):
        rows = [{"name": c["name"], "weight": c["weight"], "score": 5.0,
                 "evidence_status": "demonstrated"} for c in self.rubric["competencies"]]
        self.assertEqual(agent.compute_summary(rows, self.rubric)["recommendation"], "Advance")
        must = next(r for r in rows if any(c["name"] == r["name"] and c["must_have"] for c in self.rubric["competencies"]))
        must["evidence_status"] = "partial"
        summary = agent.compute_summary(rows, self.rubric)
        self.assertEqual(summary["recommendation"], "Focus")
        self.assertIn(must["name"], summary["must_haves_not_demonstrated"])

    def test_questions_never_name_a_competency(self):
        names = [c["name"].lower() for c in self.rubric["competencies"]]
        for cand in self.candidates:
            qs = agent.demo_assess(self.rubric, cand)["interview_questions"]
            self.assertEqual(len(qs), 3)
            self.assertEqual(len({q["question"] for q in qs}), 3)
            for q in qs:
                self.assertFalse(any(n in q["question"].lower() for n in names), q["question"])

    def test_report_keeps_input_order(self):
        results = [agent.demo_assess(self.rubric, c) for c in self.candidates]
        report = agent.render_report(self.rubric, results, "demo")
        positions = [report.index(f"| {c['name']} |") for c in self.candidates]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("not a ranking", report)


class LLMValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rubric, cls.candidates = load()
        cls.cand = cls.candidates[0]

    def check_rejects(self, mutate):
        payload = valid_llm_payload(self.rubric, self.cand)
        mutate(payload)
        with self.assertRaises(agent.AgentError):
            agent.validate_llm_result(payload, self.rubric, self.cand)

    def test_accepts_valid_payload(self):
        agent.validate_llm_result(valid_llm_payload(self.rubric, self.cand), self.rubric, self.cand)

    def test_rejects_invented_quote(self):
        self.check_rejects(lambda p: p["competencies"][0]["evidence"][0].update(quote="I managed 500 people across regions"))

    def test_rejects_keyword_sized_quote(self):
        self.check_rejects(lambda p: p["competencies"][0]["evidence"][0].update(quote="microservices"))

    def test_rejects_quote_stitched_across_lines(self):
        stitched = self.cand["experience"][0] + "\n" + self.cand["experience"][1]
        self.check_rejects(lambda p: p["competencies"][0]["evidence"][0].update(quote=stitched))

    def test_rejects_score_backed_only_by_skills(self):
        self.check_rejects(lambda p: p["competencies"][0].update(evidence=[{"quote": "Kubernetes",
                           "supports": self.rubric["competencies"][0]["evidence_signals"][0]}]))

    def test_rejects_unknown_signal(self):
        self.check_rejects(lambda p: p["competencies"][0]["evidence"][0].update(supports="Is a great culture fit"))

    def test_rejects_score_on_unverified_claim(self):
        self.check_rejects(lambda p: p["competencies"][0].update(evidence_status="unverified_claim"))

    def test_rejects_weight_or_name_mismatch(self):
        self.check_rejects(lambda p: p["competencies"][0].update(weight=0.99))
        self.check_rejects(lambda p: p["competencies"][0].update(name="Invented Competency"))

    def test_rejects_question_that_names_competency(self):
        name = self.rubric["competencies"][0]["name"]
        self.check_rejects(lambda p: p["interview_questions"][0].update(question=f"Give an example of {name}."))

    def test_call_llm_minimises_data_and_computes_aggregates(self):
        captured = {}
        response_body = {"choices": [{"message": {"content": json.dumps(valid_llm_payload(self.rubric, self.cand))}}]}

        class FakeResponse(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout):
            captured["body"] = json.loads(req.data.decode())
            return FakeResponse(json.dumps(response_body).encode())

        with mock.patch.dict("os.environ", {"LLM_API_KEY": "test"}), \
                mock.patch("agent.urllib.request.urlopen", fake_urlopen):
            result = agent.call_llm(self.rubric, self.cand)

        sent = captured["body"]["messages"][1]["content"]
        self.assertNotIn(self.cand["name"], sent)
        self.assertNotIn("avg_tenure_months", sent)
        self.assertEqual(result["candidate_name"], self.cand["name"])
        self.assertEqual(result["evidence_coverage_pct"], 100.0)
        self.assertEqual(result["overall_weighted_score"], 4.0)
        self.assertEqual(result["recommendation"], "Advance")


class EvaluateTests(unittest.TestCase):
    def test_kappa_and_agreement(self):
        results = [
            {"candidate_id": "A", "recommendation": "Advance", "competencies": [{"name": "X", "score": 4.0}]},
            {"candidate_id": "B", "recommendation": "Focus", "competencies": [{"name": "X", "score": None}]},
        ]
        human = [
            {"candidate_id": "A", "reviewer": "r1", "recommendation": "Advance", "competency_scores": {"X": 2.0}},
            {"candidate_id": "B", "reviewer": "r1", "recommendation": "Hold", "competency_scores": {"X": 3.0}},
        ]
        rep = evaluate.compare(results, human)
        self.assertEqual(rep["guidance_agreement_pct"], 50.0)
        self.assertEqual(rep["competency_mean_abs_diff"]["X"], 2.0)
        self.assertEqual(rep["competency_evidence_mismatches"]["X"], 1)
        self.assertEqual(evaluate.cohen_kappa([("Advance", "Advance"), ("Hold", "Hold")]), 1.0)

    def test_unfilled_rows_are_skipped(self):
        results = [{"candidate_id": "A", "recommendation": "Advance", "competencies": []}]
        rep = evaluate.compare(results, evaluate.make_template(results, 1))
        self.assertEqual(rep["pairs_compared"], 0)
        self.assertEqual(len(rep["skipped"]), 1)


class IngestTests(unittest.TestCase):
    def test_sample_resume_parses_and_runs(self):
        text = (ROOT / "examples/sample_resume.txt").read_text(encoding="utf-8")
        cand, _ = ingest.parse_resume_text(text, "CAND-201", "Sample", "Platform Engineer")
        self.assertEqual(len(cand["experience"]), 3)
        self.assertIn("9k requests per second", cand["experience"][0])   # wrapped line re-joined
        self.assertIn("Kafka", cand["skills"])
        rubric, _ = load()
        agent.validate_inputs(rubric, [cand])
        self.assertEqual(len(agent.demo_assess(rubric, cand)["interview_questions"]), 3)


if __name__ == "__main__":
    unittest.main()
