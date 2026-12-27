"""Direct tests for gemini.py injection points, added in step 7 of the refactor.

The existing suites cover behaviour through generate_rewrites. These tests call gemini.py
directly and check that the injected clock, sleep and log sink are used. No network: a
scripted session stands in for requests, and a fake clock moves only when time "passes"
(a sleep, or a request), as a real clock does.

Run: python3 -m unittest -v test_gemini
"""
import contextlib
import io
import tempfile
import unittest
from pathlib import Path

import requests

import gemini


class FakeClock:
    """Stands in for the time module. Only advances when the code sleeps or a request runs."""
    def __init__(self):
        self.now = 0.0

    def perf_counter(self):
        return self.now

    def monotonic(self):
        return self.now


class FakeSleep:
    """Records each wait and advances the fake clock by that much, as sleep would."""
    def __init__(self, clock):
        self.clock, self.waits = clock, []

    def __call__(self, seconds):
        self.waits.append(seconds)
        self.clock.now += seconds


class Resp:
    def __init__(self, code, text="", headers=None, payload=None):
        self.status_code, self.text, self.headers, self._p = code, text, headers or {}, payload

    def json(self):
        return self._p


class Session:
    """Returns or raises scripted outcomes. Each request takes request_s on the fake clock."""
    def __init__(self, script, clock=None, request_s=0.0):
        self.script, self.clock, self.request_s = list(script), clock, request_s

    def post(self, url, json=None, headers=None, timeout=None):
        if self.clock is not None:
            self.clock.now += self.request_s
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


OK = {"candidates": [{"content": {"parts": [{"text": "{\"articles\": []}"}]}, "finishReason": "STOP"}]}


class InjectionTests(unittest.TestCase):
    def setUp(self):
        self.raw = Path(tempfile.mkdtemp())
        self.clock = FakeClock()
        self.sleep = FakeSleep(self.clock)
        self._saved = gemini.GEMINI_HEARTBEAT_S
        gemini.GEMINI_HEARTBEAT_S = 60  # keep heartbeat output out of these tests

    def tearDown(self):
        gemini.GEMINI_HEARTBEAT_S = self._saved

    def _call(self, session, log=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            text = gemini.call_gemini(session, "A", "KEY", "p" * 10, self.raw, 0,
                                      log=log, sleep=self.sleep, clock=self.clock)
        return text, out.getvalue()

    def test_injected_sleep_gets_the_first_retry_wait(self):
        self._call(Session([Resp(503), Resp(200, payload=OK)], self.clock))
        self.assertEqual(self.sleep.waits, [gemini.GEMINI_RETRY_BASE_S])

    def test_retry_after_header_sets_the_wait_given_to_sleep(self):
        self._call(Session([Resp(429, "slow", headers={"Retry-After": "7"}),
                            Resp(200, payload=OK)], self.clock))
        self.assertEqual(self.sleep.waits, [7])

    def test_no_wait_on_first_try_success(self):
        self._call(Session([Resp(200, payload=OK)], self.clock))
        self.assertEqual(self.sleep.waits, [])

    def test_elapsed_time_comes_from_the_injected_clock(self):
        log = []
        self._call(Session([Resp(200, payload=OK)], self.clock, request_s=2.5), log=log.append)
        ok = [r for r in log if r["event"] == "gemini_ok"]
        self.assertEqual(ok[0]["elapsed_s"], 2.5)  # exact, so it came from the fake clock

    def test_log_sink_gets_one_row_per_attempt_and_gemini_writes_no_file(self):
        log = []
        self._call(Session([Resp(503), Resp(200, payload=OK)], self.clock), log=log.append)
        self.assertEqual([r["event"] for r in log], ["gemini_attempt", "gemini_ok"])
        self.assertFalse((self.raw / "api-log.jsonl").exists())

    def test_no_log_sink_is_fine(self):
        text, _ = self._call(Session([Resp(200, payload=OK)], self.clock), log=None)
        self.assertEqual(text, "{\"articles\": []}")

    def test_timeout_is_logged_and_retried_after_the_wait(self):
        log = []
        self._call(Session([requests.exceptions.ReadTimeout("t"), Resp(200, payload=OK)],
                           self.clock), log=log.append)
        self.assertEqual(log[0]["error"], "ReadTimeout: t")
        self.assertEqual(self.sleep.waits, [gemini.GEMINI_RETRY_BASE_S])


class FallbackInjectionTests(unittest.TestCase):
    def test_fallback_passes_sleep_clock_and_log_to_both_models(self):
        seen = []

        def fake_call(session, model, key, prompt, raw_dir, batch_no, retries=None, **kw):
            seen.append((model, sorted(kw)))
            if model == "A":
                raise gemini.GeminiGaveUp("quota")
            return "from-B"

        saved = gemini.call_gemini
        gemini.call_gemini = fake_call
        try:
            text, used = gemini.call_gemini_with_fallback(None, "A", "B", "k", "p", Path("."), 0,
                                                          log=None, sleep=None, clock=None)
        finally:
            gemini.call_gemini = saved
        self.assertEqual((text, used), ("from-B", "B"))
        injected = ["clock", "log", "run_id", "sleep"]
        self.assertEqual(seen, [("A", injected), ("B", injected)])


if __name__ == "__main__":
    unittest.main()
