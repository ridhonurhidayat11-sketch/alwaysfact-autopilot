"""Post verification: what Buffer reports decides whether a `posted` row is really on Instagram."""
import os
import sys
import unittest
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "publisher"))
import verify as V  # noqa: E402

NOW = datetime(2026, 12, 3, 14, 0, 0, tzinfo=timezone.utc)
AF, POP = "AF", "POP"


def row(posted_at="2026-12-03T12:42:22Z", caption="Penyu belimbing,  penyu laut terbesar", rid="067"):
    return {"id": rid, "status": "posted", "result": "buffer:x:sending", "posted_at": posted_at, "caption": caption}


def post(status, text="Penyu belimbing, penyu laut terbesar", error=None):
    return {"status": status, "text": text, "error": {"message": error} if error else None}


class JudgeTests(unittest.TestCase):
    def verdict(self, posts, r=None):
        return V.judge(r or row(), posts, AF, NOW)[0]

    def test_sent_on_our_channel_is_ok(self):
        self.assertEqual(self.verdict({AF: [post("sent")], POP: []}), "ok")

    def test_buffers_own_retry_after_a_spam_flag_is_ok(self):
        posts = {AF: [post("error", error="Instagram flagged this post as potential spam."), post("sent")], POP: []}
        self.assertEqual(self.verdict(posts), "ok")

    def test_sent_on_the_other_account_is_flagged(self):
        v, d = V.judge(row(), {AF: [], POP: [post("sent")]}, AF, NOW)
        self.assertEqual(v, "wrong-channel")
        self.assertIn(POP, d)

    def test_only_errors_is_failed_with_the_reason(self):
        v, d = V.judge(row(), {AF: [post("error", error="Instagram flagged this post as potential spam.")]}, AF, NOW)
        self.assertEqual(v, "failed")
        self.assertIn("spam", d)

    def test_unknown_to_buffer_is_missing(self):
        self.assertEqual(self.verdict({AF: [post("sent", text="something else")]}), "missing")

    def test_a_fresh_post_is_not_judged_yet(self):
        self.assertEqual(self.verdict({AF: []}, row(posted_at="2026-12-03T13:50:00Z")), "pending")

    def test_still_sending_is_pending_then_stuck(self):
        self.assertEqual(self.verdict({AF: [post("sending")]}, row(posted_at="2026-12-03T13:30:00Z")), "pending")
        self.assertEqual(self.verdict({AF: [post("sending")]}, row(posted_at="2026-12-03T11:00:00Z")), "stuck")


class VerifyTests(unittest.TestCase):
    def test_only_recent_buffer_posted_rows_are_checked(self):
        rows = [
            row(rid="1", posted_at="2026-12-01T12:00:00Z"),                      # older than 24 h
            {**row(rid="2"), "result": "already-live"},                          # not accepted by Buffer
            {**row(rid="3"), "status": "approved"},
            row(rid="4"),                                                        # recent, never sent
        ]
        self.assertEqual(V.verify(rows, {AF: []}, AF, NOW), [("4", "missing", "Buffer lists no post with this text")])

    def test_nothing_to_report_when_everything_was_sent(self):
        self.assertEqual(V.verify([row()], {AF: [post("sent")]}, AF, NOW), [])


if __name__ == "__main__":
    unittest.main()
