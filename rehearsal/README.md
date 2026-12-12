# SubnetRehearsal Integration

This directory runs **SubnetRehearsal**'s `SubnetAdapter` protocol directly
against this repository's unmodified `template/validator/reward.py`.

Because upstream `reward.py` imports legacy `bt.logging` (removed in
`bittensor==11.3.11`) and `numpy` (for type annotations in `get_rewards()`),
`template_adapter.py` attaches a scoped no-op logging shim and a temporary
`numpy` module shim when `numpy` is absent.

## Run

With `subnet-rehearsal` installed in a Python 3.12 environment:

```sh
# Fast offline HTTP + reward() check (~1s)
PYTHONPATH=rehearsal python rehearsal/run_rehearsal.py healthy
PYTHONPATH=rehearsal python rehearsal/run_rehearsal.py wrong-answer

# Full live Subtensor localnet E2E (requires Docker + SubnetRehearsal checkout)
PYTHONPATH=rehearsal python rehearsal/run_rehearsal.py wrong-answer --onchain --sr-root /path/to/subnet-rehearsal --out rehearsal/artifacts
```

Flags:
- `--onchain`: boot localnet Subtensor via SubnetRehearsal's `docker-compose.yml`, register UIDs, submit `SetWeights`, and verify finalized weights.
- `--sr-root`: path to the `subnet-rehearsal` checkout (defaults to `$SUBNET_REHEARSAL_ROOT` or a sibling `../subnet-rehearsal` directory).
- `--out`: output directory for `report.{json,html,md}` (default: `rehearsal/artifacts`).

Outputs `report.{json,html,md}` (sanitized via `subnet_rehearsal.report.write_report`) and exits `0` on pass, `1` on scoring regression mismatch, `2` on operational error.
