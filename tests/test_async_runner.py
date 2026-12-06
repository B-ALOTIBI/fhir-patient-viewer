import time
import unittest

from fhir_viewer.async_runner import AsyncRunner


def wait_for(runner, expected, timeout=2.0):
    """Drain until `expected` callbacks have run (the work happens in threads)."""
    delivered, deadline = 0, time.time() + timeout
    while delivered < expected and time.time() < deadline:
        delivered += runner.drain()
        time.sleep(0.01)
    return delivered


class RunnerTests(unittest.TestCase):
    def test_success_is_delivered_on_drain(self):
        runner, got = AsyncRunner(), []
        runner.submit(lambda: 42, got.append, lambda e: self.fail(e))
        self.assertEqual(wait_for(runner, 1), 1)
        self.assertEqual(got, [42])

    def test_errors_go_to_the_error_callback_not_swallowed(self):
        runner, errors = AsyncRunner(), []
        runner.submit(lambda: 1 / 0, lambda v: self.fail("should not succeed"), errors.append)
        wait_for(runner, 1)
        self.assertIsInstance(errors[0], ZeroDivisionError)

    def test_stale_answers_are_dropped(self):
        runner, got = AsyncRunner(), []
        first = runner.next_token()
        runner.submit(lambda: "A", got.append, lambda e: None, first)
        time.sleep(0.1)                       # A finishes...
        second = runner.next_token()          # ...but the user has already moved on
        runner.submit(lambda: "B", got.append, lambda e: None, second)
        wait_for(runner, 1)
        self.assertEqual(got, ["B"])

    def test_untokened_work_is_never_stale(self):
        runner, got = AsyncRunner(), []
        runner.submit(lambda: "list", got.append, lambda e: None)
        runner.next_token()
        wait_for(runner, 1)
        self.assertEqual(got, ["list"])

    def test_slow_old_answer_cannot_overwrite_a_newer_one(self):
        runner, got = AsyncRunner(), []
        old = runner.next_token()
        runner.submit(lambda: (time.sleep(0.2), "old")[1], got.append, lambda e: None, old)
        new = runner.next_token()
        runner.submit(lambda: "new", got.append, lambda e: None, new)
        time.sleep(0.4)
        runner.drain()
        self.assertEqual(got, ["new"])

    def test_channels_are_independent(self):
        """A newer search must replace an older search, but must not cancel a record load."""
        runner, got = AsyncRunner(), []
        record = runner.next_token("view")
        runner.submit(lambda: "record", got.append, lambda e: None, record, channel="view")
        listing = runner.next_token("list")                      # user searches meanwhile
        runner.submit(lambda: "list", got.append, lambda e: None, listing, channel="list")
        wait_for(runner, 2)
        self.assertEqual(sorted(got), ["list", "record"])

    def test_a_newer_answer_on_a_channel_replaces_an_older_one_on_that_channel_only(self):
        runner, got = AsyncRunner(), []
        old_list = runner.next_token("list")
        runner.submit(lambda: (time.sleep(0.15), "old list")[1], got.append, lambda e: None,
                      old_list, channel="list")
        view = runner.next_token("view")
        runner.submit(lambda: "view", got.append, lambda e: None, view, channel="view")
        runner.next_token("list")                                # a newer list action
        time.sleep(0.35)
        runner.drain()
        self.assertEqual(got, ["view"])                          # old list dropped, view kept

    def test_errors_on_a_stale_token_are_dropped_too(self):
        runner, errors = AsyncRunner(), []
        token = runner.next_token("list")
        runner.submit(lambda: 1 / 0, lambda v: None, errors.append, token, channel="list")
        time.sleep(0.1)
        runner.next_token("list")
        runner.drain()
        self.assertEqual(errors, [])

    def test_tokens_count_up_per_channel(self):
        runner = AsyncRunner()
        self.assertEqual([runner.next_token("a"), runner.next_token("a"), runner.next_token("b")], [1, 2, 1])
        self.assertEqual((runner.current_token("a"), runner.current_token("b"), runner.current_token("c")), (2, 1, 0))

    def test_default_channel_is_backward_compatible(self):
        runner = AsyncRunner()
        runner.next_token()
        self.assertEqual((runner.token, runner.current_token()), (1, 1))

    def test_drain_with_nothing_pending(self):
        self.assertEqual(AsyncRunner().drain(), 0)


if __name__ == "__main__":
    unittest.main()
