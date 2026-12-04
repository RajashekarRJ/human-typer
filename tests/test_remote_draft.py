import threading
import unittest

from humantyper.remote_draft import DraftReceiver, send_draft


class RemoteDraftTests(unittest.TestCase):
    def test_authenticated_draft_arrives_exactly_and_invalid_code_never_delivers(self):
        drafts = []
        receiver = DraftReceiver(lambda text: drafts.append(text) or "", port=0)
        self.addCleanup(receiver.close)
        draft = "  Hello? / É & 日本語\n\nSecond line 🎉"
        incorrect = ("0" if receiver.code[0] != "0" else "1") + receiver.code[1:]
        with self.assertRaisesRegex(ValueError, "doesn't match"):
            send_draft(incorrect, draft, port=receiver.port)
        self.assertEqual(drafts, [])
        send_draft(receiver.code, draft, port=receiver.port)
        self.assertEqual(drafts, [draft])

    def test_rejection_and_stop_are_reported_without_starting_a_run(self):
        started = threading.Event()

        def busy(_):
            started.set()
            return "Human Typer is busy on the remote PC."

        receiver = DraftReceiver(busy, port=0)
        self.addCleanup(receiver.close)
        with self.assertRaisesRegex(ValueError, "is busy"):
            send_draft(receiver.code, "A", port=receiver.port)
        self.assertTrue(started.is_set())
        receiver.close()
        receiver._thread.join(2)
        with self.assertRaisesRegex(OSError, "Can't reach"):
            send_draft(receiver.code, "A", port=receiver.port)
