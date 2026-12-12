# SubnetRehearsal Integration

This directory runs **SubnetRehearsal**'s `SubnetAdapter` protocol directly
against this repository's unmodified `template/validator/reward.py`.

Because upstream `reward.py` imports legacy `bt.logging` (removed in
`bittensor==11.3.11`), `template_adapter.py` attaches a scoped no-op logging
shim only when `bt.logging` is absent.

## Run

With `subnet-rehearsal` installed in a Python 3.12 environment:

```sh
PYTHONPATH=rehearsal python rehearsal/run_rehearsal.py healthy
PYTHONPATH=rehearsal python rehearsal/run_rehearsal.py wrong-answer
```

Outputs `rehearsal/artifacts/report.{json,html,md}` and exits `0` on pass,
`1` on scoring regression mismatch.
