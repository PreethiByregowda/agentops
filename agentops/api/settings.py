"""API settings. Everything security-relevant fails closed when unset."""
import os
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Callable

from .. import config

_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class Limit:
    requests: int
    window_s: float


def parse_access_codes(raw: str | None) -> dict[str, str]:
    """`name=<sha256 hex>,name2=<sha256 hex>` -> {name: hash}. Invalid entries are an error."""
    codes: dict[str, str] = {}
    for entry in filter(None, (e.strip() for e in (raw or "").split(","))):
        name, sep, digest = entry.partition("=")
        name, digest = name.strip(), digest.strip().lower()
        if not sep or not _NAME.match(name) or not _SHA256.match(digest):
            raise ValueError(f"invalid AGENTOPS_ACCESS_CODES entry for {name or '<blank>'!r}: "
                             "expected name=<64 hex chars> (generate with `python -m agentops.api.auth new <name>`)")
        if name in codes:
            raise ValueError(f"duplicate access code name {name!r}")
        codes[name] = digest
    return codes


@dataclass
class Settings:
    access_codes: dict[str, str] = field(default_factory=dict)   # name -> sha256(code)
    live_enabled: bool = False
    daily_live_cap_usd: Decimal = Decimal("5.00")
    run_budget_usd: Decimal = config.RUN_BUDGET_USD
    max_concurrent_executions: int = 2
    simulation_step_delay_s: float = 0.75
    trust_proxy: bool = False    # honour X-Forwarded-For (only behind a proxy you control)
    read_limit: Limit = Limit(120, 60)
    mutation_limit: Limit = Limit(20, 60)
    run_creation_limit: Limit = Limit(10, 3600)
    auth_failure_limit: Limit = Limit(10, 600)
    # Test hooks: run executions synchronously; supply the gateway used for live runs.
    execute_inline: bool = False
    live_gateway_factory: Callable | None = None

    @classmethod
    def from_env(cls) -> "Settings":
        live_flag = os.getenv("AGENTOPS_LIVE_ENABLED") == "1"
        return cls(
            access_codes=parse_access_codes(os.getenv("AGENTOPS_ACCESS_CODES")),
            # Live execution needs an explicit opt-in AND a key: a dev box with a key never spends by accident.
            live_enabled=live_flag and bool(os.getenv("ANTHROPIC_API_KEY")),
            daily_live_cap_usd=Decimal(os.getenv("AGENTOPS_DAILY_LIVE_CAP_USD", "5.00")),
            max_concurrent_executions=int(os.getenv("AGENTOPS_MAX_CONCURRENT_EXECUTIONS", "2")),
            simulation_step_delay_s=float(os.getenv("AGENTOPS_SIMULATION_STEP_DELAY_S", "0.75")),
            trust_proxy=os.getenv("AGENTOPS_TRUST_PROXY") == "1",
        )
