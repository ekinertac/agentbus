"""
Push delivery to Codex: when a message goes to `codex queue`, when it stays in the spool, and that
it never does both. `codex queue` itself is faked here; that it wakes an idle session and waits for
a busy one was checked by hand against codex-cli 0.177.3 and 0.178.0.

Related: agentbus/codex.py, agentbus/mcp.py, test_mcp.py (the same server over real stdio).
"""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agentbus import codex, mcp, spool

THREAD = "01a2809e-7260-7561-867e-20ea2712373d"


def call_params(name="list_claude_sessions", thread=THREAD, source="user"):
    """The shape codex-cli 0.177.3 sends, cut to the fields that matter."""
    return {
        "name": name, "arguments": {},
        "_meta": {"threadId": thread, "x-codex-turn-metadata": {"thread_id": thread, "thread_source": source}},
    }


class TestThreadId(unittest.TestCase):
    def test_reads_the_thread_of_a_user_session(self):
        self.assertEqual(codex.thread_id(call_params()), THREAD)

    def test_ignores_a_subagent_thread(self):
        self.assertIsNone(codex.thread_id(call_params(source="subagent")))

    def test_missing_or_malformed_meta_is_not_an_error(self):
        for params in ({}, {"_meta": None}, {"_meta": {}}, {"_meta": {"threadId": 7}}):
            with self.subTest(params):
                self.assertIsNone(codex.thread_id(params))


class TestQueue(unittest.TestCase):
    def run_queue(self, **result):
        with mock.patch.object(codex, "host_binary", return_value="/x/codex"), \
                mock.patch.object(codex.subprocess, "run", **result) as run:
            return codex.queue(THREAD, "--looks-like-a-flag"), run

    def test_success_passes_the_body_as_one_argument_and_keeps_off_our_stdin(self):
        error, run = self.run_queue(return_value=subprocess.CompletedProcess([], 0, "", ""))
        self.assertIsNone(error)
        self.assertEqual(run.call_args[0][0], ["/x/codex", "queue", f"--thread={THREAD}", "--message=--looks-like-a-flag"])
        self.assertEqual(run.call_args[1]["stdin"], subprocess.DEVNULL)

    def test_failures_are_reported_not_raised(self):
        error, _ = self.run_queue(return_value=subprocess.CompletedProcess([], 1, "", "no rollout found"))
        self.assertEqual(error, "no rollout found")
        error, _ = self.run_queue(side_effect=subprocess.TimeoutExpired("codex", 10))
        self.assertEqual(error, "TimeoutExpired")


class TestDelivery(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(spool, "SPOOL_DIR", Path(tempfile.mkdtemp(prefix="agentbus-spool-")))
        patcher.start()
        self.addCleanup(patcher.stop)
        queue = mock.patch.object(codex, "queue", return_value=None)
        self.queue = queue.start()
        self.addCleanup(queue.stop)
        self.server = mcp.Server()
        self.server.prefix = "cx-"

    def message(self, body="hi"):
        self.server.on_message({"from": "uds:/tmp/cc-socks/1.sock", "fromName": "main", "body": body})

    def spooled(self):
        return [m["body"] for m in spool.drain(self.server.pid)]

    def test_spools_until_the_thread_is_known(self):
        self.message()
        self.queue.assert_not_called()
        self.assertEqual(self.spooled(), ["hi"])

    def test_pushes_once_known_and_does_not_also_spool(self):
        self.server.learn_codex_thread(call_params())
        self.message()
        thread, body = self.queue.call_args[0]
        self.assertEqual(thread, THREAD)
        self.assertIn("[Message from main]", body)
        self.assertIn('to: "cc-main"', body)
        self.assertEqual(self.spooled(), [])

    def test_a_failed_push_falls_back_to_the_spool(self):
        self.server.learn_codex_thread(call_params())
        self.queue.return_value = "unrecognized subcommand 'queue'"
        self.message()
        self.assertEqual(self.spooled(), ["hi"])

    def test_learning_the_thread_flushes_what_was_waiting_in_order(self):
        self.message("one")
        self.message("two")
        self.server.learn_codex_thread(call_params())
        self.assertEqual([("one" in c[0][1], "two" in c[0][1]) for c in self.queue.call_args_list],
                         [(True, False), (False, True)])
        self.assertEqual(self.spooled(), [])

    def test_check_messages_as_the_first_call_returns_the_spool_instead_of_queueing_it(self):
        self.message()
        response = self.server.handle({"id": 1, "method": "tools/call", "params": call_params("check_messages")})
        self.assertIn("hi", response["result"]["content"][0]["text"])
        self.queue.assert_not_called()

    def test_follows_the_host_to_another_thread(self):
        self.server.learn_codex_thread(call_params())
        self.server.learn_codex_thread(call_params(thread="other"))
        self.message()
        self.assertEqual(self.queue.call_args[0][0], "other")

    def test_another_host_never_reaches_codex(self):
        self.server.prefix = "ki-"
        self.server.learn_codex_thread(call_params())
        self.message()
        self.queue.assert_not_called()
        self.assertEqual(self.spooled(), ["hi"])


if __name__ == "__main__":
    unittest.main()
