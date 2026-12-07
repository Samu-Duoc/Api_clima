import argparse
import getpass
import sys
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from database.connection import SessionLocal
from services.monitor_admin import (
    issue_device_enrollment,
    provision_device,
    provision_user,
    revoke_device_credential,
    revoke_user_credential,
    rotate_device_credential,
    rotate_user_credential,
)


def _read_token() -> str:
    token = getpass.getpass("Credential (input hidden): ")
    confirmation = getpass.getpass("Confirm credential (input hidden): ")
    if token != confirmation:
        raise ValueError("Credential entries did not match")
    return token


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Provision monitor credentials")
    subparsers = parser.add_subparsers(dest="command", required=True)

    for name in ("provision-device", "rotate-device"):
        command = subparsers.add_parser(name)
        command.add_argument("device_id", type=UUID)

    command = subparsers.add_parser("revoke-device")
    command.add_argument("credential_id", type=UUID)

    command = subparsers.add_parser("issue-device-enrollment")
    command.add_argument("device_id", type=UUID)
    command.add_argument("--expires-minutes", type=int, default=20)
    command.add_argument(
        "--replace-active",
        action="store_true",
        help="Revoke current device credentials before issuing the enrollment code",
    )

    command = subparsers.add_parser("provision-user")
    command.add_argument("subject")
    command.add_argument("--scopes", nargs="+", required=True)

    for name in ("rotate-user", "revoke-user"):
        command = subparsers.add_parser(name)
        command.add_argument("credential_id", type=UUID)
    return parser


def main() -> int:
    parser = _build_parser()
    args = parser.parse_args()
    if SessionLocal is None:
        parser.error("Database configuration is missing")

    actor_subject = getpass.getuser()
    try:
        with SessionLocal() as db:
            if args.command == "provision-device":
                credential_id = provision_device(
                    db, args.device_id, _read_token(), actor_subject
                )
            elif args.command == "issue-device-enrollment":
                enrollment_code = issue_device_enrollment(
                    db,
                    args.device_id,
                    actor_subject,
                    args.expires_minutes,
                    args.replace_active,
                )
            elif args.command == "rotate-device":
                credential_id = rotate_device_credential(
                    db, args.device_id, _read_token(), actor_subject
                )
            elif args.command == "revoke-device":
                revoke_device_credential(db, args.credential_id, actor_subject)
                credential_id = args.credential_id
            elif args.command == "provision-user":
                credential_id = provision_user(
                    db, args.subject, _read_token(), args.scopes, actor_subject
                )
            elif args.command == "rotate-user":
                credential_id = rotate_user_credential(
                    db, args.credential_id, _read_token(), actor_subject
                )
            else:
                revoke_user_credential(db, args.credential_id, actor_subject)
                credential_id = args.credential_id
        if args.command == "issue-device-enrollment":
            print(
                "Enrollment code (one-time, shown only now): "
                f"{enrollment_code}"
            )
            return 0
        print(f"Completed: {args.command}; credential_id={credential_id}")
        return 0
    except ValueError as exc:
        print(f"Operation rejected: {exc}", file=sys.stderr)
        return 2
    except SQLAlchemyError as exc:
        print(f"Database operation failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    except EOFError:
        print("Credential input was interrupted", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
