"""The notes that tell the reader of LEDGER.md what a run left out (state/gap-*.txt)."""
import sys


def read_gap(path):
    """The text of a note. One that cannot be read still says that something was left out."""
    try:
        return path.read_text(errors="replace").strip()
    except OSError as error:
        return f"the note {path.name} cannot be read ({error.strerror or error})."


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
