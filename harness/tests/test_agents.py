"""The agents' run() flows against a fake sandbox: the commands they issue, the files they read, the review.json
they write. Harbor is imported but nothing runs in a container."""

import asyncio
import json
import shlex
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from harbor.agents.installed.claude_code import ClaudeCode
from harbor.agents.installed.codex import Codex

from validation_bench import agents
from validation_bench.output import ReviewInfraError, encode_coordinates, pr_context

COORDS = {
    "repo": "acme/widgets",
    "pr": 7,
    "base_sha": "a" * 40,
    "head_sha": "b" * 40,
    "merge_base_sha": "c" * 40,
    "title": "T",
    "description": "D",
}
INSTRUCTION = encode_coordinates(COORDS) + "\nReview.\n"


class FakeEnvironment:
    def __init__(self, files: dict[str, str], found: str = ""):
        self.files, self.found, self.uploads, self.commands = files, found, {}, []

    async def download_file(self, source, target):
        if source not in self.files:
            raise FileNotFoundError(source)
        Path(target).write_text(self.files[source])

    async def upload_file(self, source, target):
        self.uploads[target] = Path(source).read_text()

    async def exec(self, command, **_):
        self.commands.append(command)
        return SimpleNamespace(stdout=self.found, stderr="", return_code=0)


def logs_dir() -> Path:
    path = Path(tempfile.mkdtemp()) / "jobs" / "trial__x" / "agent"
    path.mkdir(parents=True)
    return path


def run(coro):
    return asyncio.run(coro)


class ClaudeCodeReviewerTest(unittest.TestCase):
    def reviewer(self, **kwargs):
        return agents.ClaudeCodeReviewer(
            logs_dir(), model_name="anthropic/claude-opus-5-5", reasoning_effort="high", **kwargs
        )

    def test_review_then_findings_turn_then_review_json(self):
        calls = []

        async def fake_run(agent, instruction, environment, context):
            calls.append((instruction, agent._resume, agent.options.append_system_prompt))

        findings = {"comments": [{"file_path": "a.py", "start_line": 1, "end_line": 2, "severity": "P0", "body": "x"}]}
        env = FakeEnvironment({"/logs/agent/findings.json": json.dumps(findings)})
        agent = self.reviewer(review_level="high")
        with mock.patch.object(ClaudeCode, "run", fake_run):
            run(agent.run(INSTRUCTION, env, mock.Mock()))
        self.assertEqual(calls[0][0], "/code-review high --max-findings all greptile-base..HEAD")
        self.assertFalse(calls[0][1])
        self.assertEqual(calls[0][2], "The pull request under review.\nTitle: T\n\nDescription:\nD")
        self.assertTrue(calls[1][1])
        self.assertIn("Write every finding from your review to /logs/agent/findings.json as JSON", calls[1][0])
        self.assertFalse(agent._resume)
        review = json.loads(env.uploads["/logs/artifacts/review.json"])
        self.assertEqual(review["comments"][0]["severity"], "P0")
        self.assertEqual((review["repo"], review["pr"], review["head_sha"]), ("acme/widgets", 7, "b" * 40))
        self.assertEqual(review["agent"], "claude-code-high")

    def test_default_findings_limit(self):
        calls = []

        async def fake_run(agent, instruction, environment, context):
            calls.append(instruction)

        env = FakeEnvironment({"/logs/agent/findings.json": '{"comments": []}'})
        agent = self.reviewer(default_findings=True)
        with mock.patch.object(ClaudeCode, "run", fake_run):
            run(agent.run(INSTRUCTION, env, mock.Mock()))
        self.assertEqual(calls[0], "/code-review max greptile-base..HEAD")
        self.assertEqual(json.loads(env.uploads["/logs/artifacts/review.json"])["comments"], [])
        self.assertEqual(agent.to_agent_info().name, "claude-code-defaultfindings@anthropic/claude-opus-5-5")

    def test_missing_findings_is_an_infra_error(self):
        async def fake_run(*_):
            pass

        agent = self.reviewer()
        with mock.patch.object(ClaudeCode, "run", fake_run), self.assertRaises(ReviewInfraError):
            run(agent.run(INSTRUCTION, FakeEnvironment({}), mock.Mock()))


class ClaudeCodeJudgeTest(unittest.TestCase):
    GOOD = {"judgments": [{"id": "a", "real": False, "onDiff": True, "severity": "p2", "reasoning": "r"}]}

    def judge(self):
        return agents.ClaudeCodeJudge(logs_dir(), model_name="anthropic/claude-opus-5-5", reasoning_effort="high")

    def test_valid_output_needs_no_repair(self):
        calls = []

        async def fake_run(agent, instruction, environment, context):
            calls.append((instruction, agent._resume))

        env = FakeEnvironment({"/logs/artifacts/judgments.json": json.dumps(self.GOOD)})
        with mock.patch.object(ClaudeCode, "run", fake_run):
            run(self.judge().run(INSTRUCTION, env, mock.Mock()))
        self.assertEqual(calls, [("Review.", False)])

    def test_invalid_output_gets_one_resumed_turn(self):
        env = FakeEnvironment({"/logs/artifacts/judgments.json": '{"judgments": [{"id": "a"}]}'})
        calls = []

        async def fake_run(agent, instruction, environment, context):
            calls.append((instruction, agent._resume))
            if agent._resume:
                env.files["/logs/artifacts/judgments.json"] = json.dumps(self.GOOD)

        with mock.patch.object(ClaudeCode, "run", fake_run):
            run(self.judge().run(INSTRUCTION, env, mock.Mock()))
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[1][1])
        self.assertTrue(calls[1][0].startswith("/logs/artifacts/judgments.json is missing or invalid ("))
        self.assertIn("judgments.0.real: Field required", calls[1][0])
        self.assertNotIn("reasoning\": \"", calls[1][0])

    def test_still_invalid_after_repair_raises(self):
        env = FakeEnvironment({})

        async def fake_run(*_):
            pass

        with mock.patch.object(ClaudeCode, "run", fake_run), self.assertRaises(ReviewInfraError):
            run(self.judge().run(INSTRUCTION, env, mock.Mock()))


class CodexTest(unittest.TestCase):
    def test_review_command_swaps_in_review_base(self):
        agent = agents.CodexReviewer(logs_dir(), model_name="openai/gpt-6-astra", reasoning_effort="xhigh")
        self.assertEqual(agent.to_agent_info().name, "codex-xhigh@openai/gpt-6-astra")
        seen = []

        async def fake_exec(self, environment, command, env=None, cwd=None, timeout_sec=None):
            seen.append(command)

        agent._review_flags = "--base greptile-review-base -c 'developer_instructions=\"ctx\"'"
        command = "codex exec --json --model m -- - 2>&1 </tmp/codex-instruction.txt | tee /logs/agent/codex.txt"
        with mock.patch.object(Codex, "exec_as_agent", fake_exec):
            run(agent.exec_as_agent(None, command))
        self.assertEqual(
            seen[0],
            "codex exec review --base greptile-review-base -c 'developer_instructions=\"ctx\"' "
            "--json --model m 2>&1 </tmp/codex-instruction.txt | tee /logs/agent/codex.txt",
        )

    def test_changed_command_shape_fails_loudly(self):
        agent = agents.CodexReviewer(logs_dir(), model_name="openai/gpt-6-astra")
        agent._review_flags = "--base x"
        with self.assertRaises(RuntimeError):
            run(agent.exec_as_agent(None, "codex exec --json -- something else"))

    def test_review_command_preserves_pr_context(self):
        task = {**COORDS, "title": "Fix 🤖 output", "description": "It's \"quoted\".\nUse -- - with C:\\tools\x7f"}
        path = "/logs/agent/sessions/2026/12/18/rollout-1.jsonl"
        env = FakeEnvironment({path: '{"payload":{"item":{"review_output":{"findings":[]}}}}'}, found=path)
        agent = agents.CodexReviewer(logs_dir(), model_name="openai/gpt-6-astra")

        async def fake_run(self, instruction, environment, context):
            await self.exec_as_agent(environment, "codex exec --json -- - </tmp/instruction.txt")

        with mock.patch.object(Codex, "run", fake_run), mock.patch.object(Codex, "exec_as_agent") as shell:
            run(agent.run(encode_coordinates(task), env, mock.Mock()))
        args = shlex.split(shell.call_args.args[1])
        override = tomllib.loads(args[args.index("-c") + 1])
        self.assertEqual(override["developer_instructions"], pr_context(task))
        self.assertEqual(args[-2:], ["--json", "</tmp/instruction.txt"])

    def test_run_reads_findings_from_the_session(self):
        session = json.dumps(
            {
                "payload": {
                    "item": {
                        "review_output": {
                            "findings": [
                                {
                                    "title": "[P2] t",
                                    "body": "b",
                                    "priority": 2,
                                    "code_location": {"absolute_file_path": "/app/x.py", "line_range": {"start": 4, "end": 4}},
                                }
                            ]
                        }
                    }
                }
            }
        )
        path = "/logs/agent/sessions/2026/12/18/rollout-1.jsonl"
        env = FakeEnvironment({path: session}, found=path + "\n")
        agent = agents.CodexReviewer(logs_dir(), model_name="openai/gpt-6-astra")
        ran = []

        async def fake_run(self, instruction, environment, context):
            ran.append(instruction)
            self_flags.append(self._review_flags)

        self_flags = []
        with mock.patch.object(Codex, "run", fake_run), mock.patch.object(
            agents.CodexReviewer, "exec_as_agent", mock.AsyncMock()
        ) as shell:
            run(agent.run(INSTRUCTION, env, mock.Mock()))
        self.assertEqual(ran, ["native-review"])
        self.assertTrue(self_flags[0].startswith("--base greptile-review-base -c 'developer_instructions="))
        self.assertIn("git -C /app branch -f greptile-review-base greptile-base", shell.call_args_list[0].args[1])
        self.assertIsNone(agent._review_flags)
        review = json.loads(env.uploads["/logs/artifacts/review.json"])
        self.assertEqual(review["comments"][0]["file_path"], "x.py")
        self.assertEqual(review["comments"][0]["severity"], "P2")

    def test_run_leaves_only_the_review_session(self):
        # The launcher's session moves aside so Harbor writes ATIF v2 from the review's session. Run the real command
        # on a copy of the logs layout to see which file stays.
        root = Path(tempfile.mkdtemp())
        day = root / "sessions" / "2026" / "12" / "18"
        day.mkdir(parents=True)
        review, launcher = day / "rollout-review.jsonl", day / "rollout-launcher.jsonl"
        review.write_text('{"payload": {"item": {"review_output": {"findings": []}}}}')
        launcher.write_text("{}")
        remote = "/logs/agent/sessions/2026/12/18/rollout-review.jsonl"
        env = FakeEnvironment({remote: review.read_text()}, found=remote + "\n")
        agent = agents.CodexReviewer(logs_dir(), model_name="openai/gpt-6-astra")

        async def fake_run(self, instruction, environment, context):
            pass

        with mock.patch.object(Codex, "run", fake_run), mock.patch.object(agents.CodexReviewer, "exec_as_agent", mock.AsyncMock()):
            run(agent.run(INSTRUCTION, env, mock.Mock()))
        move = next(command for command in env.commands if "exec-session" in command)
        subprocess.run(["bash", "-c", move.replace("/logs/agent", str(root))], check=True)
        self.assertEqual(sorted(p.name for p in (root / "sessions").rglob("rollout-*.jsonl")), ["rollout-review.jsonl"])
        self.assertEqual([p.name for p in (root / "exec-session").iterdir()], ["rollout-launcher.jsonl"])

    def test_codex_judge_validates_judgments(self):
        agent = agents.CodexJudge(logs_dir(), model_name="openai/gpt-6.2-sol", reasoning_effort="high")
        self.assertEqual(agent.to_agent_info().name, "codex-judge-high@openai/gpt-6.2-sol")

        async def fake_run(self, instruction, environment, context):
            pass

        with mock.patch.object(Codex, "run", fake_run), self.assertRaises(ReviewInfraError):
            run(agent.run(INSTRUCTION, FakeEnvironment({}), mock.Mock()))



class ExampleJobTest(unittest.TestCase):
    def test_example_job_config_loads_in_harbor(self):
        import yaml
        from harbor.models.job.config import JobConfig

        path = Path(__file__).resolve().parents[1] / "job.example.yaml"
        config = JobConfig.model_validate(yaml.safe_load(path.read_text()))
        self.assertEqual(
            [agent.import_path for agent in config.agents],
            ["validation_bench.agents:ClaudeCodeReviewer", "validation_bench.agents:CodexReviewer"],
        )


class ExampleReviewerTest(unittest.TestCase):
    def test_example_reviewer_runs_against_a_fake_sandbox(self):
        import sys

        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples"))
        import my_reviewer

        agent = my_reviewer.MyReviewer(logs_dir(), model_name="none")
        shell = mock.AsyncMock()
        with mock.patch.object(my_reviewer.MyReviewer, "exec_as_agent", shell):
            run(agent.run(INSTRUCTION, FakeEnvironment({}), mock.Mock()))
        self.assertIn("/logs/artifacts/review.json", shell.call_args.args[1])


if __name__ == "__main__":
    unittest.main()
