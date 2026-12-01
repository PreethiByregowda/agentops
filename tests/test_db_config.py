"""Database connection defaults must match how docker-compose publishes Postgres.

Regression (found 2026-12-01): after Postgres was published on 127.0.0.1 only, the default
`localhost` URLs resolved to ::1 first. On Windows + Docker Desktop each *new* connection then
stalled ~15-20s before falling back to IPv4. The API opens one connection per worker thread, so
concurrent requests hung past the web server's 10s timeout and pages showed "Can't reach the API".
"""
import pathlib
import re
import subprocess
import sys
from urllib.parse import urlsplit

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _published_postgres_host() -> str:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    m = re.search(r'-\s*"([0-9.]+):5433:5432"', compose)
    assert m, "docker-compose.yml must publish Postgres as \"<host-ip>:5433:5432\""
    return m.group(1)


def _config_defaults() -> tuple[str, str]:
    # Fresh interpreter: no DATABASE_URL overrides and no .env file, so we see the code defaults.
    code = ("import dotenv; dotenv.load_dotenv = lambda *a, **k: False\n"
            "from agentops import config; print(config.DATABASE_URL); print(config.AGENT_DATABASE_URL)")
    env = {k: v for k, v in __import__("os").environ.items() if k not in ("DATABASE_URL", "AGENT_DATABASE_URL")}
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, check=True)
    platform_url, agent_url = out.stdout.split()
    return platform_url, agent_url


@pytest.mark.eval_case("PLAT-016")
def test_database_defaults_match_published_postgres_address(ev):
    published = _published_postgres_host()
    platform_url, agent_url = _config_defaults()
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    example_urls = re.findall(r"^(?:AGENT_)?DATABASE_URL=(\S+)", env_example, flags=re.M)
    conftest = (ROOT / "tests" / "conftest.py").read_text(encoding="utf-8")
    harness_url = re.search(r'AGENTOPS_TEST_ADMIN_URL", "([^"]+)"', conftest).group(1)

    hosts = {name: urlsplit(url).hostname for name, url in
             [("config DATABASE_URL", platform_url), ("config AGENT_DATABASE_URL", agent_url),
              *[(f".env.example #{i + 1}", u) for i, u in enumerate(example_urls)], ("test harness", harness_url)]}
    ev.observe(published=published, hosts=hosts)
    assert published == "127.0.0.1", "Postgres should be published on IPv4 loopback only"
    assert len(example_urls) == 2
    for name, host in hosts.items():
        assert host == published, f"{name} connects to {host!r}, but Postgres is published on {published}"
        assert host != "localhost"
