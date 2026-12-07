"""Mint identity tokens for the seeded users, standing in for the identity service.

uv run dev-token office-maine
uv run dev-token --list
"""

import argparse
from datetime import UTC, datetime

from prior_auth.config import get_settings
from prior_auth.identity import issue_token
from prior_auth.seed import USERS, USERS_BY_HANDLE


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "handle",
        nargs="?",
        choices=sorted(USERS_BY_HANDLE),
        help="which seeded user to mint a token for",
    )
    parser.add_argument("--list", action="store_true", help="list the seeded users")
    args = parser.parse_args()

    if args.list or args.handle is None:
        for user in USERS:
            print(f"{user.handle:<18} {user.role.value:<9} {user.display_name}  ({user.id})")
        return

    user = USERS_BY_HANDLE[args.handle]
    print(issue_token(get_settings(), user.id, user.role, datetime.now(UTC)))


if __name__ == "__main__":
    main()
