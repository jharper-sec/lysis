"""PROTOTYPE: pytest plugin pieces shared by every execution path (baseline, coverage, warm, fresh).

Only public hooks: pytest_runtest_logreport / makereport for outcomes (INS-5), pytest_fixture_setup for
attribution (PERF-2), pytest_runtest_setup for per-test seeding (VER-11).
"""
import hashlib
import random
import sys
import time

import pytest


class Recorder:
    def __init__(self):
        self.reports = []          # [(nodeid, when, outcome, exc_type, duration)]
        self.ctx_stack = []        # [("fixture", scope, argname)] innermost last
        self.current_test = None
        self.session_fixtures_set_up = set()
        self.session_fixture_errors = []
        self.collect_errors = []
        self.collected = []

    # ---- context, for the probe and for coverage attribution
    def context(self):
        if self.ctx_stack:
            return self.ctx_stack[-1]
        if self.current_test:
            return ("test", self.current_test[1], self.current_test[0])
        return ("other", "", "")

    def on_context_change(self):
        pass

    # ---- VER-11: deterministic randomness, identical on every path
    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_setup(self, item):
        seed = int(hashlib.sha1(item.nodeid.encode()).hexdigest()[:8], 16)
        random.seed(seed)
        np = sys.modules.get("numpy")
        if np is not None:
            np.random.seed(seed)

    @pytest.hookimpl(wrapper=True)
    def pytest_fixture_setup(self, fixturedef, request):
        self.ctx_stack.append(("fixture", fixturedef.scope, fixturedef.argname))
        self.on_context_change()
        try:
            res = yield
            if fixturedef.scope == "session":
                self.session_fixtures_set_up.add(fixturedef.argname)
            return res
        except BaseException as e:
            if fixturedef.scope == "session":
                self.session_fixture_errors.append((fixturedef.argname, type(e).__name__))
            raise
        finally:
            self.ctx_stack.pop()
            self.on_context_change()

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(self, item, call):
        rep = yield
        exc = call.excinfo.typename if call.excinfo is not None else None
        rep._lysis_exc = exc
        return rep

    def pytest_runtest_logreport(self, report):
        self.reports.append((report.nodeid, report.when, report.outcome,
                             getattr(report, "_lysis_exc", None), round(report.duration, 6)))

    def pytest_collectreport(self, report):
        if report.failed:
            self.collect_errors.append((report.nodeid, str(report.longrepr)[-400:]))

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_protocol(self, item, nextitem):
        self.current_test = (item.nodeid, "setup")
        self.on_context_change()
        try:
            return (yield)
        finally:
            self.current_test = None
            self.on_context_change()

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_call(self, item):
        self.current_test = (item.nodeid, "call")
        self.on_context_change()
        try:
            return (yield)
        finally:
            self.current_test = (item.nodeid, "teardown")
            self.on_context_change()


def summarize(reports):
    """Per test: (outcome, exc_type, duration). A failure in any phase fails the test."""
    out = {}
    for nodeid, when, outcome, exc, dur in reports:
        o = out.setdefault(nodeid, {"outcome": "passed", "exc": None, "duration": 0.0, "when": None})
        o["duration"] += dur
        if outcome == "failed" and o["outcome"] != "failed":
            o.update(outcome="failed", exc=exc, when=when)
        elif outcome == "skipped" and o["outcome"] == "passed":
            o["outcome"] = "skipped"
    return out


def kill_class(exc):
    return "killed (assertion)" if exc == "AssertionError" else "killed (exception)"


now = time.perf_counter
