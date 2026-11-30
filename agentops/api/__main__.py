"""Serve the API: python -m agentops.api [--host 127.0.0.1] [--port 8000]

Always a single worker: executions run on threads in this process and rate-limit counters
are in memory (see docs/API.md). Binds to localhost unless told otherwise.
"""
import argparse

import uvicorn

from .app import create_app


def main() -> None:
    p = argparse.ArgumentParser(prog="agentops.api")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    args = p.parse_args()
    # Passing an app object (not an import string) makes uvicorn refuse workers > 1.
    uvicorn.run(create_app(), host=args.host, port=args.port, workers=1)


if __name__ == "__main__":
    main()
