import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_DIR = Path("logs")


def setupLogging(fileName: str, rotateEachRun: bool = False) -> None:
    """Verbose INFO log to logs/<fileName>; the console only shows warnings
    and errors (routine progress is printed directly).

    rotateEachRun: start a fresh file every run, keeping the previous run as
    <fileName>.1. Otherwise the file rotates by size."""
    logPath = LOG_DIR / fileName
    logPath.parent.mkdir(parents=True, exist_ok=True)

    if rotateEachRun:
        # maxBytes=0 disables size-based rotation; we roll over once per run instead.
        fileHandler = RotatingFileHandler(logPath, maxBytes=0, backupCount=1, encoding="utf-8")
        if logPath.exists() and logPath.stat().st_size > 0:
            fileHandler.doRollover()
    else:
        fileHandler = RotatingFileHandler(logPath, maxBytes=2_000_000, backupCount=2, encoding="utf-8")
    fileHandler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    fileHandler.setLevel(logging.INFO)

    consoleHandler = logging.StreamHandler()
    consoleHandler.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    consoleHandler.setLevel(logging.WARNING)

    logging.basicConfig(level=logging.INFO, handlers=[fileHandler, consoleHandler])
