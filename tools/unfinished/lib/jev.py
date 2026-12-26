"""Minimal Jev (TypeSafe System One) client with a disk cache and a thread pool.

The key comes from $TYPESAFE_API_KEY or the configured secret command, and is
never printed.
Cache: sqlite keyed by sha256(state + questions), so reruns are free and idempotent.
"""
import base64, email.utils, fcntl, hashlib, http.client, json, re, socket, sqlite3, threading, time, urllib.request, urllib.error
from urllib.parse import urlsplit, unquote
from datetime import timezone
from concurrent.futures import ThreadPoolExecutor

from uf_config import JEV_CACHE, STATE, secret

CACHE = str(JEV_CACHE)
URL = "https://api.typesafe.ai/v1/systemone"
MODEL = "jev-1.13.0"  # pinned: thresholds are tuned against this version

_key = None
_lock = threading.Lock()
_local = threading.local()
usage = {"input_tokens": 0, "calls": 0, "cached": 0, "errors": 0}


def _get_key():
    global _key
    if _key is None:
        _key = secret("TYPESAFE_API_KEY")
    return _key


def _db():
    if not hasattr(_local, "db"):
        _local.db = sqlite3.connect(CACHE, timeout=60)
        _local.db.execute("create table if not exists c (k text primary key, v text)")
    return _local.db


SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}"),
    re.compile(r"(?i)\b(?:bearer|token|api[_-]?key|secret|password|passwd)(?:\s*[:=]\s*|\s+)['\"]?[A-Za-z0-9_./+=-]{12,}"),
    re.compile(r"(?i)(?<=://)[^\s:/@]+:[^\s@/]+@"),
    re.compile(r"\b[A-Fa-f0-9]{48,}\b"),  # long hex blobs; 40-hex git SHAs are kept
    re.compile(r"\b[A-Za-z0-9+/]{60,}={0,2}"),  # long base64 runs
]


QUERY_SECRET = re.compile(r"(?i)([?&](?:code|state|token|access_token|refresh_token|key|sig|signature|secret)=)[^&\s\"']{8,}")


def redact(obj):
    """Mask likely secrets before any hosted call."""
    if isinstance(obj, str):
        obj = QUERY_SECRET.sub(r"\1[REDACTED]", obj)
        for pat in SECRET_PATTERNS:
            obj = pat.sub("[REDACTED]", obj)
        return obj
    if isinstance(obj, dict):
        return {k: redact(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    return obj


class _ConnectionPool:
    """At most 8 open connections for the whole computer: each one holds a file lock.

    A connection stays open only while this process has another question for it, so
    an idle process never keeps a place from another one.
    """
    def __init__(self):
        self.condition = threading.Condition()
        self.idle = []
        self.waiting = 0  # threads that want a connection now
        self.turns = []  # local waiters in arrival order
        self.coming = 0  # questions of a batch that no thread has started yet
        self.retired = {}

    def _slot(self):
        directory = STATE / "jev-connections"
        directory.mkdir(parents=True, exist_ok=True)
        for n in range(8):
            if self.retired.get(str(n), 0) > time.monotonic():
                continue
            slot = open(directory / str(n), "a+b")
            try:
                fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return slot
            except BlockingIOError:
                slot.close()
            except BaseException:
                slot.close()
                raise
        return None

    def acquire(self, route):
        acquired = None
        turn = object()
        with self.condition:
            self.waiting += 1
            self.turns.append(turn)
            self.condition.notify_all()
        try:
            while True:
                with self.condition:
                    # A stream of new requests must not overtake a waiter
                    # whose route happens to have no idle connection.
                    if self.turns[0] is not turn:
                        self.condition.wait(.025)
                        continue
                    for index, entry in enumerate(self.idle):
                        if entry[0] == route:
                            acquired = self.idle.pop(index)
                            self.turns.pop(0)
                            self.condition.notify_all()
                            return acquired, True
                    # Keep idle connections of other routes while the global
                    # limit permits another connection. Under pressure evict
                    # just the oldest idle socket, releasing its slot only
                    # after the detached socket has been closed outside the
                    # condition. Keep this caller's turn across that close.
                    slot = self._slot()
                    closing = []
                    if slot is None:
                        if self.idle:
                            closing = [self.idle.pop(0)]
                        else:
                            self.condition.wait(.025)
                            continue
                    else:
                        self.turns.pop(0)
                        self.condition.notify_all()
                if closing:
                    self._close_entries(closing)
                    continue
                try:
                    acquired = [route, _connect(route), slot, 0]
                    return acquired, False
                except BaseException:
                    slot.close()
                    with self.condition:
                        self.condition.notify_all()
                    raise
        finally:
            with self.condition:
                self.waiting -= 1
                if turn in self.turns:
                    self.turns.remove(turn)
                self.condition.notify_all()
                closing = self._drop_unneeded()
            try:
                self._close_entries(closing)
            except BaseException:
                # A return interrupted by cleanup must not strand its slot.
                if acquired is not None:
                    self._close_entries([acquired])
                raise

    def expect(self, count):
        """Say how many more (or, negative, fewer) questions a batch still has to start."""
        with self.condition:
            self.coming += count
            closing = self._drop_unneeded()
        self._close_entries(closing)

    def _drop_unneeded(self):
        """Detach idle sockets while the condition is held; close afterwards."""
        if not self.waiting and not self.coming:
            closing, self.idle = self.idle, []
            return closing
        return []

    def _close_entries(self, entries):
        error = None
        for entry in entries:
            try:
                self.close(entry)
            except Exception:
                # Closing an already detached connection cannot invalidate a
                # reply or prevent the next question from starting.
                pass
            except BaseException as exc:
                if error is None:
                    error = exc
            finally:
                with self.condition:
                    self.condition.notify_all()
        if error is not None:
            raise error

    @staticmethod
    def close(entry):
        try:
            try:
                sock = entry[1].sock
                if sock is not None:
                    try:
                        # Let an HTTP/1.1 peer observe EOF before slot reuse.
                        sock.settimeout(.2)
                        sock.shutdown(socket.SHUT_WR)
                        sock.recv(1)
                    except OSError:
                        pass
            finally:
                entry[1].close()
        finally:
            entry[2].close()  # the kernel also releases this lock on process death

    def release(self, entry, reuse):
        with self.condition:
            if reuse and (self.waiting or self.coming) and entry[3] < 100:
                self.idle.append(entry)
                self.condition.notify_all()
                return
            if entry[3] >= 100:
                # Let other processes polling this slot get a turn.
                self.retired[entry[2].name.rsplit("/", 1)[-1]] = time.monotonic() + .05
        self._close_entries([entry])


def _route():
    url = urlsplit(URL)
    proxy = None
    if not urllib.request.proxy_bypass(url.hostname):
        address = urllib.request.getproxies().get(url.scheme)
        if address:
            proxy = urlsplit(address if "://" in address else "http://" + address)
    return url, proxy


def _proxy_auth(proxy):
    if proxy is not None and proxy.username is not None:
        value = f"{unquote(proxy.username)}:{unquote(proxy.password or '')}"
        return {"Proxy-Authorization": "Basic " + base64.b64encode(value.encode()).decode()}
    return {}


class _Response(http.client.HTTPResponse):
    def _read_status(self):
        # http.client handles 100 Continue, but not 103 Early Hints.
        # Hints have headers, no body, and are not the final answer.
        for _ in range(16):
            status = super()._read_status()
            if status[1] != 103:
                return status
            http.client.parse_headers(self.fp)
        raise http.client.HTTPException("too many early hints")


def _connect(route):
    url, proxy = route
    cls = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    if proxy is None:
        conn = cls(url.hostname, url.port, timeout=120)
    else:
        # urllib also uses an HTTP CONNECT tunnel for HTTPS targets.
        conn = cls(proxy.hostname, proxy.port or 80, timeout=120)
        if url.scheme == "https":
            conn.set_tunnel(url.hostname, url.port or 443, headers=_proxy_auth(proxy))
    conn.response_class = _Response
    return conn


_pool = _ConnectionPool()


def _post(data):
    route = _route()
    url, proxy = route
    path = url.path or "/"
    if url.query:
        path += "?" + url.query
    headers = {"Authorization": f"Bearer {_get_key()}", "Content-Type": "application/json",
               "User-Agent": f"Python-urllib/{urllib.request.__version__}"}
    if proxy is not None and url.scheme == "http":
        path = URL
        headers.update(_proxy_auth(proxy))
    for immediate in range(2):
        entry, reused = _pool.acquire(route)
        conn = entry[1]
        reuse = False
        try:
            try:
                conn.request("POST", path, body=data, headers=headers)
                response = conn.getresponse()
            except (http.client.RemoteDisconnected, http.client.BadStatusLine,
                    ConnectionResetError, BrokenPipeError):
                if reused and immediate == 0:
                    continue
                raise
            with response:
                payload = response.read()
                code = response.status
                retry_after = response.getheader("Retry-After")
                reuse = not response.will_close and conn.sock is not None
            entry[3] += 1
            # Never hold a slot during the retry pause, even with local demand.
            if not 200 <= code < 300:
                reuse = False
            return code, payload, retry_after
        finally:
            _pool.release(entry, reuse)


def ask(state, questions):
    """Return {qid: answer} for one state. Cached."""
    body = {"state": state, "model": MODEL, "questions": questions}
    k = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    row = _db().execute("select v from c where k=?", (k,)).fetchone()
    if row:
        with _lock:
            usage["cached"] += 1
        return json.loads(row[0])
    # cache key stays on the raw body (stable ids); only the redacted state leaves the machine
    data = json.dumps(dict(body, state=redact(state))).encode()
    for attempt in range(8):
        try:
            code, payload, retry_after = _post(data)
            if not 200 <= code < 300:
                if code in (429, 500, 502, 503, 529) and attempt < 7:
                    delay = min(30, 1.5 * 2 ** attempt)
                    if retry_after:
                        try:
                            delay = min(60, max(0, int(retry_after)))
                        except ValueError:
                            try:
                                date = email.utils.parsedate_to_datetime(retry_after)
                                if date.tzinfo is None:
                                    date = date.replace(tzinfo=timezone.utc)
                                delay = min(60, max(0, date.timestamp() - time.time()))
                            except (ValueError, TypeError, OverflowError, OSError):
                                pass
                    time.sleep(delay)
                    continue
                with _lock:
                    usage["errors"] += 1
                raise RuntimeError(f"jev http {code}: {payload[:300]!r}")
            try:
                resp = json.loads(payload)
            except (json.JSONDecodeError, UnicodeDecodeError) as error:
                if attempt < 7:
                    time.sleep(min(30, 1.5 * 2 ** attempt))
                    continue
                with _lock:
                    usage["errors"] += 1
                sample = redact(payload[:300].decode("utf-8", errors="replace"))
                raise RuntimeError(f"jev http {code}: unreadable answer {sample!r}") from error
            break
        except (OSError, http.client.HTTPException) as error:
            if attempt < 7:
                time.sleep(min(30, 1.5 * 2 ** attempt))
                continue
            if isinstance(error, TimeoutError):
                raise
            raise urllib.error.URLError(error) from error
    ans = resp["answers"]
    with _lock:
        usage["input_tokens"] += resp.get("usage", {}).get("input_tokens", 0)
        usage["calls"] += 1
    db = _db()
    db.execute("insert or replace into c values (?,?)", (k, json.dumps(ans)))
    db.commit()
    return ans


def ask_many(items, questions_for, workers=24):
    """items: list of (id, state). questions_for(id, state) -> questions dict.
    Returns {id: answers or {'_error': str}}."""
    out = {}
    items = list(items)
    started = []

    def one(it):
        started.append(1)
        _pool.expect(-1)
        i, st = it
        try:
            return i, ask(st, questions_for(i, st))
        except Exception as e:  # keep going; report errors
            return i, {"_error": str(e)[:300]}

    _pool.expect(len(items))
    try:
        with ThreadPoolExecutor(workers) as ex:
            for i, a in ex.map(one, items):
                out[i] = a
    finally:  # a batch that was broken off has questions that no thread will start
        _pool.expect(len(started) - len(items))
    return out


def p(ans, qid):
    """Probability-ish scalar for a noul, or the choice label for a choice."""
    a = ans.get(qid) or {}
    if a.get("type") == "noul":
        return a["noul"]
    if a.get("type") == "choice":
        return a["choice"]
    if a.get("type") == "score":
        return a.get("score")
    return None
