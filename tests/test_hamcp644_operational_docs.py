"""HAMCP-644 D41 (Cursor mutation evidence, Doc-R6): pin the frame-written disclaimer.

``docs/OPERATIONAL_ADMINISTRATION.md`` says the restart send time comes from the
frame-written signal.  That signal means the command frame was written, not
that Core received it; the sentence that says so had no test.  The text wraps
across source lines, so the check collapses whitespace first.
"""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "OPERATIONAL_ADMINISTRATION.md"
SENTENCE = "The signal does not prove that Core received the frame."


class FrameWrittenDisclaimerTests(unittest.TestCase):
    def test_the_signal_is_not_claimed_to_prove_core_received_the_frame(self):
        text = " ".join(DOC.read_text(encoding="utf-8").split())
        self.assertEqual(text.count(SENTENCE), 1)

    def test_the_sentence_follows_the_frame_written_description(self):
        text = " ".join(DOC.read_text(encoding="utf-8").split())
        before = text.split(SENTENCE)[0]
        self.assertIn("frame-written signal", before[-600:])


if __name__ == "__main__":
    unittest.main()
