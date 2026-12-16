"""Print a pairing URL and code for a new device using the owner's IdentityStore."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path

from dotenv import load_dotenv

from tizzai.live.identity import IdentityError, IdentityStore

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_URL_BASE = "http://localhost:5173"


def _capabilities(value: str) -> list[str]:
    return [part.strip() for part in value.split(",") if part.strip()]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tizzai-pair", description="Create a one-time pairing link for a Tizzai device."
    )
    parser.add_argument(
        "--capabilities",
        help="comma-separated capabilities (default: all; e.g. view,annotate,control,voice)",
    )
    parser.add_argument(
        "--url-base",
        default=DEFAULT_URL_BASE,
        help=f"server URL base (default: {DEFAULT_URL_BASE})",
    )
    args = parser.parse_args(argv)
    capabilities = _capabilities(args.capabilities) if args.capabilities is not None else None
    # Match the server: TIZZAI_STATE_DIR may come from the repository's .env.
    load_dotenv(REPO_ROOT / ".env")
    identity = IdentityStore()
    try:
        pairing = identity.create_pairing(capabilities=capabilities)
    except IdentityError as error:
        parser.error(str(error))
    url = f"{args.url_base.rstrip('/')}/?pair={pairing['token']}"
    print(f"Pairing URL: {url}")
    print(f"Pairing code: {pairing['code']}")
    print(f"Capabilities: {', '.join(pairing['capabilities'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
