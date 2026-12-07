"""The claude adapter reads `--output-format stream-json` and refuses a truncated answer.

When one response reaches CLAUDE_CODE_MAX_OUTPUT_TOKENS, `claude -p` continues it in
further messages and `result` carries only the last piece. On 2026-12-05 that turned
revision 3 of an architecture document into 5 KB beginning mid-word, accepted as OK.
"""
import json
import subprocess
import unittest
from pathlib import Path

import orchestrator.adapters as adapters
from orchestrator import failures
from orchestrator.adapters import ERROR, OK, CliAdapter

DATA = Path(__file__).resolve().parent / "data"
CONFIG = Path(__file__).resolve().parents[1] / "config" / "agents.json"
CFG = {"command": ["claude", "-p", "{prompt}"], "usage_format": "claude_json",
       "env": {"CLAUDE_CODE_MAX_OUTPUT_TOKENS": "2000"}}


def _result_event(text, **extra):
    ev = {"type": "result", "subtype": "success", "is_error": False, "result": text,
          "usage": {"input_tokens": 10, "output_tokens": 20}, "total_cost_usd": 0.5}
    ev.update(extra)
    return ev


def _assistant(text=None, tool=None):
    block = {"type": "text", "text": text} if text is not None else \
        {"type": "tool_use", "id": "t1", "name": tool, "input": {}}
    return {"type": "assistant", "message": {"content": [block]}}


def _synthetic():
    return {"type": "user", "isSynthetic": True,
            "message": {"content": [{"type": "text", "text": "Output token limit hit. Resume directly"}]}}


def _tool_result():
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]}}


def _ndjson(*events):
    return "\n".join(json.dumps(e) for e in events) + "\n"


def _run(stdout, returncode=0):
    ad = CliAdapter("claude_author", dict(CFG))
    ad.availability = lambda: (True, "ok")
    done = subprocess.CompletedProcess(args=["claude"], returncode=returncode,
                                       stdout=stdout, stderr="")
    real, adapters._run_child = adapters._run_child, (lambda *a, **kw: done)
    try:
        return ad.run("sys", "prompt")
    finally:
        adapters._run_child = real


class TestStreamIsRequested(unittest.TestCase):
    def test_the_adapter_asks_claude_for_its_event_stream(self):
        ad = CliAdapter("claude_author", dict(CFG))
        self.assertEqual(ad._extra_cli_flags(["claude", "-p", "x"]),
                         ["--output-format", "stream-json", "--verbose"])

    def test_an_explicit_output_format_in_the_template_is_left_alone(self):
        ad = CliAdapter("claude_author", dict(CFG))
        self.assertEqual(ad._extra_cli_flags(["claude", "--output-format", "json"]), [])


class TestCapturedContinuedStream(unittest.TestCase):
    """The real stream: four pieces, `result` holds the last one only."""

    def setUp(self):
        self.stdout = (DATA / "claude_stream_continued_final.ndjson").read_text()

    def test_the_result_event_alone_holds_only_the_last_piece(self):
        events = adapters._claude_stream_events(self.stdout)
        result = [e for e in events if e.get("type") == "result"][-1]["result"]
        self.assertTrue(result.lstrip().startswith("1401"))

    def test_three_continuations_of_the_final_answer_are_counted(self):
        events = adapters._claude_stream_events(self.stdout)
        self.assertEqual(adapters._final_answer_continuations(events), 3)

    def test_the_step_is_an_output_truncated_error_with_no_text(self):
        resp = _run(self.stdout)
        self.assertEqual(resp.status, ERROR)
        self.assertEqual(resp.text, "")
        self.assertEqual(resp.failure.kind, failures.OUTPUT_TRUNCATED)
        self.assertIn("CLAUDE_CODE_MAX_OUTPUT_TOKENS=2000", resp.error)
        self.assertIn("3 further message", resp.error)

    def test_it_does_not_shift_the_roster_or_retry(self):
        resp = _run(self.stdout)
        self.assertFalse(resp.failure.roster_unavailable)
        self.assertFalse(resp.failure.retry_same_agent)
        self.assertFalse(resp.failure.compat_roster_unavailable)

    def test_usage_and_cost_of_the_whole_step_are_kept(self):
        resp = _run(self.stdout)
        self.assertIsNotNone(resp.usage)
        self.assertIsNotNone(resp.cost_usd)


class TestStreamShapes(unittest.TestCase):
    def test_a_whole_final_answer_is_accepted(self):
        resp = _run(_ndjson({"type": "system"}, _assistant("# Doc\nbody"), _result_event("# Doc\nbody")))
        self.assertEqual(resp.status, OK)
        self.assertEqual(resp.text, "# Doc\nbody")
        self.assertEqual(resp.cost_usd, 0.5)

    def test_a_cut_before_a_later_tool_call_is_not_a_truncated_answer(self):
        # A message cut mid-way, continued, then a tool call and a fresh final answer:
        # `result` holds that final answer whole.
        resp = _run(_ndjson(_assistant("part"), _synthetic(), _assistant(tool="Read"),
                            _tool_result(), _assistant("final"), _result_event("final")))
        self.assertEqual(resp.status, OK)
        self.assertEqual(resp.text, "final")

    def test_a_cut_after_the_last_tool_result_is_a_truncated_answer(self):
        resp = _run(_ndjson(_assistant(tool="Read"), _tool_result(), _assistant("# Doc head"),
                            _synthetic(), _assistant("tail"), _result_event("tail")))
        self.assertEqual(resp.status, ERROR)
        self.assertEqual(resp.failure.kind, failures.OUTPUT_TRUNCATED)

    def test_a_continuation_without_the_synthetic_flag_is_still_counted(self):
        unmarked = {"type": "user", "message": {"content": [{"type": "text", "text": "go on"}]}}
        resp = _run(_ndjson(_assistant("# Doc head"), unmarked, _assistant("tail"),
                            _result_event("tail")))
        self.assertEqual(resp.status, ERROR)
        self.assertEqual(resp.failure.kind, failures.OUTPUT_TRUNCATED)

    def test_a_user_message_before_any_answer_text_is_not_a_continuation(self):
        meta = {"type": "user", "isSynthetic": True,
                "message": {"content": [{"type": "text", "text": "context"}]}}
        resp = _run(_ndjson(meta, _assistant("whole"), _result_event("whole")))
        self.assertEqual(resp.status, OK)
        self.assertEqual(resp.text, "whole")

    def test_thinking_and_text_events_of_one_message_are_one_answer(self):
        thinking = {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": ""}]}}
        resp = _run(_ndjson(thinking, _assistant("whole"), _result_event("whole")))
        self.assertEqual(resp.status, OK)

    def test_a_message_that_is_a_plain_string_does_not_break_the_reader(self):
        # 2026-12-07: an event whose `message` was a string aborted a dev run with
        # AttributeError. A string message is text; a string content is text too.
        resp = _run(_ndjson({"type": "user", "message": "context"},
                            {"type": "system", "message": None},
                            _assistant("whole"), _result_event("whole")))
        self.assertEqual(resp.status, OK)
        self.assertEqual(resp.text, "whole")

    def test_a_string_message_between_two_answer_texts_is_a_continuation(self):
        resp = _run(_ndjson(_assistant("# Doc head"),
                            {"type": "user", "message": {"content": "go on"}},
                            _assistant("tail"), _result_event("tail")))
        self.assertEqual(resp.status, ERROR)
        self.assertEqual(resp.failure.kind, failures.OUTPUT_TRUNCATED)

    def test_an_error_result_event_stays_the_providers_error(self):
        body = _result_event("", is_error=True, api_error_status=429,
                             result="You've hit your limit")
        resp = _run(_ndjson(_assistant("x"), body))
        self.assertEqual(resp.status, ERROR)
        self.assertNotEqual(resp.failure.kind, failures.OUTPUT_TRUNCATED)

    def test_a_stream_without_a_result_event_is_no_answer(self):
        resp = _run(_ndjson({"type": "system"}, _assistant("half")))
        self.assertEqual(resp.status, ERROR)
        self.assertEqual(resp.text, "")

    def test_a_single_json_object_is_still_read(self):
        resp = _run(json.dumps(_result_event("answer")))
        self.assertEqual(resp.status, OK)
        self.assertEqual(resp.text, "answer")

    def test_plain_text_stdout_is_still_plain_text(self):
        parsed = CliAdapter("claude_author", dict(CFG))._parse_output("not json at all\n")
        self.assertEqual(parsed.text, "not json at all")


class TestEveryClaudeAgentDeclaresItsOutputLimit(unittest.TestCase):
    def test_each_claude_agent_sets_claude_code_max_output_tokens(self):
        doc = json.loads(CONFIG.read_text())
        agents = doc.get("agents", doc)
        claude = {k: v for k, v in agents.items()
                  if isinstance(v, dict) and (v.get("command") or [None])[0] == "claude"}
        self.assertTrue(claude)
        for name, cfg in claude.items():
            limit = (cfg.get("env") or {}).get("CLAUDE_CODE_MAX_OUTPUT_TOKENS")
            self.assertTrue(limit and limit.isdigit() and int(limit) >= 64000,
                            f"{name} has no model-maximum output limit: {limit!r}")


if __name__ == "__main__":
    unittest.main()
