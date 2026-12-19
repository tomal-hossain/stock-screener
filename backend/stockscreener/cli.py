"""Command line entry: python -m stockscreener.cli <command>"""
import argparse
import logging
import sys


def main(argv=None):
    p = argparse.ArgumentParser(prog="stockscreener")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate", help="create/upgrade database tables")
    b = sub.add_parser("backfill", help="load history for A/B stocks + DSEX")
    b.add_argument("--codes", nargs="*")
    b.add_argument("--since")
    b.add_argument("--force", action="store_true", help="reload even if history exists")
    sub.add_parser("eod", help="after-close daily update")
    s = sub.add_parser("signals", help="run the signal job (live, ~14:10)")
    s.add_argument("--push", action="store_true", help="send FCM push (not used)")
    s.add_argument("--force", action="store_true", help="run even if market did not trade today")
    bt = sub.add_parser("backtest", help="run backtests and write a report")
    bt.add_argument("--quick", action="store_true")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stdout)

    if args.cmd == "migrate":
        from . import db
        db.migrate()
        print("migrated")
    elif args.cmd == "backfill":
        from . import ingest
        ingest.backfill(args.codes, args.since, skip_existing=not args.force)
    elif args.cmd == "eod":
        from . import ingest
        ingest.eod_update()
    elif args.cmd == "signals":
        from . import daily
        daily.run(push=args.push, force=args.force)
    elif args.cmd == "backtest":
        from . import research
        research.main(quick=args.quick)


if __name__ == "__main__":
    main()
