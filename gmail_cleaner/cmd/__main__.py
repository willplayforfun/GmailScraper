"""
Command line: python -m gmail_cleaner.cmd <command>.

senders and preview work from the local data alone. apply, resume and undo change
the mailbox, after asking.
"""
import argparse
import csv
import signal
import sys
import threading
from pathlib import Path

from .. import formats
from . import apply, gmail, mail
from .journal import Journal
from .plan import build_plan
from .rules import RuleError
from .settings import CleanerSettings
from .store import CleanerStore


def _senders(conn, args, show_trashed: bool) -> None:
    print(f"{'count':>7} {'MB':>8} {'unread':>7} {'inbox':>6}  {'newest':<10}  sender")
    for r in mail.sender_stats(conn, show_trashed)[: args.top]:
        print(f"{r['messages']:>7} {r['size'] / 1e6:>8.1f} {r['unread']:>7} {r['inbox']:>6}  "
              f"{formats.date(r['newest']) or '-':<10}  {r['from_addr']}")


def _preview(conn, store: CleanerStore, args, show_trashed: bool,
             protect_sent: bool, protect_chat: bool) -> None:
    plan = build_plan(conn, store.load_rules(), store.load_exclusions(),
                      show_trashed=show_trashed, protect_sent=protect_sent,
                      protect_chat=protect_chat)
    if not plan.results:
        print(f"No rules in {store.rules_dir}")
        return
    for r in plan.results:
        print(f"{r.rule.name}  [{', '.join(r.rule.actions)}]\n"
              f"    matched {len(r.matched)}, would change {len(r.changes)}, "
              f"protected {r.protected}, excluded {r.excluded}, kept {r.kept}, "
              f"trashed by another rule {r.overridden}, already done {r.unchanged}"
              + (f", already in Trash {len(r.trashed)}" if show_trashed else ""))
    t = plan.totals()
    print(f"\nTotal: {t['messages']} messages: trash {t['trash']} ({t['trash_bytes'] / 1e6:.0f} MB), "
          f"archive {t['archive']}, label {t['label']}, mark read {t['mark_read']}")
    for warning in plan.warnings:
        print(f"Warning: {warning}")
    if args.csv:
        _write_csv(conn, plan.changes, args.csv)


def _write_csv(conn, changes: dict, path: Path) -> None:
    rows = mail.message_rows(conn, list(changes))
    with open(path, "w", newline="", encoding="utf-8") as f:
        out = csv.writer(f)
        out.writerow(["message_id", "date", "from", "subject", "actions", "rules"])
        for mid, change in changes.items():
            row = rows[mid]
            out.writerow([mid, formats.date(row["internal_date"]) or "-",
                          _csv_safe(row["from_addr"]), _csv_safe(row["subject"]),
                          " ".join(change.actions), "; ".join(change.rules)])
    print(f"Wrote {path}")


def _csv_safe(text) -> str:
    """Stop spreadsheets running a sender's text as a formula."""
    text = text or ""
    return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


def _caller() -> gmail.Caller:
    """Prints progress; Ctrl+C stops cleanly between requests, twice stops at once."""
    stop = threading.Event()

    def interrupted(*_) -> None:
        print("\nStopping after the current request… (Ctrl+C again to quit now)")
        stop.set()
        signal.signal(signal.SIGINT, signal.default_int_handler)

    signal.signal(signal.SIGINT, interrupted)
    return gmail.Caller(stop, _report)


def _report(what: str, done: int, total: int) -> None:
    count = f": {done:,} of {total:,}" if total else f": {done:,}" if done else ""
    print(f"  {what}{count}")


def _confirmed(question: str) -> bool:
    try:
        return input(f"{question}\n\nType yes to go ahead: ").strip().lower() == "yes"
    except (EOFError, KeyboardInterrupt):
        return False


def _apply(store: CleanerStore, settings, args) -> None:
    db_path = settings.db_path()
    service = gmail.connect(settings.config_dir())
    scope = apply.Scope(rules=tuple(args.rule or ()), limit=args.limit)
    proposal = apply.prepare(service, db_path, store, scope, _caller(),
                             protect_sent=settings.protect_sent,
                             protect_chat=settings.protect_chat)
    signal.signal(signal.SIGINT, signal.default_int_handler)
    if not proposal.items:
        print("There is nothing to change.")
        return
    conn = mail.open_mail(db_path, store.index_path, state_path=store.state_path)
    try:
        rows = mail.message_rows(conn, list(proposal.changes))
        print(f"\nPlan (first {min(len(rows), args.show):,} of {len(proposal.changes):,}):")
        for mid, change in list(proposal.changes.items())[: args.show]:
            row = rows[mid]
            print(f"  {formats.date(row['internal_date']) or '-':<10}  "
                  f"{formats.one_line(row['from_addr'])[:30]:<30}  "
                  f"{formats.one_line(row['subject'])[:40]:<40}  {', '.join(change.actions)}")
        if args.csv:
            _write_csv(conn, proposal.changes, args.csv)
    finally:
        conn.close()
    print()
    if not _confirmed(apply.confirmation(proposal)):
        print("Nothing was changed.")
        return
    outcome = apply.run(service, proposal, store, _caller())
    print(outcome.describe())
    print(f"To undo: python -m gmail_cleaner.cmd undo {outcome.apply_id}")


def _history(store: CleanerStore) -> None:
    summaries = Journal(store.journal_path).summaries()
    if not summaries:
        print("Nothing has been applied.")
    for s in summaries:
        print(f"#{s.id}  {formats.date_time(s.created)}  {s.account}  {s.description}\n"
              f"    {s.status()}")


def _gmail_command(store: CleanerStore, settings, args) -> None:
    if args.command == "history":
        _history(store)
    elif args.command == "apply":
        _apply(store, settings, args)
    elif args.command == "undo":
        if _confirmed(apply.undo_confirmation(store, args.id)):
            service = gmail.connect(settings.config_dir())
            print(apply.undo(service, store, args.id, _caller()).describe(undo=True))
    else:
        summary = Journal(store.journal_path).summary(args.id)
        if summary is None or not summary.can_resume:
            raise gmail.ApplyError(f"There is nothing to resume for apply #{args.id}.")
        if _confirmed(f"Resume apply #{args.id} ({summary.description}) on {summary.account}?\n"
                      f"{summary.status()}"):
            service = gmail.connect(settings.config_dir())
            print(apply.resume(service, store, args.id, _caller()).describe())


def _positive(text: str) -> int:
    number = int(text)
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return number


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="gmail_cleaner.cmd", description=__doc__)
    parser.add_argument("--data-dir", type=Path,
                        help="The scraper's data folder (default: from settings.json)")
    sub = parser.add_subparsers(dest="command", required=True)
    senders = sub.add_parser("senders", help="Biggest senders")
    senders.add_argument("--top", type=int, default=50)
    preview = sub.add_parser("preview", help="What the rules would do")
    preview.add_argument("--csv", type=Path, help="Also write every planned message to a CSV file")
    applying = sub.add_parser("apply", help="Review the plan and carry it out")
    applying.add_argument("--rule", action="append", help="Only this rule's changes (repeatable)")
    applying.add_argument("--limit", type=_positive, help="Only the newest N messages")
    applying.add_argument("--show", type=_positive, default=20, help="Messages to list (default 20)")
    applying.add_argument("--csv", type=Path, help="Write every message to be changed to a CSV file")
    sub.add_parser("history", help="Past applies")
    for name, text in (("undo", "Undo an apply"), ("resume", "Finish an apply")):
        sub.add_parser(name, help=text).add_argument("id", type=int, help="Number from history")
    args = parser.parse_args(argv)

    settings = CleanerSettings.load()
    if args.data_dir:
        settings.data_dir = str(args.data_dir)
    store = CleanerStore(settings.data_root(), settings.rules_dir)
    try:
        if args.command not in ("senders", "preview"):
            _gmail_command(store, settings, args)
            return
        conn = mail.open_mail(settings.db_path(), store.index_path, state_path=store.state_path)
        try:
            if args.command == "senders":
                _senders(conn, args, not settings.ignore_trashed)
            else:
                _preview(conn, store, args, not settings.ignore_trashed,
                         settings.protect_sent, settings.protect_chat)
        finally:
            conn.close()
    except (OSError, RuleError, gmail.ApplyError) as exc:
        sys.exit(f"Error: {exc}")


if __name__ == "__main__":
    main()
