"""The notes that tell the reader of LEDGER.md what a run left out (state/gap-*.txt)."""
import sys


def note_gap(path, text):
    """Write the note, or remove it when `text` is empty. A disk that refuses does not stop the run."""
    try:
        if text:
            path.write_text(text + "\n")
        else:
            path.unlink(missing_ok=True)
    except OSError as error:
        print(f"unfinished: cannot update {path.name}, so LEDGER.md may not say what is missing: {error}",
              file=sys.stderr)
