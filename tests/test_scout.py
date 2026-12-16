import argparse
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from xs_paper_flow import portfolio, scout, screen
from xs_paper_flow.common import load, save


class ScoutTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.survey = self.root / "seed.md"
        self.survey.write_text(
            "| **ABC** | HPCA | L2 | +9% | small | ★ | **P0** | [ref](https://doi.org/10.1234/X) |\n#### 1. ABC — *Test Cache Replacement*\n"
        )
        self.args = argparse.Namespace(
            survey=self.survey,
            query=[],
            since="2025-01-01",
            until="2026-12-14",
            limit=25,
            reviews=None,
            out=self.root / "catalog.json",
        )

    def test_survey_and_dedup(self):
        r = scout.survey(self.survey)[0]
        self.assertEqual(r["title"], "Test Cache Replacement")
        self.assertEqual(len(scout.merge([r, dict(r, title="Other", urls=["https://doi.org/10.1234/x"])])), 1)
        self.assertEqual(
            len(
                scout.merge(
                    [r, dict(r, title="Test: Cache Replacement!", urls=["https://arxiv.org/abs/123"])]
                )[0]["urls"]
            ),
            2,
        )

    def test_search_filter(self):
        import io

        items = [
            {
                "DOI": "10.1234/x",
                "title": [title],
                "published": {"date-parts": [[2026]]},
                "container-title": ["International Symposium on Computer Architecture (ISCA)"],
            }
            for title in ("CPU Branch Prediction", "Quantum Branch Prediction", "GPU Mapping")
        ]
        with patch(
            "urllib.request.urlopen",
            return_value=io.BytesIO(json.dumps(dict(message=dict(items=items))).encode()),
        ):
            self.assertEqual(len(scout.crossref("prediction", "2025-01-01", "2026-12-14", 10)), 1)

    def test_partial_error(self):
        self.args.query = ["x"]
        self.args.since = self.args.until = "2026-12-14"
        self.args.limit = 3
        with patch.object(scout, "crossref", side_effect=OSError("offline")), self.assertRaises(ValueError):
            scout.discover(self.args)
        self.assertEqual(len(load(self.args.out)["papers"]), 1)
        self.assertTrue(load(self.args.out)["errors"])

    def test_resume_protects_experiment(self):
        scout.discover(self.args)
        a = argparse.Namespace(catalog=self.args.out, out=self.root / "tasks", pick=["ABC"], baseline=None)
        q = scout.prepare(a)
        f = Path(load(q["queue"])["tasks"][0]["experiment"])
        cfg = load(f)
        self.assertFalse(cfg["agent_auto_accept"])
        save(f, dict(cfg, goal="preserve"))
        scout.prepare(a)
        self.assertEqual(load(f)["goal"], "preserve")
        save(f, dict(cfg, title="incompatible"))
        with self.assertRaises(ValueError):
            scout.prepare(a)

    def test_no_unknown_pick_or_path_escape(self):
        scout.discover(self.args)
        a = argparse.Namespace(
            catalog=self.args.out, out=self.root / "tasks", pick=["missing"], baseline=None
        )
        with self.assertRaises(ValueError):
            scout.prepare(a)
        obj = load(a.catalog)
        obj["papers"][0]["id"] = "../x"
        save(a.catalog, obj)
        a.pick = None
        with self.assertRaises(ValueError):
            scout.prepare(a)

    def test_incomplete_cohort(self):
        with self.assertRaises(ValueError):
            portfolio.checked_points(dict(points=[], population=[]))

    def test_collect_full_exploration_before_finalize(self):
        folder = self.root / "abc"
        exp = folder / "experiment.json"
        queue = self.root / "queue.json"
        save(queue, dict(tasks=[dict(id="abc", experiment=str(exp))]))
        save(exp, dict(paper_id="abc", title="ABC", variants={"on": {"observer_counters": ["hits"]}}))
        save(folder / "off/functional_equivalence.json", dict(passed=True, candidate_run_id="off"))
        save(folder / "off/eval_ledger.json", dict(run_id="off"))
        save(folder / "on/funnel/tier3_audit.json", dict(full_signoff=True))
        papers = [dict(id="abc", name="ABC")]
        self.assertEqual(
            scout.completed_cohorts(queue, papers),
            [dict(mechanism="ABC", experiment=str(folder), variants=["on"], counter="hits")],
        )
        save(folder / "on/audit_verdict.json", dict(full_signoff=False))
        self.assertEqual(scout.completed_cohorts(queue, papers), [])

    def test_screen_rejects_unverified_control(self):
        exp = self.root / "experiment"
        save(exp / "experiment.json", dict(baseline_variant="off"))
        for name in [
            "control/impl_manifest",
            "off/impl_manifest",
            "off/eval_ledger",
            "control/eval_ledger",
            "control/audit_verdict",
            "off/functional_equivalence",
        ]:
            save(exp / (name + ".json"), dict(passed=False))
        with patch.object(screen.runner, "evaluate") as evaluate, self.assertRaises(ValueError):
            screen.screen(dict(experiment=str(exp), control="control"), self.root, 1)
        evaluate.assert_not_called()

    def test_no_measured_gain_from_unverified_claim(self):
        scout.discover(self.args)
        args = argparse.Namespace(
            catalog=self.args.out,
            scores=self.root / "scores.json",
            out=self.root / "report.md",
            screen=None,
        )
        portfolio.summarize([], args.scores)
        portfolio.report(args)
        self.assertNotIn("+9%", args.out.read_text())
        self.assertIn("未测", args.out.read_text())

    def test_review_receipt_is_evidence_only(self):
        from xs_paper_flow.common import sha256
        from xs_paper_flow.scout_review import collect

        task = self.root / "abc"
        run = task / "scout_review"
        exp = task / "experiment.json"
        src = self.root / "source"
        queue = self.root / "queue.json"
        src.write_text("support")
        save(exp, dict(paper_id="abc", title="A", paper="source", baseline_ledger=str(src)))
        save(queue, dict(tasks=[dict(id="abc", experiment=str(exp))]))
        self.assertEqual(collect(queue)["abc"]["status"], "queued")
        save(
            run / "inputs.json",
            dict(
                host="test",
                paper_id="abc",
                sources={str(src): sha256(src)},
                baseline_sha256=sha256(src),
                experiment_sha256=sha256(exp),
            ),
        )
        self.assertEqual(collect(queue)["abc"]["status"], "unconfirmed")
        save(run / "invocation.json", dict(returncode=1))
        self.assertEqual(collect(queue)["abc"]["status"], "failed")
        for f in ("prompt.md", "response.schema.json"):
            (run / f).write_text("support")
        save(
            run / "invocation.json", dict(returncode=0, prompt_sha256=sha256(src), schema_sha256=sha256(src))
        )
        result = dict(
            role="paper_analyst",
            status="completed",
            finding="feasible",
            evidence=["src"],
            difficulty="unknown",
            next_step="test",
            ppa="unknown",
            limitations=[],
            agent_auto_accept=False,
        )
        save(run / "response.json", result)
        self.assertEqual(collect(queue)["abc"]["status"], "analyzed")
        save(run / "response.json", dict(result, agent_auto_accept=True))
        with self.assertRaises(ValueError):
            collect(queue)
        save(run / "response.json", result)
        src.write_text("changed")
        with self.assertRaises(ValueError):
            collect(queue)

    def test_campaign_offline_and_no_implicit_agent(self):
        scout.discover(self.args)
        config = self.root / "campaign.json"
        save(config, {})
        args = argparse.Namespace(
            offline=True, out=self.root, config=config, run_screen=False, review_count=0, implement_count=0
        )
        with patch.object(scout.orchestrator, "call_agent") as call:
            self.assertEqual(scout.cycle(args)["tasks"], 1)
            self.assertTrue((self.root / "report.md").is_file())
            self.assertEqual(scout.cycle(args)["tasks"], 1)
            call.assert_not_called()
