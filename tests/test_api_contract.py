"""The web frontend compiles against a snapshot of this API's OpenAPI schema
(web/src/lib/api/openapi.json -> generated TypeScript types). Fail if it drifts.

Refresh after an intentional API change:
    python web/scripts/export-openapi.py && (cd web && npm run gen:api)
"""
import json
import pathlib

import pytest

from agentops.api.app import create_app
from agentops.api.settings import Settings

SNAPSHOT = pathlib.Path(__file__).resolve().parents[1] / "web" / "src" / "lib" / "api" / "openapi.json"


@pytest.mark.eval_case("API-017")
def test_frontend_openapi_snapshot_matches_api(ev):
    assert SNAPSHOT.exists(), "web/src/lib/api/openapi.json is missing"
    current = create_app(Settings()).openapi()
    snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    ev.observe(paths=len(current["paths"]), schemas=len(current["components"]["schemas"]))
    assert snapshot == current, ("OpenAPI snapshot is stale: run `python web/scripts/export-openapi.py` "
                                 "then `cd web && npm run gen:api`")
