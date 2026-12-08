"""Maintenance commands: ``purge-trash``, ``sweep-storage [--delete]``, ``seed-demo --email ...``,
``create-account --email ...``, ``purge-temporary-accounts``.

Uses the same settings (``.env`` / ``OCR_*``) as the API. Safe to run from several processes or
a scheduler at the same time: rows are claimed with SKIP LOCKED.
"""

import argparse
import asyncio
import getpass
import logging
import sys
from datetime import UTC, datetime

from app.core.config import Settings
from app.core.database import create_database_engine, create_session_factory
from app.schemas.users import RegisterRequest
from app.services.account import AccountService
from app.services.auth import AuthService
from app.services.demo_seed import seed_demo_archive
from app.services.exceptions import Conflict, NotFound
from app.services.storage import LocalFileStorage
from app.services.storage_sweep import StorageSweepService
from app.services.trash import TrashPurgeService


async def purge_trash(settings: Settings) -> int:
    engine = create_database_engine(settings)
    try:
        service = TrashPurgeService(
            create_session_factory(engine), LocalFileStorage(settings.storage_path)
        )
        return await service.purge_all_expired()
    finally:
        await engine.dispose()


async def sweep_storage(settings: Settings, *, delete: bool, grace_hours: float):
    """Report stored files no document references; delete them only when asked."""
    engine = create_database_engine(settings)
    try:
        service = StorageSweepService(
            create_session_factory(engine),
            LocalFileStorage(settings.storage_path),
            grace_seconds=grace_hours * 3600,
        )
        report = await service.find_orphans()
        removed = await service.delete_orphans(report) if delete and report.count else 0
        return report, removed
    finally:
        await engine.dispose()


def print_orphans(report, removed, *, delete: bool, grace_hours: float):
    if not report.count:
        print(f"No unreferenced files older than {grace_hours:g} hour(s).")
        return
    print(
        f"{report.count} unreferenced file(s), {report.size_bytes / 1_048_576:.1f} MiB, "
        f"older than {grace_hours:g} hour(s):"
    )
    for entry in report.files:
        modified = datetime.fromtimestamp(entry.modified_at, UTC).strftime("%Y-%m-%d %H:%M UTC")
        kind = "partial upload" if entry.partial else "stored file"
        print(f"  {entry.name}  {entry.size_bytes:>12,} bytes  {modified}  {kind}")
    if delete:
        print(f"Deleted {removed} file(s).")
    else:
        print("Nothing was deleted. Run again with --delete to remove these files.")


async def seed_demo(settings: Settings, email: str):
    engine = create_database_engine(settings)
    try:
        storage = LocalFileStorage(settings.storage_path)
        return await seed_demo_archive(create_session_factory(engine), storage, settings, email)
    finally:
        await engine.dispose()


async def create_account(settings: Settings, email: str, password: str):
    engine = create_database_engine(settings)
    try:
        auth = AuthService(create_session_factory(engine), settings, None)
        return await auth.register(email, password, permanent=True)
    finally:
        await engine.dispose()


async def purge_temporary_accounts(settings: Settings) -> int:
    engine = create_database_engine(settings)
    try:
        service = AccountService(
            create_session_factory(engine), LocalFileStorage(settings.storage_path)
        )
        return await service.purge_expired_temporary(
            max_age_seconds=settings.temporary_account_lifetime_seconds,
            permanent_emails=settings.permanent_emails,
        )
    finally:
        await engine.dispose()


def read_password() -> str:
    """Ask twice on a terminal; read one line when the password is piped in."""
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\n")
    password = getpass.getpass("Password: ")
    if password != getpass.getpass("Repeat the password: "):
        raise SystemExit("The passwords don't match.")
    return password


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m app.cli", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "purge-trash", help="Permanently delete documents whose 30-day restore window has ended."
    )
    sweep = commands.add_parser(
        "sweep-storage",
        help="List stored files that no document references (for example after a crash).",
    )
    sweep.add_argument(
        "--delete", action="store_true", help="Delete the listed files (default: only list)."
    )
    sweep.add_argument(
        "--grace-hours",
        type=float,
        default=24,
        help="Ignore files younger than this; they may belong to work in progress (default 24).",
    )
    seed = commands.add_parser(
        "seed-demo",
        help="Add demo folders and documents to an existing account (safe to run twice).",
    )
    seed.add_argument("--email", required=True, help="Email of the account to fill.")
    account = commands.add_parser(
        "create-account",
        help="Create a permanent account (its email must be in OCR_PERMANENT_EMAILS).",
    )
    account.add_argument("--email", required=True, help="Email of the new account.")
    commands.add_parser(
        "purge-temporary-accounts",
        help="Delete temporary accounts older than OCR_TEMPORARY_ACCOUNT_LIFETIME_SECONDS.",
    )
    arguments = parser.parse_args(argv)
    settings = Settings()
    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(message)s")
    if arguments.command == "purge-trash":
        count = asyncio.run(purge_trash(settings))
        print(f"Permanently deleted {count} expired document(s).")
    elif arguments.command == "sweep-storage":
        if arguments.grace_hours < 1:
            raise SystemExit("--grace-hours must be at least 1.")
        report, removed = asyncio.run(
            sweep_storage(settings, delete=arguments.delete, grace_hours=arguments.grace_hours)
        )
        print_orphans(report, removed, delete=arguments.delete, grace_hours=arguments.grace_hours)
    elif arguments.command == "create-account":
        email = arguments.email.strip().lower()
        if email not in settings.permanent_emails:
            raise SystemExit(f"Add {email} to OCR_PERMANENT_EMAILS first.")
        try:
            request = RegisterRequest(email=email, password=read_password())
        except ValueError:
            raise SystemExit("Use a valid email and a password of 12 to 128 characters.") from None
        try:
            asyncio.run(create_account(settings, email, request.password.get_secret_value()))
        except Conflict:
            raise SystemExit(f"An account with the email {email} already exists.") from None
        print(f"Created the permanent account {email}.")
    elif arguments.command == "purge-temporary-accounts":
        if not settings.temporary_account_lifetime_seconds:
            raise SystemExit("Set OCR_TEMPORARY_ACCOUNT_LIFETIME_SECONDS first.")
        count = asyncio.run(purge_temporary_accounts(settings))
        print(f"Deleted {count} expired temporary account(s).")
    elif arguments.command == "seed-demo":
        try:
            report = asyncio.run(seed_demo(settings, arguments.email))
        except NotFound:
            raise SystemExit(f"No account with the email {arguments.email}.") from None
        print(f"Folders created: {', '.join(report.folders_created) or 'none (already there)'}")
        print(f"Documents added: {len(report.documents_created)}")
        if report.documents_skipped:
            print(f"Already in the archive (skipped): {len(report.documents_skipped)}")


if __name__ == "__main__":
    main()
