import base64
import json
import unittest

from pydantic import ValidationError

from validation_bench.output import (
    COORDINATES,
    Judgments,
    codex_findings,
    encode_coordinates,
    normalize,
    pr_context,
    problem,
    task_coordinates,
    verification_task,
)

COORDS = {
    "repo": "acme/widgets",
    "pr": 7,
    "base_sha": "a" * 40,
    "head_sha": "b" * 40,
    "merge_base_sha": "c" * 40,
    "title": "Fix --> the thing",
    "description": "Closes #1 <!-- not a comment -->",
}


class CoordinatesTest(unittest.TestCase):
    def test_round_trip_survives_comment_closers_in_the_description(self):
        instruction = encode_coordinates(COORDS) + "\nReview pull request acme/widgets#7.\n"
        self.assertEqual(task_coordinates(instruction), COORDS)
        task, prompt = verification_task(instruction)
        self.assertEqual(task["pr"], 7)
        self.assertEqual(prompt, "Review pull request acme/widgets#7.")
        self.assertIsNone(COORDINATES.search(prompt))

    def test_missing_coordinates(self):
        with self.assertRaises(ValueError):
            task_coordinates("Review this.")

    def test_unknown_fields_pass_through_and_required_ones_are_checked(self):
        payload = base64.b64encode(json.dumps({**COORDS, "extra": 1}).encode()).decode()
        self.assertEqual(task_coordinates(f"<!-- validation-bench-task {payload} -->")["extra"], 1)
        bad = base64.b64encode(json.dumps({"repo": "x"}).encode()).decode()
        with self.assertRaises(ValidationError):
            task_coordinates(f"<!-- validation-bench-task {bad} -->")

    def test_pr_context(self):
        self.assertEqual(
            pr_context(COORDS),
            "The pull request under review.\nTitle: Fix --> the thing\n\nDescription:\nCloses #1 <!-- not a comment -->",
        )


class ClaudeFindingsTest(unittest.TestCase):
    def test_normalize(self):
        findings = {
            "comments": [
                {"file_path": "src/a.py", "start_line": 3, "end_line": 5, "severity": "P1", "body": "boom"},
                {"file_path": "src/b.py", "body": "no lines", "severity": "critical"},
            ]
        }
        self.assertEqual(
            normalize(findings),
            [
                {"file_path": "src/a.py", "start_line": 3, "end_line": 5, "body": "boom", "severity": "P1", "source": None},
                {"file_path": "src/b.py", "start_line": None, "end_line": None, "body": "no lines", "severity": None, "source": None},
            ],
        )

    def test_empty_review(self):
        self.assertEqual(normalize({"comments": []}), [])

    def test_invalid_findings(self):
        for bad in ({}, {"comments": [{"file_path": "a"}]}, {"comments": [{"file_path": "a", "body": "x", "start_line": "3"}]}):
            with self.assertRaises(ValidationError):
                normalize(bad)

    def test_problem_hides_values(self):
        with self.assertRaises(ValidationError) as caught:
            normalize({"comments": [{"file_path": "a", "body": "x", "start_line": "SECRET"}]})
        self.assertNotIn("SECRET", problem(caught.exception))
        self.assertIn("comments.0.start_line", problem(caught.exception))
        try:
            json.loads("{")
        except json.JSONDecodeError as error:
            self.assertEqual(problem(error), "not valid JSON (line 1, column 2)")


def rollout(*events):
    return "\n".join(json.dumps(e) for e in events)


class CodexSessionTest(unittest.TestCase):
    OUTPUT = {
        "findings": [
            {
                "title": "[P1] Off by one",
                "body": "The loop skips the last row.",
                "priority": 1,
                "code_location": {"absolute_file_path": "/app/src/a.py", "line_range": {"start": 10, "end": 12}},
            },
            {
                "title": "No priority",
                "body": "Body",
                "code_location": {"absolute_file_path": "/elsewhere/b.py", "line_range": {"start": 1, "end": 1}},
            },
        ]
    }

    def test_review_output_becomes_comments(self):
        session = rollout(
            {"type": "session_meta", "payload": {"id": "x"}},
            {"type": "event_msg", "payload": {"item": {"text": "formatted"}}},
            {"type": "event_msg", "payload": {"item": {"review_output": self.OUTPUT}}},
        )
        self.assertEqual(
            codex_findings(session),
            [
                {"file_path": "src/a.py", "start_line": 10, "end_line": 12, "body": "Off by one\n\nThe loop skips the last row.", "severity": "P1", "source": None},
                {"file_path": "/elsewhere/b.py", "start_line": 1, "end_line": 1, "body": "No priority\n\nBody", "severity": None, "source": None},
            ],
        )

    def test_no_findings_is_an_empty_review(self):
        session = rollout({"payload": {"item": {"review_output": {"findings": []}}}})
        self.assertEqual(codex_findings(session), [])

    def test_session_without_review_output(self):
        with self.assertRaises(ValueError):
            codex_findings(rollout({"payload": {"item": {"text": "hi"}}}, ["not an object"]))

    def test_out_of_range_priority_is_dropped_and_bad_shape_rejected(self):
        output = {"findings": [{**self.OUTPUT["findings"][0], "priority": 7}]}
        self.assertIsNone(codex_findings(rollout({"payload": {"item": {"review_output": output}}}))[0]["severity"])
        with self.assertRaises(ValidationError):
            codex_findings(rollout({"payload": {"item": {"review_output": {"findings": [{"title": "t"}]}}}}))


class JudgmentsTest(unittest.TestCase):
    GOOD = {"judgments": [{"id": "abc", "real": True, "onDiff": False, "severity": "p3", "reasoning": "why"}]}

    def test_valid(self):
        self.assertEqual(Judgments.model_validate_json(json.dumps(self.GOOD)).judgments[0].severity, "p3")

    def test_strict(self):
        for patch in ({"real": "true"}, {"severity": "P1"}, {"severity": "p4"}, {"onDiff": 1}, {"reasoning": None}):
            bad = {"judgments": [{**self.GOOD["judgments"][0], **patch}]}
            with self.assertRaises(ValidationError, msg=str(patch)):
                Judgments.model_validate_json(json.dumps(bad))
        with self.assertRaises(ValidationError):
            Judgments.model_validate_json("{}")


if __name__ == "__main__":
    unittest.main()
