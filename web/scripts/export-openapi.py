"""Write the FastAPI OpenAPI schema to web/src/lib/api/openapi.json (run from the repo root).

    python web/scripts/export-openapi.py        # then: cd web && npm run gen:api

The schema is static (no DB access is needed to build it). tests/test_api_contract.py fails
if this snapshot drifts from the backend.
"""
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from agentops.api.app import create_app  # noqa: E402
from agentops.api.settings import Settings  # noqa: E402

OUT = ROOT / "web" / "src" / "lib" / "api" / "openapi.json"


def spec() -> dict:
    return create_app(Settings()).openapi()


if __name__ == "__main__":
    OUT.write_text(json.dumps(spec(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)}")
