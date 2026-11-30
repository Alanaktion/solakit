"""Inspect uncertain email submissions and record an independently verified outcome."""

import argparse
import asyncio
from pathlib import Path

from solakit.config import DEFAULT_CONFIG, load_config, resolve_profile
from solakit.runtime import DataDirectoryLock, OwnershipError
from solakit.storage.evidence import StorageError
from solakit.storage.store import Store
from solakit.tools.email.repository import EmailRepository


async def run(args: argparse.Namespace) -> None:
    profile = resolve_profile(
        load_config(args.config), args.profile, base=args.config.resolve().parent
    )
    if not (profile.data_dir / "state.db").is_file():
        raise ValueError("Existing operational state is required")
    owner = DataDirectoryLock(profile.data_dir)
    store = Store(profile.data_dir)
    owner.acquire()
    try:
        await store.start()
        if args.message_id:
            record = EmailRepository(store).resolve(
                args.message_id,
                accepted=args.outcome == "accepted",
                operator_evidence=args.evidence,
            )
            print(f"{record.message_id} {record.outcome}")
        else:
            for record in EmailRepository(store).pending():
                print(f"{record.message_id} {record.created_at.isoformat()}")
    finally:
        try:
            await store.stop()
        finally:
            owner.release()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--profile", default="default")
    parser.add_argument("--message-id", help="Exact outgoing Message-ID including angle brackets")
    parser.add_argument("--outcome", choices=("accepted", "not-accepted"))
    parser.add_argument("--evidence", help="Reference to the verified relay outcome")
    args = parser.parse_args()
    supplied = (args.message_id, args.outcome, args.evidence)
    if any(value is not None for value in supplied) and not all(
        value and value.strip() for value in supplied
    ):
        parser.error("Reconciliation requires --message-id, --outcome and --evidence")
    if args.evidence and len(args.evidence) > 512:
        parser.error("Evidence reference is limited to 512 characters")
    try:
        asyncio.run(run(args))
    except (KeyError, OSError, OwnershipError, StorageError, ValueError) as error:
        parser.exit(1, f"Email reconciliation failed. {error}\n")


if __name__ == "__main__":
    main()
