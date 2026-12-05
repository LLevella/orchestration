"""`resume --reclaim-primary`: a degraded cell may go back to its configured primary.

A6 keeps a cell with the agent that already ran it, across a resume too, so a role
never changes hands mid-run. On 2026-12-05 that kept an architecture review with an
API-only fallback that cannot read the workspace for the rest of a run, after the
account limit that caused the fallback was gone. The flag lets ONLY the cells the
resumed run recorded as degraded go back, and says so in the journal and in STATUS.
"""
import contextlib
import io
import json
import tempfile
import types
import unittest
from pathlib import Path

import orchestrate
from orchestrator.adapters import OK, AgentResponse
from orchestrator.engine import Engine
from tests.test_availability_pause import REF, REF_OK, _Agent, _Ctx, _events, _tx


def _wf():
    return {"investigation": {
        "roster": {"chain": ["a", "b"], "cells": ["refuter"]},
        "refuter": {"agent": "a", "role": REF},
    }}


def _cached(agent, iteration=1):
    return {("inv.refuter", "investigation", iteration): {
        "agent": agent, "role": REF, "verdict": "REFUTED", "text": REF_OK}}


def _degraded(cell="refuter", primary="a", selected="b"):
    return {"kind": "cross_family_pin_fallback", "cell": cell,
            "configured_primary": primary, "selected": selected,
            "trigger": {"kind": "rate_limit", "scope": "account", "selector": "acct-a",
                        "source": "http_status", "reason": "5-hour limit"},
            "lost_assurance": "cannot independently inspect the workspace"}


class _ReclaimCtx(_Ctx):
    def __init__(self, *a, reclaim_primary=False, **kw):
        super().__init__(*a, **kw)
        self.reclaim_primary = reclaim_primary


class TestReclaim(unittest.TestCase):
    def _run(self, *, reclaim, degradations, replayed="b", a_live=True):
        wf = _wf()
        agents = {"a": _Agent([REF], [AgentResponse("a", OK, text=REF_OK)], live=a_live),
                  "b": _Agent([REF], [AgentResponse("b", OK, text=REF_OK)])}
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tx = _tx(tmp.name)
        self.addCleanup(tx._events.close)
        eng = Engine(_ReclaimCtx(tx, agents, wf, resume_cache=_cached(replayed),
                                 resume_degradations=degradations,
                                 reclaim_primary=reclaim), "investigation")
        eng._setup_roster()
        spec = wf["investigation"]["refuter"]
        eng.call("inv.refuter", spec, "p", phase="investigation", iteration=1)  # replayed
        eng.call("inv.refuter", spec, "p", phase="investigation", iteration=2)  # live
        return eng, tx, agents

    def _status(self, eng, tx):
        eng._finish("PASS", "done")
        return (tx.dir / "STATUS").read_text(encoding="utf-8")

    def test_without_the_flag_the_fallback_keeps_the_cell(self):
        eng, tx, agents = self._run(reclaim=False, degradations=[_degraded()])
        self.assertEqual((agents["a"].calls, agents["b"].calls), (0, 1))
        self.assertEqual(eng.reclaims, [])

    def test_with_the_flag_the_primary_takes_the_degraded_cell_back(self):
        eng, tx, agents = self._run(reclaim=True, degradations=[_degraded()])
        self.assertEqual((agents["a"].calls, agents["b"].calls), (1, 0))
        ev = _events(tx, "roster_reclaimed")
        self.assertEqual(len(ev), 1)
        self.assertEqual((ev[0]["cell"], ev[0]["from"], ev[0]["to"], ev[0]["iteration"]),
                         ("refuter", "b", "a", 2))
        meta = json.loads((tx.dir / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["reclaims"][0]["to"], "a")

    def test_status_states_the_change_of_hands_and_keeps_the_degradation(self):
        eng, tx, _ = self._run(reclaim=True, degradations=[_degraded()])
        status = self._status(eng, tx)
        self.assertIn("RECLAIMED", status)
        self.assertIn("[refuter] b → a from inv.refuter iteration 2", status)
        self.assertIn("DEGRADED", status, "the replayed steps were still the fallback's")

    def test_a_primary_still_blocked_leaves_the_fallback_and_records_no_reclaim(self):
        eng, tx, agents = self._run(reclaim=True, degradations=[_degraded()], a_live=False)
        self.assertEqual((agents["a"].calls, agents["b"].calls), (0, 1))
        self.assertEqual(eng.reclaims, [])
        self.assertEqual(len(_events(tx, "roster_reclaim_unavailable")), 1)
        self.assertNotIn("RECLAIMED", self._status(eng, tx))

    def test_a_cell_that_was_never_degraded_stays_bound(self):
        eng, tx, agents = self._run(reclaim=True,
                                    degradations=[_degraded(cell="some_other_cell")])
        self.assertEqual((agents["a"].calls, agents["b"].calls), (0, 1))
        self.assertEqual(eng.roster.sticky.get("refuter"), "b")

    def test_a_replayed_agent_other_than_the_recorded_fallback_stays_bound(self):
        eng, tx, agents = self._run(reclaim=True,
                                    degradations=[_degraded(selected="c")])
        self.assertEqual((agents["a"].calls, agents["b"].calls), (0, 1))


class TestResumeCommandPassesTheFlag(unittest.TestCase):
    def _resume(self, flag):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        runs = Path(tmp.name)
        (runs / "r1").mkdir()
        meta = {"workflow": "architecture", "task": "t", "mock": False,
                "degradations": [_degraded(cell="developer_verifier",
                                           primary="claude_reviewer", selected="deepseek")]}
        (runs / "r1" / "run.json").write_text(json.dumps(meta), encoding="utf-8")
        seen = {}

        class _StubEngine:
            def __init__(self, ctx, workflow):
                seen["reclaim_primary"] = ctx.reclaim_primary

            def run(self, *a, **kw):
                return "PASS"

        for name, value in (("_runs_dir", lambda cfg: runs), ("Engine", _StubEngine)):
            orig = getattr(orchestrate, name)
            setattr(orchestrate, name, value)
            self.addCleanup(setattr, orchestrate, name, orig)
        args = types.SimpleNamespace(run_id="r1", human_answer=None, allow_unguarded=True,
                                     arch=None, reclaim_primary=flag)
        with contextlib.redirect_stdout(io.StringIO()):
            orchestrate.cmd_resume(args)
        return seen

    def test_the_flag_reaches_the_engine(self):
        self.assertTrue(self._resume(True)["reclaim_primary"])

    def test_it_is_off_by_default(self):
        self.assertFalse(self._resume(False)["reclaim_primary"])


if __name__ == "__main__":
    unittest.main()
