"""Access-code authentication.

Codes are never stored: the server holds `name=sha256(code)` pairs and compares digests in
constant time. The authenticated identity (`access:<name>`) is what the platform records as
`decided_by` / `created_by`; request bodies cannot supply it.

    python -m agentops.api.auth new reviewer-1     # prints a fresh code + the env entry
"""
import hashlib
import hmac
import secrets
import sys
from dataclasses import dataclass


@dataclass(frozen=True)
class Identity:
    name: str

    @property
    def principal(self) -> str:
        return f"access:{self.name}"


def hash_code(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def authenticate(authorization: str | None, codes: dict[str, str]) -> Identity | None:
    if not authorization or not codes:
        return None
    scheme, _, token = authorization.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token or len(token) > 256:
        return None
    digest = hash_code(token)
    match = None
    for name, expected in codes.items():  # compare against every entry: no early exit timing signal
        if hmac.compare_digest(digest, expected):
            match = name
    return Identity(match) if match else None


def _main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] != "new":
        print("usage: python -m agentops.api.auth new <name>", file=sys.stderr)
        return 2
    code = secrets.token_urlsafe(24)
    print(f"access code (give to the user, store nowhere else): {code}")
    print(f"env entry: {argv[1]}={hash_code(code)}")
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
