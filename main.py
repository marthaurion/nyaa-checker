"""Nyaa Checker entry point.

    python main.py                     # light-novel tracker (same as `ln`)
    python main.py ln --pages 5        # light-novel tracker with options
    python main.py anime refresh       # anime tracker, see `python main.py anime -h`
"""
import argparse
import io
import os
import sys
from pathlib import Path

from nyaa_checker.anime import cli as animeCLI
from nyaa_checker.ln import scraper as lnCLI

COMMANDS = ("ln", "anime")


def main() -> None:
    # Config, DB and log paths are relative to the project folder, so runs
    # from a scheduler or another folder still find them.
    os.chdir(Path(__file__).resolve().parent)
    # Anime titles contain characters the default Windows console can't print.
    # (stdout is None under pythonw, hence the isinstance check.)
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Nyaa light-novel and anime trackers")
    sub = parser.add_subparsers(dest="command", metavar="{ln,anime}")
    lnCLI.addArguments(sub.add_parser("ln", help="download new light novels (the default)"))
    animeCLI.addArguments(sub.add_parser("anime", help="seasonal anime catalogue and downloads"))

    argv = sys.argv[1:]
    # No sub-command (or only LN flags like --pages) means the light-novel
    # tracker, so existing `python main.py` launchers keep working.
    if not argv or (argv[0] not in COMMANDS and argv[0] not in ("-h", "--help")):
        argv = ["ln"] + argv
    args = parser.parse_args(argv)
    args.run(args)


if __name__ == "__main__":
    main()
