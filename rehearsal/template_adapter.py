"""SubnetAdapter wrapping the real template/validator/reward.py under bittensor v11."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import time
import types
from collections.abc import Sequence
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from subnet_rehearsal.adapter import Observation

_NO_PROXY = build_opener(ProxyHandler({}))
_REPO_ROOT = Path(__file__).resolve().parent.parent
_MAX_RESPONSE_BYTES = 1024 * 1024


class _NoopLogger:
    def debug(self, *args: object, **kwargs: object) -> None:
        return

    def info(self, *args: object, **kwargs: object) -> None:
        return

    def warning(self, *args: object, **kwargs: object) -> None:
        return

    def error(self, *args: object, **kwargs: object) -> None:
        return

    def trace(self, *args: object, **kwargs: object) -> None:
        return

    def success(self, *args: object, **kwargs: object) -> None:
        return

    def exception(self, *args: object, **kwargs: object) -> None:
        return


def load_template_reward():
    """Import template/validator/reward.py directly without mutating global bittensor.

    Upstream reward.py calls `bt.logging.info(...)` (removed in bittensor v11)
    and imports `numpy` only for get_rewards()'s annotation.
    """
    reward_path = _REPO_ROOT / "template" / "validator" / "reward.py"
    injected_np = False
    if "numpy" not in sys.modules and importlib.util.find_spec("numpy") is None:
        np_mod = types.ModuleType("numpy")
        np_mod.ndarray = list
        np_mod.array = list
        sys.modules["numpy"] = np_mod
        injected_np = True
    try:
        spec = importlib.util.spec_from_file_location("template_reward_module", reward_path)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Could not load {reward_path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.bt = types.SimpleNamespace(logging=_NoopLogger())
        return module.reward
    finally:
        if injected_np:
            sys.modules.pop("numpy", None)


class TemplateRewardAdapter:
    """Queries POST /dummy on loopback miners and scores with template reward()."""

    name = "bittensor-subnet-template-reward"

    def __init__(self, *, dummy_input: int = 21, timeout_s: float = 3.0) -> None:
        self.dummy_input = dummy_input
        self.timeout_s = timeout_s
        self._reward_fn = load_template_reward()

    def _post_dummy(self, endpoint: str) -> tuple[int, float, dict]:
        url = f"{endpoint.rstrip('/')}/dummy"
        parsed_url = urlsplit(url)
        if parsed_url.scheme not in {"http", "https"}:
            raise ValueError(f"Unsupported URL scheme {parsed_url.scheme!r}")
        body = json.dumps({"dummy_input": self.dummy_input}).encode("utf-8")
        req = Request(
            url,
            data=body,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        t0 = time.monotonic()
        with _NO_PROXY.open(req, timeout=self.timeout_s) as resp:
            raw_bytes = resp.read(_MAX_RESPONSE_BYTES + 1)
            if len(raw_bytes) > _MAX_RESPONSE_BYTES:
                raise ValueError(f"Response body exceeded {_MAX_RESPONSE_BYTES} bytes")
            raw = raw_bytes.decode("utf-8")
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            return int(resp.status), elapsed_ms, json.loads(raw)

    async def query(self, endpoint: str) -> Observation:
        t0 = time.monotonic()
        try:
            status_code, elapsed_ms, payload = await asyncio.to_thread(self._post_dummy, endpoint)
            output = payload.get("dummy_output")
            sig = float(self._reward_fn(self.dummy_input, output))
            return Observation(
                endpoint=endpoint,
                ok=status_code == 200,
                latency_ms=round(elapsed_ms, 3),
                status_code=status_code,
                payload=payload,
                score_signal=sig,
            )
        except (HTTPError, URLError, OSError, ValueError, TypeError, TimeoutError) as exc:
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            return Observation(
                endpoint=endpoint,
                ok=False,
                latency_ms=round(elapsed_ms, 3),
                score_signal=0.0,
                error=str(exc),
            )

    def score(self, observations: Sequence[Observation]) -> dict[int, float]:
        if not observations:
            return {}
        raw = {
            obs.uid: (float(obs.score_signal) if obs.ok and obs.score_signal is not None else 0.0)
            for obs in observations
        }
        total = sum(raw.values())
        if total <= 0.0:
            equal = 1.0 / len(observations)
            return {obs.uid: equal for obs in observations}
        return {uid: val / total for uid, val in raw.items()}
