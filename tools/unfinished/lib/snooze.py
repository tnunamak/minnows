"""Compare a ledger snooze with the current instant, without rewriting saved dates."""
import datetime as dt


def snooze_active(until, now):
    if not until:
        return False
    try:
        end = dt.datetime.fromisoformat(until)
    except (TypeError, ValueError):
        # Preserve the old ordering for unparseable legacy strings.
        return isinstance(until, str) and until > now.isoformat()
    if end.tzinfo is None:
        # Date-only and naive legacy entries meant local time.
        end = end.replace(tzinfo=now.tzinfo)
    return end.astimezone(dt.timezone.utc) > now.astimezone(dt.timezone.utc)
