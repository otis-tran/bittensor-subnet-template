"""Run SubnetRehearsal verification against template/validator/reward.py.

Modes:
  python rehearsal/run_rehearsal.py wrong-answer           # fast HTTP + reward() check (~1s)
  python rehearsal/run_rehearsal.py wrong-answer --onchain # full live Subtensor localnet E2E
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
import uuid
from pathlib import Path

from miner_server import TemplateMinerServer
from subnet_rehearsal import chain, cli
from subnet_rehearsal import report as report_mod
from subnet_rehearsal.adapter import SubnetAdapter
from subnet_rehearsal.render import render_html, render_markdown
from subnet_rehearsal.validator import MinerTarget, Validator
from template_adapter import TemplateRewardAdapter


def _scenario_config(scenario: str):
    if scenario == "healthy":
        return (lambda q: q * 2), (lambda q: q * 2), (0.5, 0.5)
    return (lambda q: q * 2), (lambda q: q + 1), (1.0, 0.0)


def _check_weights(expected: dict[int, float], observed: dict[int, float]) -> tuple[int, str, str | None]:
    extra_uids = set(observed.keys()) - set(expected.keys())
    if extra_uids:
        return (
            1,
            "fail",
            f"Unexpected extra UIDs in observed weights: {sorted(extra_uids)}",
        )
    for uid, exp_w in expected.items():
        if uid not in observed and exp_w > chain.WEIGHT_TOLERANCE:
            return (
                1,
                "fail",
                f"Missing non-zero UID {uid} in observed weights (expected={exp_w})",
            )
        # Subtensor omits zero-valued UIDs from finalized weight rows.
        obs_w = observed.get(uid, 0.0)
        if obs_w is None or abs(obs_w - exp_w) > chain.WEIGHT_TOLERANCE:
            return (
                1,
                "fail",
                (
                    f"Weight mismatch for UID {uid}: observed={obs_w}, expected={exp_w}, "
                    f"tolerance={chain.WEIGHT_TOLERANCE}"
                ),
            )
    return 0, "pass", None


def _write_reports(out_dir: Path, report: dict) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    sanitized = report_mod.write_report(out_dir, report)
    (out_dir / "report.html").write_text(render_html(sanitized), encoding="utf-8")
    (out_dir / "report.md").write_text(render_markdown(sanitized), encoding="utf-8")
    return sanitized


async def run_http_only(out_dir: Path, scenario: str) -> int:
    adapter = TemplateRewardAdapter(dummy_input=21)
    if not isinstance(adapter, SubnetAdapter):
        raise TypeError("TemplateRewardAdapter must satisfy SubnetAdapter")
    validator = Validator(adapter=adapter)
    solver_a, solver_b, (exp_a, exp_b) = _scenario_config(scenario)
    expected = {1: exp_a, 2: exp_b}

    t0 = time.monotonic()
    with TemplateMinerServer(solver_a) as miner_a, TemplateMinerServer(solver_b) as miner_b:
        result = await validator.evaluate(
            [
                MinerTarget(name="template-miner-a", uid=1, endpoint=miner_a.endpoint),
                MinerTarget(name="template-miner-b", uid=2, endpoint=miner_b.endpoint),
            ]
        )
    duration_ms = round((time.monotonic() - t0) * 1000.0, 3)
    exit_code, status, error = _check_weights(expected, result.weights)
    report = {
        "schema_version": "2.0",
        "run_id": uuid.uuid4().hex[:12],
        "scenario": f"template-{scenario}",
        "stage": "verify_outcome" if exit_code else "completed",
        "status": status,
        "exit_code": exit_code,
        "latency_budget_ms": 1000.0,
        "expected_weights": {str(k): v for k, v in expected.items()},
        "observed_weights": {str(k): v for k, v in result.weights.items()},
        "weight_tolerance": chain.WEIGHT_TOLERANCE,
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
    sanitized = _write_reports(out_dir, report)
    print(
        json.dumps(
            {
                "status": sanitized["status"],
                "exit_code": sanitized["exit_code"],
                "scenario": sanitized["scenario"],
                "error": sanitized.get("error"),
            }
        )
    )
    return int(sanitized["exit_code"])


async def _run_onchain_core(scenario: str, report_data: dict) -> dict:
    adapter = TemplateRewardAdapter(dummy_input=21)
    if not isinstance(adapter, SubnetAdapter):
        raise TypeError("TemplateRewardAdapter must satisfy SubnetAdapter")
    validator = Validator(adapter=adapter)
    solver_a, solver_b, (exp_a, exp_b) = _scenario_config(scenario)

    telemetry = chain.AttemptTelemetry()
    signers = chain.create_ephemeral_dev_signers(namespace=report_data["run_id"])

    def _merge(tel: chain.AttemptTelemetry) -> None:
        nonlocal telemetry
        telemetry = telemetry.merge(tel)
        report_data.update(telemetry.to_dict())

    report_data["stage"] = "connect_subtensor"
    async with chain.connect_subtensor(cli.WS_URL) as client:
        report_data["stage"] = "register_subnet"
        netuid, _, tel = await chain.register_subnet(client, signers.validator)
        _merge(tel)
        report_data["netuid"] = netuid

        report_data["stage"] = "register_validator"
        validator_uid, _, tel = await chain.burned_register(client, netuid, signers.validator)
        _merge(tel)
        report_data["validator_uid"] = validator_uid

        report_data["stage"] = "register_miner_a"
        uid_a, _, tel = await chain.burned_register(client, netuid, signers.miner_a)
        _merge(tel)

        report_data["stage"] = "register_miner_b"
        uid_b, _, tel = await chain.burned_register(client, netuid, signers.miner_b)
        _merge(tel)

        if len({validator_uid, uid_a, uid_b}) != 3:
            raise chain.ChainOperationError(
                f"Expected distinct UIDs, got validator={validator_uid}, miner_a={uid_a}, miner_b={uid_b}"
            )

        report_data["stage"] = "start_call"
        _, tel = await chain.start_call(client, netuid, signers.validator)
        _merge(tel)

        expected = {uid_a: exp_a, uid_b: exp_b}
        report_data["expected_weights"] = {str(k): v for k, v in expected.items()}
        report_data["weight_tolerance"] = chain.WEIGHT_TOLERANCE
        report_data["latency_budget_ms"] = 1000.0

        report_data["stage"] = "validate_miners"
        with TemplateMinerServer(solver_a) as miner_a, TemplateMinerServer(solver_b) as miner_b:
            validation = await validator.evaluate(
                [
                    MinerTarget(name="template-miner-a", uid=uid_a, endpoint=miner_a.endpoint),
                    MinerTarget(name="template-miner-b", uid=uid_b, endpoint=miner_b.endpoint),
                ]
            )

        report_data["miners"] = [
            {
                "name": obs.name,
                "uid": obs.uid,
                "ok": obs.ok,
                "latency_ms": obs.latency_ms,
                "injected_delay_ms": 0,
                "status_code": obs.status_code,
                "error": obs.error,
            }
            for obs in validation.observations
        ]
        report_data["latency_ms"] = round(
            max((obs.latency_ms for obs in validation.observations), default=0.0), 3
        )

        report_data["stage"] = "wait_weights_window"
        await chain.wait_for_weights_window(
            client, netuid, min_block=chain.MIN_WEIGHTS_BLOCK, validator_uid=validator_uid
        )

        report_data["stage"] = "submit_weights"
        ordered_uids = [uid_a, uid_b]
        ordered_weights = [validation.weights[uid_a], validation.weights[uid_b]]
        submission, _, tel = await chain.submit_weights(
            client, netuid, validator_uid, signers.validator, ordered_uids, ordered_weights
        )
        _merge(tel)
        report_data.update(
            extrinsic_id=submission.extrinsic_id,
            tx_block=submission.tx_block,
            reveal_round=submission.reveal_round,
        )

        report_data["stage"] = "poll_finalized_weights"
        finalized_block, observed = await chain.poll_finalized_weights(
            client, netuid, validator_uid, tx_block=submission.tx_block
        )
        report_data["finalized_block"] = finalized_block
        report_data["observed_weights"] = {str(uid): observed.get(uid, 0.0) for uid in expected}

        report_data["stage"] = "verify_outcome"
        try:
            chain.correlate_weight_evidence(
                submission,
                finalized_block=finalized_block,
                observed_weights=observed,
                expected_weights=expected,
            )
            exit_code, status, error = _check_weights(expected, observed)
        except chain.WeightVerificationError as exc:
            exit_code, status, error = 1, "fail", str(exc)
        report_data.update(
            status=status,
            exit_code=exit_code,
            error=error,
            stage="completed" if exit_code == 0 else "verify_outcome",
        )
        return report_data


def run_onchain(out_dir: Path, scenario: str, sr_root: Path) -> int:
    run_id = uuid.uuid4().hex[:12]
    report_data: dict = {
        "schema_version": "2.0",
        "run_id": run_id,
        "scenario": f"template-{scenario}",
        "stage": "preflight",
        "retry_count": 0,
        "attempts": 0,
        "carrier_fee_rao": 0,
        "dispatch_error": None,
    }
    t0 = time.monotonic()
    ram_monitor = None
    sanitized: dict = report_data
    try:
        if not (sr_root / "docker-compose.yml").is_file():
            raise cli.RehearsalError(
                f"Missing docker-compose.yml in --sr-root ({sr_root}); pass --sr-root or set SUBNET_REHEARSAL_ROOT"
            )
        with cli.checkout_lock(sr_root):
            try:
                cli.check_port_preflight(sr_root)
                cli.compose(sr_root, "up", "--detach", "subtensor", timeout=300)
                ram_monitor = cli._ContainerRamMonitor(sr_root)
                ram_monitor.start()
                cli.wait_for_chain()
                asyncio.run(_run_onchain_core(scenario, report_data))
            except Exception as exc:  # noqa: BLE001
                report_data.update(status="error", exit_code=2, error=report_mod.redact_text(str(exc)))
            finally:
                if ram_monitor is not None:
                    peak_bytes, peak_method = ram_monitor.stop_and_measure()
                    report_data["peak_ram_bytes"] = peak_bytes
                    report_data["peak_ram_method"] = peak_method
                try:
                    cli.compose(sr_root, "down", "--volumes", "--remove-orphans")
                except Exception as exc:  # noqa: BLE001
                    report_data.update(
                        status="error", exit_code=2, cleanup_error=report_mod.redact_text(str(exc))
                    )
                report_data["duration_ms"] = round((time.monotonic() - t0) * 1000.0, 3)
                sanitized = _write_reports(out_dir, report_data)
    except Exception as exc:  # noqa: BLE001
        report_data.update(
            status="error",
            exit_code=2,
            error=report_mod.redact_text(str(exc)),
            duration_ms=round((time.monotonic() - t0) * 1000.0, 3),
        )
        sanitized = _write_reports(out_dir, report_data)

    print(
        json.dumps(
            {
                "status": sanitized["status"],
                "exit_code": sanitized["exit_code"],
                "scenario": sanitized["scenario"],
                "tx_block": sanitized.get("tx_block"),
                "finalized_block": sanitized.get("finalized_block"),
                "extrinsic_id": sanitized.get("extrinsic_id"),
                "error": sanitized.get("error"),
            }
        )
    )
    return int(sanitized["exit_code"])


def _default_sr_root() -> str:
    env_root = os.environ.get("SUBNET_REHEARSAL_ROOT")
    if env_root:
        return env_root
    sibling = Path(__file__).resolve().parent.parent.parent / "subnet-rehearsal"
    if (sibling / "docker-compose.yml").is_file():
        return str(sibling)
    return "."


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", nargs="?", default="wrong-answer", choices=["healthy", "wrong-answer"])
    parser.add_argument("--onchain", action="store_true", help="Run full live Subtensor localnet E2E")
    parser.add_argument(
        "--sr-root",
        default=_default_sr_root(),
        help="Path to SubnetRehearsal checkout (for docker-compose.yml)",
    )
    parser.add_argument("--out", default="rehearsal/artifacts", help="Output directory for reports")
    args = parser.parse_args()
    out_dir = Path(args.out)
    if args.onchain:
        return run_onchain(out_dir, args.scenario, Path(args.sr_root))
    return asyncio.run(run_http_only(out_dir, args.scenario))


if __name__ == "__main__":
    raise SystemExit(main())
