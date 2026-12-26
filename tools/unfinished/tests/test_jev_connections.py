import importlib.util
import io
import json
import email.utils
import time
from pathlib import Path
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
SOURCE = ROOT / "tools/unfinished/lib/jev.py"


def client(state, url, cache="cache.sqlite"):
    config = types.ModuleType("uf_config")
    config.STATE = Path(state)
    config.JEV_CACHE = Path(state) / cache
    config.secret = lambda _: "synthetic-key"
    spec = importlib.util.spec_from_file_location("jev_test", SOURCE)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"uf_config": config}):
        spec.loader.exec_module(module)
    module.URL = url
    return module


class Server(ThreadingHTTPServer):
    request_queue_size = 64
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.lock = threading.Lock()
        self.accepted = self.open = self.peak = 0
        self.retry = self.close_once = False
        self.retry_after = "1"
        self.requests = 0

    def get_request(self):
        sock, addr = super().get_request()
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        with self.lock:
            self.accepted += 1
            self.open += 1
            self.peak = max(self.peak, self.open)
        return sock, addr

    def shutdown_request(self, request):
        with self.lock:
            self.open -= 1
        super().shutdown_request(request)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def do_POST(self):
        item = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with self.server.lock:
            self.server.requests += 1
            retry = item["state"] == "retry" and not self.server.retry
            if retry:
                self.server.retry = True
            close = item["state"] == "close" and not self.server.close_once
            if close:
                self.server.close_once = True
        redirect = int(item["state"].split("-")[1]) if item["state"].startswith("redirect-") else None
        body = b"redirect" if redirect else json.dumps({"answers": {"answer": item["state"]}}).encode()
        self.send_response(redirect or (503 if retry else 200))
        if redirect:
            self.send_header("Location", "/different")
        self.send_header("Content-Length", str(len(body)))
        if retry:
            self.send_header("Retry-After", self.server.retry_after)
        self.end_headers()
        self.wfile.write(body)
        if close:
            # No Connection: close header: the next request sees an EOF/reset.
            self.close_connection = True


def batch(module, prefix, count, workers=32):
    out = module.ask_many([(n, f"{prefix}-{n}") for n in range(count)], lambda *_: {}, workers=workers)
    assert out == {n: {"answer": f"{prefix}-{n}"} for n in range(count)}, str(list(out.items())[:3])


class ConnectionTests(unittest.TestCase):
    def setUp(self):
        # In memory where there is one: the cache writes to the disk once per question.
        memory = Path("/dev/shm")
        self.temp = tempfile.TemporaryDirectory(dir=memory if memory.is_dir() else None)
        self.server = Server()
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/test"
        self.module = client(self.temp.name, self.url)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def test_many_reuses_and_limits(self):
        batch(self.module, "one", 1000)
        print(f"one process: accepted={self.server.accepted}, peak={self.server.peak}")
        self.assertLessEqual(self.server.peak, 8)
        self.assertLessEqual(self.server.accepted, 40)

    def test_few_workers_reuse_too(self):
        batch(self.module, "few", 300, workers=4)
        self.assertLessEqual(self.server.accepted, 20)
        self.assertEqual(self.module._pool.idle, [])
        self.assertEqual(self.module._pool.coming, 0)

    def test_broken_off_batch_keeps_nothing(self):
        def stop(item, _):
            if item == 3:
                raise KeyboardInterrupt
            return {}
        with self.assertRaises(KeyboardInterrupt):
            self.module.ask_many([(n, f"stop-{n}") for n in range(200)], stop, workers=2)
        self.assertEqual(self.module._pool.coming, 0)
        self.assertEqual(self.module._pool.idle, [])

    def test_two_processes_share_slots(self):
        args = [sys.executable, __file__, "child", self.temp.name, self.url]
        a = subprocess.Popen([*args, "a"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        b = subprocess.Popen([*args, "b"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            for proc in [a, b]:
                out, err = proc.communicate(timeout=12)
                self.assertEqual(proc.returncode, 0, (out, err))
            print(f"two processes: accepted={self.server.accepted}, peak={self.server.peak}")
            self.assertLessEqual(self.server.peak, 8)
        finally:
            for proc in [a, b]:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()

    def test_retry_delays_without_holding_slot(self):
        waiting = threading.Event()
        resumed = threading.Event()
        pauses = []
        def pause(seconds):
            pauses.append(seconds)
            waiting.set()
            self.assertTrue(resumed.wait(4))
        with patch.object(self.module.time, "sleep", pause), ThreadPoolExecutor(2) as ex:
            failed = ex.submit(self.module.ask, "retry", {})
            self.assertTrue(waiting.wait(4))
            self.assertEqual(ex.submit(self.module.ask, "other", {}).result(4), {"answer": "other"})
            resumed.set()
            self.assertEqual(failed.result(4), {"answer": "retry"})
        self.assertEqual(pauses, [1])

    def test_redirects_are_terminal_http_errors(self):
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status):
                before = self.server.requests
                with self.assertRaisesRegex(RuntimeError, f"jev http {status}:"):
                    self.module.ask(f"redirect-{status}", {})
                self.assertEqual(self.server.requests, before + 1)
        self.assertEqual(self.module.usage["errors"], 5)
        self.assertEqual(self.module.usage["calls"], 0)

    def test_retry_after_http_date(self):
        now = 1_800_000_000
        for offset, expected in ((17, 17), (90, 60), (-15, 0)):
            self.server.retry = False
            self.server.retry_after = email.utils.formatdate(now + offset, usegmt=True)
            module = client(self.temp.name, self.url, f"date-{offset}.sqlite")
            pauses = []
            with patch.object(module.time, "time", return_value=now), patch.object(module.time, "sleep", pauses.append):
                self.assertEqual(module.ask("retry", {}), {"answer": "retry"})
            self.assertEqual(pauses, [expected])
        self.server.retry = False
        self.server.retry_after = time.asctime(time.gmtime(now + 12))
        module = client(self.temp.name, self.url, "date-asctime.sqlite")
        pauses = []
        with patch.object(module.time, "time", return_value=now), patch.object(module.time, "sleep", pauses.append):
            self.assertEqual(module.ask("retry", {}), {"answer": "retry"})
        self.assertEqual(pauses, [12])

    def test_alternating_routes_keep_both_connections(self):
        other = Server()
        thread = threading.Thread(target=other.serve_forever, daemon=True)
        thread.start()
        pool = self.module._pool
        pool.expect(1)
        try:
            with patch.object(pool, "close", wraps=pool.close) as close:
                for i, server in enumerate((self.server, other, self.server, other)):
                    self.module.URL = f"http://127.0.0.1:{server.server_port}/test"
                    self.assertEqual(self.module.ask(f"mixed-{i}", {}), {"answer": f"mixed-{i}"})
                self.assertEqual(self.server.accepted, 1)
                self.assertEqual(other.accepted, 1)
                self.assertEqual(close.call_count, 0)
                self.assertEqual(len(pool.idle), 2)
        finally:
            pool.expect(-1)
            other.shutdown()
            other.server_close()
            thread.join()
        self.assertEqual(pool.idle, [])

    def test_full_pool_evicts_only_one_other_route(self):
        other = Server()
        thread = threading.Thread(target=other.serve_forever, daemon=True)
        thread.start()
        pool = self.module._pool
        pool.expect(1)
        held = []
        try:
            route = self.module._route()
            for i in range(8):
                entry, reused = pool.acquire(route)
                held.append(entry)
                self.assertFalse(reused)
                entry[1].request("POST", "/test", json.dumps({"state": f"held-{i}"}), {"Content-Type": "application/json"})
                entry[1].getresponse().read()
            for entry in held:
                pool.release(entry, True)
            held.clear()
            self.assertEqual(len(pool.idle), 8)
            self.assertEqual(self.server.accepted, 8)
            with patch.object(pool, "close", wraps=pool.close) as close:
                self.module.URL = f"http://127.0.0.1:{other.server_port}/test"
                self.assertEqual(self.module.ask("other-route", {}), {"answer": "other-route"})
                self.assertEqual(close.call_count, 1)
                self.assertEqual(other.accepted, 1)
                self.assertEqual(len(pool.idle), 8)
                self.assertEqual(sum(e[0] == route for e in pool.idle), 7)
        finally:
            for entry in held:
                pool.release(entry, False)
            pool.expect(-1)
            other.shutdown()
            other.server_close()
            thread.join()
        self.assertEqual(pool.idle, [])

    def test_older_waiter_gets_turn_before_matching_route(self):
        pool = self.module._pool
        route = self.module._route()
        other = (route[0]._replace(path="/other"), route[1])
        held = []
        pool.expect(1)
        order = []
        first_ready = threading.Event()
        let_first_finish = threading.Event()

        def want_first():
            entry, _ = pool.acquire(other)
            order.append("first")
            first_ready.set()
            try:
                self.assertTrue(let_first_finish.wait(5))
            finally:
                pool.release(entry, True)

        def want_second():
            entry, _ = pool.acquire(route)
            order.append("second")
            pool.release(entry, True)

        try:
            for _ in range(8):
                entry, _ = pool.acquire(route)
                held.append(entry)
            with ThreadPoolExecutor(2) as ex:
                first = ex.submit(want_first)
                with pool.condition:
                    self.assertTrue(pool.condition.wait_for(lambda: pool.waiting == 1, 5))
                second = ex.submit(want_second)
                try:
                    with pool.condition:
                        self.assertTrue(pool.condition.wait_for(lambda: pool.waiting == 2, 5))
                    pool.release(held.pop(), True)
                    self.assertTrue(first_ready.wait(5))
                    self.assertEqual(order, ["first"])
                finally:
                    let_first_finish.set()
                first.result(5)
                second.result(5)
            self.assertEqual(order, ["first", "second"])
        finally:
            for entry in held:
                pool.release(entry, False)
            pool.expect(-1)
        self.assertEqual(pool.idle, [])
        self.assertEqual(pool.turns, [])

    def test_slow_idle_close_does_not_hold_condition(self):
        pool = self.module._pool
        closing, finish, checked = threading.Event(), threading.Event(), threading.Event()
        class SlowConnection:
            sock = None
            def close(self):
                closing.set()
                if not finish.wait(5):
                    raise AssertionError("test did not release close")
        route = self.module._route()
        with pool.condition:
            slot = pool._slot()
        self.assertIsNotNone(slot)
        pool.expect(1)
        pool.release([route, SlowConnection(), slot, 0], True)
        with ThreadPoolExecutor(2) as ex:
            closer = ex.submit(pool.expect, -1)
            self.assertTrue(closing.wait(5))
            def check():
                pool.expect(1)
                checked.set()
            observer = ex.submit(check)
            try:
                self.assertTrue(checked.wait(5), "another thread must acquire the condition during socket close")
                self.assertFalse(slot.closed, "slot lock survives until socket close")
            finally:
                finish.set()
            closer.result(5)
            observer.result(5)
        self.assertTrue(slot.closed)
        pool.expect(-1)

    def test_failed_idle_close_still_frees_other_slots(self):
        pool = self.module._pool
        closed = []
        class Connection:
            sock = None
            def __init__(self, fail):
                self.fail = fail
            def close(self):
                closed.append(self.fail)
                if self.fail:
                    raise OSError("synthetic close failure")
        route = self.module._route()
        with pool.condition:
            slots = [pool._slot(), pool._slot()]
        pool.expect(1)
        pool.release([route, Connection(True), slots[0], 0], True)
        pool.release([route, Connection(False), slots[1], 0], True)
        pool.expect(-1)
        self.assertEqual(closed, [True, False])
        self.assertTrue(all(slot.closed for slot in slots))
        self.assertEqual(pool.idle, [])

    def test_closed_kept_connection(self):
        with ThreadPoolExecutor(16) as ex:
            futures = [ex.submit(self.module.ask, "close", {})]
            futures += [ex.submit(self.module.ask, f"after-{n}", {}) for n in range(60)]
            self.assertEqual(futures[0].result(5), {"answer": "close"})
            for n, f in enumerate(futures[1:]):
                self.assertEqual(f.result(5), {"answer": f"after-{n}"})


class OfflineRetryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.module = client(self.temp.name, "http://example.invalid/test")

    def test_unreadable_success_retries(self):
        for code, bad in ((200, b""), (204, b""), (200, b"not json"), (200, b"\xff")):
            with self.subTest(code=code, bad=bad):
                good = b'{"answers":{"answer":"ok"}}'
                with patch.object(self.module, "_post", side_effect=[(code, bad, None), (200, good, None)]) as post, patch.object(self.module.time, "sleep"):
                    self.assertEqual(self.module.ask(str((code, bad)), {}), {"answer": "ok"})
                    self.assertEqual(post.call_count, 2)

    def test_unreadable_success_exhausts_existing_budget(self):
        with patch.object(self.module, "_post", return_value=(204, b"", None)) as post, patch.object(self.module.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "204.*unreadable"):
                self.module.ask("bad", {})
            self.assertEqual(post.call_count, 8)

    def test_good_answer_survives_failed_close(self):
        module = self.module
        class Reply:
            status, will_close = 200, True
            def read(self): return b'{"answers":{"answer":"ok"}}'
            def getheader(self, _): return None
            def __enter__(self): return self
            def __exit__(self, *_): pass
        class BrokenClose:
            sock = None
            def request(self, *_args, **_kw): pass
            def getresponse(self): return Reply()
            def close(self): raise OSError("synthetic close failure")
        with patch.object(module, "_connect", return_value=BrokenClose()) as connect, patch.object(module.time, "sleep"):
            self.assertEqual(module.ask("once", {}), {"answer": "ok"})
            self.assertEqual(connect.call_count, 1)
            self.assertEqual(module.ask_many([(1, "many")], lambda *_: {}, workers=1), {1: {"answer": "ok"}})
        self.assertEqual(module._pool.idle, [])
        self.assertEqual(module._pool.coming, 0)

    def test_idle_close_failure_and_interrupt(self):
        pool = self.module._pool
        class Connection:
            sock = None
            def __init__(self, failure): self.failure = failure
            def close(self): raise self.failure
        for failure in (OSError("synthetic close"), KeyboardInterrupt(), SystemExit()):
            with pool.condition:
                slot = pool._slot()
            pool.expect(1)
            pool.release([self.module._route(), Connection(failure), slot, 0], True)
            if isinstance(failure, Exception):
                pool.expect(-1)
            else:
                with self.assertRaises(type(failure)):
                    pool.expect(-1)
            self.assertTrue(slot.closed)
            self.assertEqual(pool.idle, [])
            self.assertEqual(pool.coming, 0)

    def test_early_hint_is_not_final_answer(self):
        class Socket:
            def makefile(self, *_):
                return io.BytesIO(b"HTTP/1.1 103 Early Hints\r\nLink: </style.css>\r\n\r\nHTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}")
        route = self.module._route()
        conn = self.module._connect(route)
        response = conn.response_class(Socket())
        response.begin()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.read(), b"{}")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "child":
        _, _, state, url, prefix = sys.argv
        batch(client(state, url, prefix + ".sqlite"), prefix, 200)
    else:
        unittest.main()
