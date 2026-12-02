"""Re-make earlier clips with the current edit and upload them to Drive again.

    .venv\\Scripts\\python redo.py 2026.11.30
    .venv\\Scripts\\python redo.py "Marvel Rivals 2026.12.01 - 00.52"

Finds clips in your clips folder whose name contains what you typed. If more
than one matches, it lists them and asks which. The running climp then deletes
the old edit, makes a fresh one with the current settings and uploads it as a
new file in Drive (the old upload stays there). If climp is not running, it
happens the next time it starts.

The tray menu does the same thing with a file picker: "Redo a clip...".
"""

from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from climp import config as config_module  # noqa: E402
from climp.redo import add_requests, find_clips  # noqa: E402


def choose(matches):
    print(f"{len(matches)} clips match:")
    for i, m in enumerate(matches, 1):
        print(f"  {i}. {m.name}")
    answer = input("Which? Number(s) separated by commas, 'a' for all, Enter to cancel: ").strip().lower()
    if not answer:
        return []
    if answer in ("a", "all"):
        return matches
    picked = []
    for part in answer.replace(" ", "").split(","):
        if not part.isdigit() or not 1 <= int(part) <= len(matches):
            print(f"Not a choice: {part!r}")
            return []
        picked.append(matches[int(part) - 1])
    return picked


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    cfg = config_module.load()
    query = " ".join(argv)
    matches = find_clips(cfg.clips_root, query)
    if not matches:
        print(f"No clip in {cfg.clips_root} matches {query!r}.")
        return 1
    chosen = matches if len(matches) == 1 else choose(matches)
    if not chosen:
        print("Nothing queued.")
        return 1
    add_requests(cfg.app_dir, chosen)
    for c in chosen:
        print(f"Queued for redo: {c.name}")
    print("climp will re-edit and upload it within a few seconds (or when it next starts).")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
