"""Command line: python -m gmail_cleaner.cmd {senders,preview}. Read-only for mail."""
import argparse
import csv
import sys
from datetime import datetime
from pathlib import Path

from . import mail
from .plan import build_plan
from .rules import RuleError
from .settings import CleanerSettings
from .store import CleanerStore


def _date(ms) -> str:
    return datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d") if ms else "-"


def _senders(conn, args) -> None:
    print(f"{'count':>7} {'MB':>8} {'unread':>7} {'inbox':>6}  {'newest':<10}  sender")
    for r in mail.sender_stats(conn)[: args.top]:
        print(f"{r['messages']:>7} {r['size'] / 1e6:>8.1f} {r['unread']:>7} {r['inbox']:>6}  "
              f"{_date(r['newest']):<10}  {r['from_addr']}")


def _preview(conn, store: CleanerStore, args) -> None:
    plan = build_plan(conn, store.load_rules(), store.load_exclusions())
    if not plan.results:
        print(f"No rules in {store.rules_dir}")
        return
    for r in plan.results:
        print(f"{r.rule.name}  [{', '.join(r.rule.actions)}]\n"
              f"    matched {len(r.matched)}, would change {len(r.changes)}, "
              f"protected {r.protected}, excluded {r.excluded}, kept {r.kept}, "
              f"trashed by another rule {r.overridden}, already done {r.unchanged}")
    t = plan.totals()
    print(f"\nTotal: {t['messages']} messages: trash {t['trash']} ({t['trash_bytes'] / 1e6:.0f} MB), "
          f"archive {t['archive']}, label {t['label']}, mark read {t['mark_read']}")
    for warning in plan.warnings:
        print(f"Warning: {warning}")
    if args.csv:
        rows = mail.message_rows(conn, list(plan.changes))
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            out = csv.writer(f)
            out.writerow(["message_id", "date", "from", "subject", "actions", "rules"])
            for mid, change in plan.changes.items():
                row = rows[mid]
                out.writerow([mid, _date(row["internal_date"]), _csv_safe(row["from_addr"]),
                              _csv_safe(row["subject"]), " ".join(change.actions),
                              "; ".join(change.rules)])
        print(f"Wrote {args.csv}")


def _csv_safe(text) -> str:
    """Stop spreadsheets running a sender's text as a formula."""
    text = text or ""
    return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="gmail_cleaner.cmd", description=__doc__)
    parser.add_argument("--data-dir", type=Path,
                        help="The scraper's data folder (default: from settings.json)")
    sub = parser.add_subparsers(dest="command", required=True)
    senders = sub.add_parser("senders", help="Biggest senders")
    senders.add_argument("--top", type=int, default=50)
    preview = sub.add_parser("preview", help="What the rules would do")
    preview.add_argument("--csv", type=Path, help="Also write every planned message to a CSV file")
    args = parser.parse_args(argv)

    settings = CleanerSettings.load()
    if args.data_dir:
        settings.data_dir = str(args.data_dir)
    store = CleanerStore(settings.data_root(), settings.rules_dir)
    try:
        conn = mail.open_mail(settings.db_path(), store.index_path)
        try:
            if args.command == "senders":
                _senders(conn, args)
            else:
                _preview(conn, store, args)
        finally:
            conn.close()
    except (FileNotFoundError, RuleError) as exc:
        sys.exit(f"Error: {exc}")


if __name__ == "__main__":
    main()
