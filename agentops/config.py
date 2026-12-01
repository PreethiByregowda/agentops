import os
from decimal import Decimal

from dotenv import load_dotenv

load_dotenv()

# 127.0.0.1, not "localhost": Postgres is published on IPv4 loopback only (docker-compose.yml). "localhost"
# can resolve to ::1 first, and on some hosts (e.g. Windows + Docker Desktop) each new connection then stalls
# until the IPv6 attempt times out (~15-20s) before falling back to IPv4 (PLAT-016).
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://agentops:agentops@127.0.0.1:5433/agentops")
AGENT_DATABASE_URL = os.getenv(
    "AGENT_DATABASE_URL", "postgresql://agent_readonly:agent_readonly@127.0.0.1:5433/agentops"
)
MODEL = os.getenv("AGENTOPS_MODEL", "claude-opus-5-5")
RUN_BUDGET_USD = Decimal(os.getenv("AGENTOPS_RUN_BUDGET_USD", "1.00"))

MAX_AGENT_TURNS = 12
PROVIDER = "anthropic"

# Output-token limits per model call. The gateway may lower max_tokens to fit the
# remaining budget, but never below MIN_OUTPUT_TOKENS (the call is refused instead).
MAX_OUTPUT_TOKENS = int(os.getenv("AGENTOPS_MAX_OUTPUT_TOKENS", "16000"))
MIN_OUTPUT_TOKENS = int(os.getenv("AGENTOPS_MIN_OUTPUT_TOKENS", "1024"))
# Added to the byte-length bound on input tokens to cover tool-use system prompt overhead.
INPUT_OVERHEAD_TOKENS = 2000

# Gateway-owned retries (the SDK's own retries are disabled so every attempt is visible).
MAX_ATTEMPTS = int(os.getenv("AGENTOPS_MAX_ATTEMPTS", "3"))
RETRY_BASE_DELAY_S = 0.5
RETRY_MAX_DELAY_S = 30.0

# Execution lease: how long a worker owns a run without renewing it.
LEASE_SECONDS = int(os.getenv("AGENTOPS_LEASE_SECONDS", "900"))

# Per-statement timeout for agent-generated SQL (also set on the DB role as a backstop).
AGENT_STATEMENT_TIMEOUT_MS = int(os.getenv("AGENTOPS_AGENT_STATEMENT_TIMEOUT_MS", "5000"))

# USD per million tokens: (input, output, cache_read). Cache writes bill at 1.25x input.
PRICING = {
    "claude-opus-5-5": (Decimal("4.00"), Decimal("20.00"), Decimal("0.20")),
    "claude-sonnet-5-5": (Decimal("2.00"), Decimal("10.00"), Decimal("0.20")),
    "claude-haiku-5-5": (Decimal("0.10"), Decimal("0.50"), Decimal("0.01")),
    "claude-opus-5": (Decimal("5.00"), Decimal("25.00"), Decimal("0.50")),
}
