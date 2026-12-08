"""PROTOTYPE: passive reporter for the oracle: records outcomes and the collected set, changes nothing."""
import json
import os


def pytest_configure(config):
    config._oracle = dict(outcomes={}, collected=[], collect_errors=[])


def pytest_collection_finish(session):
    session.config._oracle["collected"] = [i.nodeid for i in session.items]


def pytest_collectreport(report):
    if report.failed:
        _cfg[0]._oracle["collect_errors"].append(report.nodeid)


_cfg = []


def pytest_sessionstart(session):
    _cfg.append(session.config)


def pytest_runtest_logreport(report):
    o = _cfg[0]._oracle["outcomes"]
    if report.failed:
        o[report.nodeid] = "failed"
    elif report.nodeid not in o or (report.skipped and o[report.nodeid] == "passed"):
        o[report.nodeid] = report.outcome


def pytest_unconfigure(config):
    with open(os.environ["ORACLE_OUT"], "w") as f:
        json.dump(config._oracle, f)
