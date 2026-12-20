"""Local review of staged documents. No public write endpoint."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kaoyan.config import get_settings
from kaoyan.releases import Releases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", help="staging database, defaults to KAOYAN_DB")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("inbox").add_argument("--school")
    for name in ("bootstrap", "history"):
        commands.add_parser(name)
    for name in ("update", "withdraw"):
        commands.add_parser(name).add_argument("doc_id")
    for name in ("approve", "reject", "rollback", "show"):
        sub = commands.add_parser(name)
        sub.add_argument("version")
        if name != "show":
            sub.add_argument("--reviewer", required=True)
            sub.add_argument("--reason", required=True)
        if name == "approve":
            sub.add_argument("--accept-changes", action="store_true")
    args = parser.parse_args()
    settings = get_settings()
    if args.db:
        settings = settings.model_copy(update={"kaoyan_db": str(Path(args.db).resolve())})
    releases = Releases(settings)
    try:
        if args.action == "history":
            result = releases.history()
        elif args.action == "inbox":
            result = {"items": releases.inbox(args.school)}
        elif args.action == "show":
            result = releases.show(args.version)
        elif args.action in ("approve", "reject", "rollback"):
            result = releases.decide(
                args.version,
                args.action,
                args.reviewer,
                args.reason,
                accept_changes=getattr(args, "accept_changes", False),
            )
        else:
            result = releases.prepare(args.action, getattr(args, "doc_id", None))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(result.get("state") == "failed")


if __name__ == "__main__":
    raise SystemExit(main())
