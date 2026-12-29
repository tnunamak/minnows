"""Compare a ledger snooze with the current instant, without rewriting saved dates."""
import datetime as dt


def snooze_end(until, now):
    """The moment a snooze ends, or None when the saved time cannot be read."""
    if not isinstance(until, str) or not until:
        return None
    try:
        end = dt.datetime.fromisoformat(until)
    except ValueError:
        return None
    if end.tzinfo is None:
        # Date-only and naive legacy entries meant local time.
        end = end.replace(tzinfo=now.tzinfo)
    return end


def snooze_active(until, now):
    if now.tzinfo is None:
        now = now.astimezone()
    end = snooze_end(until, now)
    return end is not None and end > now
