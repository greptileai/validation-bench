import csv
import json
import shutil
import tempfile
import unittest
from collections import Counter
from dataclasses import replace
from fractions import Fraction
from itertools import combinations, product
from pathlib import Path

from validation_bench_judge.judge import JudgeOptions, run_judge_stage
from validation_bench_judge.metrics import aggregate
from validation_bench_judge.select_cli import select
from validation_bench_judge.selection import Candidate, decide, margin

if __package__:
    from .test_judge import CLAUDE, CODEX, FakeJob, answer
else:
    from test_judge import CLAUDE, CODEX, FakeJob, answer


class SelectionTest(unittest.TestCase):
    def test_published_claude_sweep_without_strict_precision(self):
        # Strict matches aren't in this CSV. Start with the widest possible
        # precision interval and reveal a row's final credit only on request.
        path = Path(__file__).resolve().parents[2] / "results/claude-5.6.csv"
        candidates, credit = [], {}
        with path.open(encoding="utf-8") as f:
            for row in csv.DictReader(f):
                name = f"{row['Model']} {row['Effort']}"
                hits = int(row["P0 and P1 found"])
                issues = int(row["P0 and P1 total"])
                total = int(row["Total comments"])
                candidates.append(Candidate(Path(name), name, hits, issues, total, 0, Counter(unknown=total)))
                credit[Path(name)] = int(row["Credited comments"])

        def replay(group):
            live = {c.job: c for c in group}
            opened = []
            while True:
                winner, job = decide(list(live.values()))
                if not job:
                    return winner, opened
                self.assertNotIn(job, opened)
                opened.append(job)
                live[job] = replace(live[job], credited=credit[job], pending=Counter())

        winner, opened = replay(candidates)
        self.assertEqual(winner.reviewer, "Opus 5.6 High")
        self.assertNotIn(winner.job, opened[:2])
        self.assertEqual(len(opened), 6)
        self.assertEqual({p.name for p in credit.keys() - set(opened)}, {"Sonnet 5.6 Low", "Opus 5.6 Low"})

        # Every subset of two or more configurations, including close sweeps
        # where stopping early is impossible. Check against the original metric.
        scores = {}
        for c in candidates:
            reward = {
                "found_p1": c.hits,
                "issues_p1": c.issues,
                "comments": c.comments,
                "matched_comments": 0,
                "judged_true_positives": credit[c.job],
                "unjudged_comments": 0,
            }
            scores[c.job] = aggregate([reward])["f1"]
        groups = revealed = full = 0
        for size in range(2, len(candidates) + 1):
            for group in combinations(candidates, size):
                winner, opened = replay(group)
                self.assertEqual(winner.job, max((c.job for c in group), key=scores.get))
                groups += 1
                revealed += len(opened)
                full += len(group)
        self.assertEqual((groups, revealed, full), (247, 764, 1016))

    def test_shared_verdict_can_certify_overlapping_intervals(self):
        a = Candidate(Path("one"), "A", 4, 5, 8, 4, Counter("xxyz"))
        b = Candidate(Path("one"), "B", 3, 5, 8, 4, Counter("xyyz"))
        self.assertLess(a.lower, b.upper)
        self.assertEqual(margin(a, b), Fraction(2, 57))
        self.assertEqual(decide([b, a]), (a, None))
        b.job = Path("two")
        self.assertEqual(margin(a, b), a.lower - b.upper)
        self.assertEqual(decide([a, b]), (None, a.job))

    def test_against_every_completion_of_two_shared_claims(self):
        def scores(c):
            for x, y in product(range(2), repeat=2):
                reward = {
                    "issues_p1": c.issues,
                    "found_p1": c.hits,
                    "matched_comments": c.credited,
                    "comments": c.comments,
                    "judged_true_positives": x * c.pending["x"] + y * c.pending["y"],
                    "unjudged_comments": 0,
                }
                yield aggregate([reward])["f1"]

        rows = [
            Candidate(Path("run"), str(h), h, 3, 6, 2, Counter(x=x, y=y))
            for h, x, y in product(range(4), range(3), range(3))
        ]
        for a, b in product(rows, repeat=2):
            if a is b:
                continue
            gaps = [left - right for left, right in zip(scores(a), scores(b))]
            self.assertAlmostEqual(float(margin(a, b)), min(gaps))
            expected = a if min(gaps) > 1e-12 else b if max(gaps) < -1e-12 else None
            self.assertIs(decide([a, b])[0], expected)

    def test_no_tie_break_or_undefined_f1(self):
        a = Candidate(Path("one"), "A", 3, 5, 8, 4, Counter())
        b = Candidate(Path("two"), "B", 3, 5, 8, 3, Counter("x"))
        self.assertEqual(a.lower, b.upper)
        self.assertEqual(decide([a, b]), (None, b.job))
        b.credited = 4
        b.pending.clear()
        self.assertEqual(decide([a, b]), (None, None))
        for h, n, c, m in [(0, 1, 3, 0), (0, 0, 1, 1), (0, 1, 0, 0)]:
            with self.assertRaisesRegex(ValueError, "undefined"):
                Candidate(Path("job"), "A", h, n, c, m, Counter()).score(0)

    def test_many_repeated_multiplicities(self):
        shared = Counter({str(i): 1 for i in range(1000)})
        a = Candidate(Path("run"), "A", 5, 7, 1700, 700, shared)
        b = Candidate(Path("run"), "B", 3, 7, 1700, 700, shared)
        self.assertEqual(margin(a, b), min(a.score(i) - b.score(i) for i in range(1001)))


class PlannerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fake = FakeJob(Path(tmp.name))
        truth = self.fake.task / "tests/ground_truth.json"
        truth.parent.mkdir()
        truth.write_text(json.dumps({"issues": [{"severity": "P1"}] * 10}))

    def trial(self, job, name, hits, bodies):
        comments = [("a.py", 1, body) for body in bodies]
        reward = {
            "issues_p0": 0,
            "found_p0": 0,
            "issues_p1": 10,
            "found_p1": hits,
            "comments": hits + len(bodies),
            "matched_comments": hits,
        }
        self.fake.trial(job, name, name, comments, reward)
        return self.fake.jobs / job

    def judge(self, job, answers):
        options = JudgeOptions(self.fake.jobs, job.name, run=self.fake.harbor(answers), harbor=["offline"])
        run_judge_stage(options, log=lambda _: None)
        run = self.fake.jobs / self.fake.calls[-1]["job_name"]
        count = len(list(run.glob("*/result.json")))
        summary = {"finished_at": "done", "n_total_trials": count, "stats": {"n_retries": 0}}
        (run / "result.json").write_text(json.dumps(summary))
        return run

    def test_replay_rejects_costs_hidden_by_retry_or_resume(self):
        job = self.trial("run", "A", 8, ["x"])
        self.trial("run", "B", 7, ["x"])
        votes = {"x": answer()}
        run = self.judge(job, {CLAUDE: votes, CODEX: votes})
        summary = json.loads((run / "result.json").read_text())
        summary["stats"]["n_retries"] = 1
        (run / "result.json").write_text(json.dumps(summary))
        with self.assertRaisesRegex(ValueError, "without retries"):
            select([(job, 1)], self.fake.tasks, replay=True)
        self.assertEqual(select([(job, 1)], self.fake.tasks)["winner"]["reviewer"], "A")
        for path in run.glob("*/result.json"):
            trial = json.loads(path.read_text())
            trial["agent_result"] = {"cost_usd": 0.25}
            path.write_text(json.dumps(trial))
        summary["stats"] = {"n_retries": 0, "cost_usd": 0.75}
        (run / "result.json").write_text(json.dumps(summary))
        with self.assertRaisesRegex(ValueError, "recorded judge usage"):
            select([(job, 1)], self.fake.tasks, replay=True)

    def test_real_batches_and_cold_replay(self):
        jobs = []
        for name, hits, count in [("a", 9, 9), ("b", 7, 31), ("c", 5, 32)]:
            jobs.append((self.trial(name, name, hits, [str(i) for i in range(count)]), 1))
        a = jobs[0][0]
        first = select(jobs, self.fake.tasks)
        self.assertEqual(first["remaining_trials"], 14)
        self.assertEqual(first["next_job"], str(a))
        votes = {i: answer() for i in map(str, range(32))}
        self.judge(a, {CLAUDE: votes, CODEX: votes})
        stopped = select(jobs, self.fake.tasks)
        self.assertEqual(stopped["winner"]["reviewer"], "a")
        self.assertEqual(stopped["remaining_trials"], 12)
        with self.assertRaisesRegex(ValueError, "original batch"):
            select(jobs, self.fake.tasks, replay=True)
        for job, _ in jobs[1:]:
            self.judge(job, {CLAUDE: votes, CODEX: votes})
        self.assertEqual(select(jobs, self.fake.tasks)["winner"], stopped["winner"])
        replay = select(jobs, self.fake.tasks, replay=True)["replay"]
        self.assertEqual(replay["opened"], [str(a)])
        self.assertEqual(replay["selected"]["trials"], 2)
        self.assertEqual(replay["skipped"]["trials"], 12)
        self.assertIsNone(replay["full"]["cost_usd"])
        for path in self.fake.jobs.glob("*-judge-0/*/result.json"):
            result = json.loads(path.read_text())
            result["agent_result"] = {"cost_usd": 0.25, "n_input_tokens": 50}
            path.write_text(json.dumps(result))
        before = {p: p.read_bytes() for p in self.fake.jobs.rglob("*") if p.is_file()}
        replay = select(jobs, self.fake.tasks, replay=True)["replay"]
        self.assertEqual(replay["full"]["cost_usd"], 3.5)
        self.assertEqual(replay["skipped"]["cost_usd"], 3)
        self.assertEqual(replay["selected"]["n_input_tokens"], 100)
        self.assertIsNone(replay["full"]["n_output_tokens"])
        self.assertEqual(before, {p: p.read_bytes() for p in self.fake.jobs.rglob("*") if p.is_file()})
        first_result = next(self.fake.jobs.glob("a-judge-0/*/result.json"))
        result = json.loads(first_result.read_text())
        result["agent_result"]["cost_usd"] = None
        first_result.write_text(json.dumps(result))
        replay = select(jobs, self.fake.tasks, replay=True)["replay"]
        self.assertIsNone(replay["full"]["cost_usd"])
        self.assertIsNone(replay["selected"]["cost_usd"])
        self.assertEqual(replay["skipped"]["cost_usd"], 3)
        verdicts = first_result.parent / "verifier/judgments.json"
        saved = json.loads(verdicts.read_text())
        saved["judgments"][0]["real"] = False
        verdicts.write_text(json.dumps(saved))
        with self.assertRaisesRegex(ValueError, "disagree"):
            select(jobs, self.fake.tasks, replay=True)

    def test_shared_claims_partial_cache_and_veto(self):
        job = self.trial("run", "A", 8, ["x", "x", "y", "z"])
        self.trial("run", "B", 6, ["x", "y", "y", "z"])
        jobs = [(job, 1)]
        first = select(jobs, self.fake.tasks)
        self.assertEqual(first["remaining_trials"], 2)
        self.judge(job, {CLAUDE: {"x": answer(), "y": answer(on_diff=False), "z": answer(severity="p3")}})
        partial = select(jobs, self.fake.tasks)
        self.assertEqual(partial["remaining_trials"], 1)
        self.assertEqual([c["pending_comments"] for c in partial["candidates"]], [2, 1])
        self.assertEqual(partial["candidates"][0]["lower"], first["candidates"][0]["lower"])
        self.assertEqual(partial["winner"]["reviewer"], "A")

    def test_incomplete_panel_and_corrupt_counts(self):
        job = self.trial("run", "A", 8, ["x"])
        self.trial("run", "B", 6, ["y"])
        with self.assertRaisesRegex(ValueError, "attempts"):
            select([(job, 2)], self.fake.tasks)
        with self.assertRaisesRegex(ValueError, "repeated"):
            select([(job, 1), (job, 1)], self.fake.tasks)
        (job / "A/verifier/grading.json").write_text('{"unmatchedComments":[]}')
        with self.assertRaisesRegex(ValueError, "comment counts"):
            select([(job, 1)], self.fake.tasks)

    def test_missing_reviewer_and_interrupted_cache(self):
        job = self.trial("run", "A", 8, ["x"])
        (job / "config.json").write_text('{"agents":[{},{}]}')
        with self.assertRaisesRegex(ValueError, "configured agent"):
            select([(job, 1)], self.fake.tasks)
        self.trial("run", "B", 7, ["x"])
        self.judge(job, {CLAUDE: {"x": answer()}})
        result = next(self.fake.jobs.glob("run-judge-0/*/result.json"))
        for invalid in [
            {"exception_info": {"exception_type": "CancelledError"}},
            {"verifier_result": {"rewards": None}},
            {"verifier_result": {"rewards": {"judged_claims": 1}}, "reward_valid": False},
        ]:
            result.write_text(json.dumps({"finished_at": "x", **invalid}))
            with self.assertRaisesRegex(ValueError, "incomplete judge trial"):
                select([(job, 1)], self.fake.tasks)
        self.assertTrue(result.exists())

    def test_same_coordinates_different_labels(self):
        job = self.trial("run", "A", 8, ["x"])
        self.trial("run", "B", 7, ["y"])
        tasks = self.fake.tasks.with_name("other")
        shutil.copytree(self.fake.tasks, tasks)
        truth = tasks / self.fake.task.name / "tests/ground_truth.json"
        labels = json.loads(truth.read_text())
        labels["issues"][0]["issueId"] = "other"
        truth.write_text(json.dumps(labels))
        with self.assertRaisesRegex(ValueError, "ground truth"):
            select([(job, 1)], tasks)

    def test_multiple_attempts_and_carry_over(self):
        job = self.trial("run", "A", 8, ["x"])
        self.trial("run", "B", 7, ["x"])
        for name in ("A", "B"):
            carry = self.trial("run-carry-0", name, 6, ["x"])
            (carry / name).rename(carry / f"{name}-retry")
        result = select([(job, 2)], self.fake.tasks)
        self.assertEqual(result["remaining_trials"], 2)
        self.assertEqual(result["winner"]["reviewer"], "A")
        self.assertEqual([c["pending_comments"] for c in result["candidates"]], [2, 2])
