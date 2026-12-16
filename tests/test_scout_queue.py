import errno
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from xs_paper_flow import scout, scout_queue as queue, scout_recovery as recovery
from xs_paper_flow.common import load, save


class ImplementationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        for module in (queue, scout):
            override = patch.object(module, "ROOT", root)
            override.start()
            self.addCleanup(override.stop)
        self.path = root / "experiments" / "tasks" / "queue.json"
        self.keys = ["one", "two", "three"]
        self.reviews = {k: dict(status="queued") for k in self.keys}
        tasks = []
        for k in self.keys:
            exp = self.path.parent / k / "experiment.json"
            save(exp, dict(paper_id=k, title=k, experiment_dir=str(exp.parent)))
            tasks.append(dict(id=k, experiment=str(exp)))
        save(self.path, dict(tasks=tasks))

    def dispatch(self, worker, retry=(), limit=3):
        return queue.dispatch(self.path, self.keys, self.reviews, limit, retry, worker)

    def worker(self, exp, run):
        if exp.parent.name == "two":
            raise RuntimeError("unavailable")
        save(run / "invocation.json", dict(returncode=0))
        save(
            run / "response.json",
            dict(
                role="gem5_implementer",
                agent_auto_accept=False,
                status="blocked" if exp.parent.name == "one" else "completed",
            ),
        )

    def test_unknown_block_and_adapter_exception_stop_even_after_restart(self):
        calls = self.dispatch(self.worker)
        self.assertEqual([r["status"] for r in calls], ["blocked"])
        self.assertEqual(load(self.path.parent / "implementations.json"), queue.snapshot(self.path))
        self.assertTrue(self.dispatch(self.worker)[0]["held"])
        self.assertFalse((self.path.parent / "two" / queue.NAME).exists())
        self.assertEqual(
            queue.dispatch(self.path, ["two", "three"], self.reviews, 2, [], self.worker)[0]["status"],
            "failed",
        )
        self.assertFalse((self.path.parent / "three" / queue.NAME).exists())

    def test_build_error_repairs_same_paper_before_advancing(self):
        order = []

        def build(exp, run):
            key = exp.parent.name
            order.append(key)
            self.worker(self.path.parent / "three" / "experiment.json", run)
            if key == "one":
                good = len(order) == 2
                if good:
                    self.assertEqual(load(run / "repair.json")["kind"], "build")
                save(
                    exp.parent / str(len(order)) / "build.json",
                    dict(complete=good, returncode=0 if good else 2),
                )

        calls = queue.dispatch(self.path, ["one", "three"], self.reviews, 3, [], build)
        self.assertFalse(queue.outstanding(calls))
        self.assertEqual(order, ["one", "one", "three"])
        self.assertEqual([r.get("action") for r in calls], ["repair", "done", "done"])
        self.assertTrue((Path(calls[0]["run"]) / "decision.json").exists())

    def test_budget_exhaustion_preserves_unresolved_build(self):
        def build(exp, run):
            self.worker(exp, run)
            save(
                exp.parent / "build.json", dict(complete=True, returncode=0, unit_tests=[dict(returncode=1)])
            )

        calls = self.dispatch(build, limit=2)
        self.assertEqual([(r["id"], r["action"]) for r in calls], [("one", "repair")] * 2)
        self.assertTrue(self.dispatch(build)[0]["held"])
        self.assertFalse((self.path.parent / "two" / queue.NAME).exists())

    def test_wrong_slice_and_fake_terminal_cannot_clear_difftest(self):
        folder = self.path.parent / "one"
        point = dict(id="gcc/1", status="failed", difftest_failures=1)
        save(folder / "a/eval_ledger.json", dict(variant="on", points=[point]))
        bogus = dict(point, status="success", difftest_failures=0, returncode=0, cycles=50, instructions=100)
        save(folder / "b/eval_ledger.json", dict(variant="on", points=[bogus]))
        save(folder / "c/eval_ledger.json", dict(variant="off", points=[bogus]))
        calls = self.dispatch(self.worker, limit=2)
        self.assertEqual([r["id"] for r in calls], ["one", "one"])
        self.assertEqual(calls[-1]["action"], "repair")
        self.assertIn("point:on:gcc/1", recovery.evidence(folder)[0])

    def test_resource_shortage_holds_without_relaunch(self):
        def resource(exp, run):
            self.worker(exp, run)
            save(run / "response.json", dict(load(run / "response.json"), failure_kind="resource"))

        calls = self.dispatch(resource)
        self.assertEqual([r["action"] for r in calls], ["hold"])

    def test_only_evidenced_external_block_can_defer(self):
        def source(exp, run):
            self.worker(exp, run)
            save(
                run / "response.json",
                dict(
                    load(run / "response.json"),
                    failure_kind="source_unavailable",
                    diagnosis="publisher denied access",
                    evidence=["lookup.log"],
                ),
            )

        self.assertEqual([r["id"] for r in self.dispatch(source)], ["one", "two"])

    def test_budget_and_review_gate(self):
        self.reviews["one"]["status"] = "blocked"
        calls = self.dispatch(self.worker, limit=1)
        self.assertEqual([r["id"] for r in calls], ["one"])
        self.assertEqual([r["status"] for r in queue.snapshot(self.path)["tasks"]], ["queued"] * 3)

    def test_live_and_unknown_are_not_replayed(self):
        for k in ("one", "two"):
            run = self.path.parent / k / queue.NAME
            run.mkdir()
            if k == "one":
                (run / "codex.pid").write_text(str(os.getpid()))
        self.assertEqual(self.dispatch(self.worker, self.keys)[0]["status"], "running")

    def test_interrupted_requires_explicit_retry(self):
        run = self.path.parent / "one" / queue.NAME
        run.mkdir()
        (run / "codex.pid").write_text("123")
        with patch.object(queue.os, "kill", side_effect=ProcessLookupError):
            self.assertEqual(queue.latest(run.parent / "experiment.json")["status"], "interrupted")
            self.assertTrue(self.dispatch(self.worker)[0]["held"])
            self.assertEqual(self.dispatch(self.worker, ["one"])[0]["attempt"], 2)

    def test_lock_and_scope(self):
        with self.assertRaises(ValueError):
            self.dispatch(self.worker, ["other"])
        with self.assertRaises(ValueError):
            queue.dispatch(self.path, [], self.reviews, 1, [], self.worker)

        def attempt(exp, run):
            with self.assertRaisesRegex(RuntimeError, "already running"):
                self.dispatch(self.worker)
            self.worker(exp, run)

        self.assertEqual(len(self.dispatch(attempt, limit=1)), 1)
        data = load(self.path)
        data["tasks"][0]["experiment"] = data["tasks"][1]["experiment"]
        save(self.path, data)
        with self.assertRaises(ValueError):
            self.dispatch(self.worker)

    def test_cli_dispatch_holds_unknown_failure(self):
        cfg = self.path.parent / "campaign.json"
        save(cfg, dict(implement_ids=["one", "three"]))

        def call(role, prompt, root, run, response_schema):
            self.assertIn("failure_kind", response_schema["required"])
            self.worker(run.parent / "experiment.json", run)

        with patch.object(scout.orchestrator, "call_agent", side_effect=call) as agent:
            rc = scout.cli(
                ["dispatch", "--queue", str(self.path), "--config", str(cfg), "--implement-count", "2"]
            )
            self.assertEqual((rc, agent.call_count), (1, 1))
            self.assertEqual(
                [r["status"] for r in queue.snapshot(self.path)["tasks"]], ["blocked", "queued", "queued"]
            )

    def test_retry_transient_start_only_before_agent_output(self):
        exp = self.path.parent / "one" / "experiment.json"
        run = exp.parent / queue.NAME
        run.mkdir()
        err = BlockingIOError(errno.EAGAIN, "cannot spawn")
        for output, count in (("", 2), ("tool started", 1)):
            (run / "events.log").write_text(output)
            with (
                patch.object(scout.orchestrator, "call_agent", side_effect=err) as call,
                patch.object(scout.time, "sleep"),
            ):
                with self.assertRaises(BlockingIOError):
                    scout.implement_task(exp, run)
                self.assertEqual(call.call_count, count)

    def test_retry_prioritized_and_invalid_response_is_failure(self):
        run = self.path.parent / "three" / queue.NAME
        save(run / "invocation.json", dict(returncode=1))

        def invalid(exp, out):
            self.worker(exp, out)
            save(out / "response.json", dict(role="other", status="completed", agent_auto_accept=True))

        first = self.dispatch(invalid, ["three"], 1)[0]
        self.assertEqual((first["id"], first["attempt"], first["status"]), ("three", 2, "failed"))

    def test_cycle_reports_hold_without_skipping(self):
        root = self.path.parent.parent
        cfg = root / "campaign.json"
        save(cfg, dict(implement_ids=self.keys))
        papers = []
        for key in self.keys:
            folder = self.path.parent / key
            url = f"https://example.org/{key}"
            exp = folder / "experiment.json"
            save(exp, dict(load(exp), paper=url))
            (folder / "ai_task.md").write_text("test")
            papers.append(
                dict(
                    name=key,
                    title=key,
                    id=key,
                    priority="P1",
                    target="cache",
                    urls=[url],
                    test="test",
                    risk="unknown",
                    difficulty="unknown",
                )
            )
        save(root / "catalog.json", dict(papers=papers, errors=[]))
        with patch.object(scout, "implement_task", side_effect=self.worker) as worker:
            code = scout.cli(
                ["cycle", "--config", str(cfg), "--out", str(root), "--implement-count", "3", "--offline"]
            )
        self.assertEqual((code, worker.call_count), (1, 1))
        self.assertTrue((root / "report.md").is_file())
        self.assertEqual(
            [r["status"] for r in queue.snapshot(self.path)["tasks"]], ["blocked", "queued", "queued"]
        )
