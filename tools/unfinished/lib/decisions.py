"""Add to the append-only decisions file without losing a line to an earlier cut-off one."""
import json
import os


def append_decisions(path, entries):
    """A write that a full disk cut short leaves no newline; start a fresh line after it."""
    with open(path, "ab+") as f:
        text = "".join(json.dumps(entry) + "\n" for entry in entries)
        if f.seek(0, os.SEEK_END):
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                text = "\n" + text
        f.write(text.encode())
