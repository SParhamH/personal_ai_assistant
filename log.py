"""log.py - saves errors to logs/errors.log, so problems can be checked after they happen."""
import logging
from pathlib import Path

LOG_FILE = Path(__file__).parent / "logs" / "errors.log"
LOG_FILE.parent.mkdir(exist_ok=True)


log = logging.getLogger("al")
log.setLevel(logging.WARNING)

# Add the file only once, even if many files import this
if not log.handlers:
    handler = logging.FileHandler(LOG_FILE, encoding="utf-8")
    handler.setFormatter(logging.Formatter(
        "%(asctime)s | %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(handler)

# Keep log lines out of the chat window
log.propagate = False
