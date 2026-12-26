import importlib.util
import json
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
            retry = item["state"] == "retry" and not self.server.retry
            if retry:
                self.server.retry = True
            close = item["state"] == "close" and not self.server.close_once
            if close:
                self.server.close_once = True
        body = json.dumps({"answers": {"answer": item["state"]}}).encode()
        self.send_response(503 if retry else 200)
        self.send_header("Content-Length", str(len(body)))
        if retry:
            self.send_header("Retry-After", "1")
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

    def test_closed_kept_connection(self):
        with ThreadPoolExecutor(16) as ex:
            futures = [ex.submit(self.module.ask, "close", {})]
            futures += [ex.submit(self.module.ask, f"after-{n}", {}) for n in range(60)]
            self.assertEqual(futures[0].result(5), {"answer": "close"})
            for n, f in enumerate(futures[1:]):
                self.assertEqual(f.result(5), {"answer": f"after-{n}"})


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "child":
        _, _, state, url, prefix = sys.argv
        batch(client(state, url, prefix + ".sqlite"), prefix, 200)
    else:
        unittest.main()
