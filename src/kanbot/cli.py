"""Command line entry point."""

import argparse
import os
from contextlib import suppress
from pathlib import Path

from kanbot import __doc__ as DESCRIPTION
from kanbot import __version__
from kanbot.checkins import DEFAULT_MINUTES
from kanbot.db import Database
from kanbot.web import make_server


def default_database():
    env = os.environ.get
    return env("KANBOT_DB") or str(Path.cwd() / "kanban.db")


def main(argv=None):
    env = os.environ.get
    database = argparse.ArgumentParser(add_help=False)
    database.add_argument(
        "--db",
        default=default_database(),
        help="SQLite database file (env KANBOT_DB; default: kanban.db here)",
    )
    # On a subcommand, --db can come before or after it.
    database_again = argparse.ArgumentParser(add_help=False)
    database_again.add_argument("--db", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    parser = argparse.ArgumentParser(description=DESCRIPTION, parents=[database])
    parser.add_argument("--version", action="version", version=f"kanbot {__version__}")
    parser.add_argument("--port", type=int, default=int(env("KANBOT_PORT", "8787")))
    parser.add_argument(
        "--backup-dir",
        default=env("KANBOT_BACKUP_DIR"),
        help="Where to keep SQLite backups (default: backups/ beside the database)",
    )
    parser.add_argument(
        "--checkin-minutes",
        type=int,
        default=int(env("KANBOT_CHECKIN_MINUTES", str(DEFAULT_MINUTES))),
        help="The check-in job's interval when the board first creates it: ask about "
        "assigned in-progress and blocked tickets that have been quiet this long, on the "
        f"same period (default {DEFAULT_MINUTES}; 0 creates the job switched off; env "
        "KANBOT_CHECKIN_MINUTES). After that, change it in the Activity tab or "
        "PATCH /api/jobs/checkins. kanbot-runner runs the job.",
    )
    commands = parser.add_subparsers(dest="command", title="commands", metavar="")
    commands.add_parser(
        "migrate", parents=[database_again], help="Bring the database schema up to date, then exit"
    )
    watch = commands.add_parser(
        "watch",
        help="Follow an agent run's transcript until it ends, then print how to resume it",
    )
    watch.add_argument("run", nargs="?", type=int, help="The run's number")
    watch.add_argument("--ticket", type=int, help="Watch the ticket's latest run instead")
    watch.add_argument(
        "--url",
        default=env("KANBOT_URL", "http://127.0.0.1:8787"),
        help="Kanbot's address (env KANBOT_URL)",
    )
    watch.add_argument(
        "--no-follow", action="store_true", help="Print the transcript so far and exit"
    )
    args = parser.parse_args(argv)

    if args.command == "watch":
        from kanbot.watch import main as watch_main

        watch_main(args)
        return

    if args.command == "migrate":
        db = Database(args.db)
        try:
            before, head = db.revisions()
            db.upgrade()
        finally:
            db.close()
        print(f"{db}: {'already at' if before == head else 'upgraded to'} revision {head}")
        return
    db = Database(args.db)
    backup_dir = args.backup_dir or (db.path.parent / "backups" if db.path else None)
    try:
        server = make_server(
            db,
            args.port,
            backup_dir,
            checkin_minutes=args.checkin_minutes,
        )
    except RuntimeError as error:
        parser.exit(1, f"kanbot: {error}\n")
    print(f"Kanbot {__version__} running on 127.0.0.1:{server.server_port} (db: {db})", flush=True)
    with suppress(KeyboardInterrupt):
        server.serve_forever()
