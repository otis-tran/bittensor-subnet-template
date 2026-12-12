"""Run SubnetRehearsal adapter verification against template/validator/reward.py."""

from __future__ import annotations

import asyncio
import json
import sys
import time
import uuid
from pathlib import Path

from miner_server import TemplateMinerServer
from subnet_rehearsal.adapter import SubnetAdapter
from subnet_rehearsal.chain import WEIGHT_TOLERANCE
from subnet_rehearsal.render import render_html, render_markdown
from subnet_rehearsal.validator import MinerTarget, Validator
from template_adapter import TemplateRewardAdapter


async def run_check(out_dir: Path, scenario: str = "wrong-answer") -> int:
    adapter = TemplateRewardAdapter(dummy_input=21)
    assert isinstance(adapter, SubnetAdapter)
    validator = Validator(adapter=adapter)

    if scenario == "healthy":
        solver_a = lambda q: q * 2  # noqa: E731
        solver_b = lambda q: q * 2  # noqa: E731
        expected = {1: 0.5, 2: 0.5}
    else:
        solver_a = lambda q: q * 2  # noqa: E731
        solver_b = lambda q: q + 1  # noqa: E731
        expected = {1: 1.0, 2: 0.0}

    t0 = time.monotonic()
    with TemplateMinerServer(solver_a) as miner_a, TemplateMinerServer(solver_b) as miner_b:
        result = await validator.evaluate(
            [
                MinerTarget(name="template-miner-a", uid=1, endpoint=miner_a.endpoint),
                MinerTarget(name="template-miner-b", uid=2, endpoint=miner_b.endpoint),
            ]
        )
    duration_ms = round((time.monotonic() - t0) * 1000.0, 3)

    error = None
    exit_code = 0
    status = "pass"
    for uid, exp_w in expected.items():
        obs_w = result.weights.get(uid)
        if obs_w is None or abs(obs_w - exp_w) > WEIGHT_TOLERANCE:
            error = (
                f"Weight mismatch for UID {uid}: observed={obs_w}, expected={exp_w}, "
                f"tolerance={WEIGHT_TOLERANCE}"
            )
            exit_code = 1
            status = "fail"
            break

    report = {
        "schema_version": "2.0",
        "run_id": uuid.uuid4().hex[:12],
        "scenario": f"template-{scenario}",
        "stage": "verify_outcome" if exit_code else "completed",
        "status": status,
        "exit_code": exit_code,
        "netuid": 2,
        "validator_uid": 0,
        "latency_budget_ms": 1000.0,
        "expected_weights": {str(k): v for k, v in expected.items()},
        "observed_weights": {str(k): v for k, v in result.weights.items()},
        "weight_tolerance": WEIGHT_TOLERANCE,
        "miners": [
            {
                "name": obs.name,
                "uid": obs.uid,
                "ok": obs.ok,
                "latency_ms": obs.latency_ms,
                "injected_delay_ms": 0,
                "status_code": obs.status_code,
                "error": obs.error,
            }
            for obs in result.observations
        ],
        "duration_ms": duration_ms,
        "error": error,
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (out_dir / "report.html").write_text(render_html(report), encoding="utf-8")
    (out_dir / "report.md").write_text(render_markdown(report), encoding="utf-8")
    print(json.dumps({"status": status, "exit_code": exit_code, "scenario": report["scenario"], "error": error}))
    return exit_code


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "wrong-answer"
    raise SystemExit(asyncio.run(run_check(Path("rehearsal/artifacts"), mode)))
