"""Trusted terminal controls, including human review of an exact saved draft."""

import argparse
import getpass
import json
import sys
from pathlib import Path

import psycopg

from mass_assistant.auth import authenticate, logout_session
from mass_assistant.sql.database import connect, initialize_database
from mass_assistant.sql.service import RMVService


def main():
    parser = argparse.ArgumentParser(description="Project L synthetic RMV demo; no real agency actions or payments.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Initialize PostgreSQL and synthetic fixtures without overwriting existing data")
    commands.add_parser("accounts", help="Operator view of synthetic residents; does not sign in")
    commands.add_parser("audit", help="Operator view of workflow audit events")
    seed_logins = commands.add_parser("seed-demo-logins", help="Explicitly create only missing logins for the synthetic R001-R030 demo")
    seed_logins.add_argument("--json", action="store_true", help="Print the resident/email/scenario reference as JSON")
    seed_logins.add_argument("--credentials-file", type=Path, help="Generate missing passwords and save known credentials to a private local JSON file")
    status = commands.add_parser("status")
    status.add_argument("license_id", nargs="?")
    prepare = commands.add_parser("prepare")
    prepare.add_argument("license_id")
    for command in ("draft", "review", "execute"):
        subparser = commands.add_parser(command)
        subparser.add_argument("draft_id")
    receipt = commands.add_parser("receipt")
    receipt.add_argument("receipt_id")
    args = parser.parse_args()
    if args.command == "seed-demo-logins":
        from mass_assistant.demo_logins import run_seed_command

        return run_seed_command(json_output=args.json, credentials_file=args.credentials_file)
    token = None
    try:
        if args.command == "init":
            print(json.dumps(initialize_database(), indent=2))
            return 0
        if args.command in {"accounts", "audit"}:
            with connect() as connection:
                query = (
                    "SELECT r.resident_id,r.full_name,l.license_id,l.expires_on,l.status,l.renewal_channel "
                    "FROM residents r JOIN licenses l USING(resident_id) ORDER BY resident_id"
                ) if args.command == "accounts" else "SELECT * FROM audit_events ORDER BY event_id"
                result = {"demo": True, "data": list(connection.execute(query))}
        else:
            if not sys.stdin.isatty():
                print("This command requires an interactive human terminal and password sign-in.", file=sys.stderr)
                return 2
            email = input("Demo account email: ")
            token = authenticate(email, getpass.getpass("Password: "))
            if not token:
                print("Invalid email or password.", file=sys.stderr)
                return 1
            service = RMVService(session_token=token)
            if args.command == "status":
                result = service.get_status(args.license_id)
            elif args.command == "prepare":
                result = service.prepare_renewal(args.license_id)
            elif args.command in {"draft", "review"}:
                result = service.get_draft(args.draft_id)
                if args.command == "review" and result["ok"]:
                    print("SYNTHETIC RMV RENEWAL — HUMAN REVIEW (no real charge)")
                    print(json.dumps(result["data"], indent=2))
                    if input("Type CONFIRM to approve this exact saved draft, or Enter to cancel: ") != "CONFIRM":
                        print("Cancelled. No approval recorded.")
                        return 0
                    result = service.confirm_draft(args.draft_id, result["data"]["draft_hash"])
            elif args.command == "execute":
                result = service.execute_renewal(args.draft_id)
            else:
                result = service.get_receipt(args.receipt_id)
        print(json.dumps(result, indent=2))
        return 0 if result.get("ok", True) else 1
    except (psycopg.Error, ValueError):
        print("Database operation failed. Check PostgreSQL, DATABASE_URL, and schema setup.", file=sys.stderr)
        return 1
    finally:
        if token:
            logout_session(token)


if __name__ == "__main__":
    raise SystemExit(main())
