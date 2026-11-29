"""Structural checks for the authored speech corpus, with no network or TTS calls."""

import unittest
from collections import Counter

from scripts.synthesize_visit_audio import COUNTS, load_dialogues
from skynet_llm.agent import parse_consultation


class SyntheticAudioDatasetTests(unittest.TestCase):
    def test_twenty_distinct_dialogues_with_requested_outcomes_and_valid_roles(self):
        cases = load_dialogues()
        self.assertEqual(len(cases), 20)
        self.assertEqual(Counter(case["group"] for case in cases), COUNTS)
        for case in cases:
            with self.subTest(case=case["id"]):
                text = "\n".join(
                    f"{'Менеджер' if role == 'manager' else 'Клиент'}: {speech}"
                    for role, speech in case["turns"]
                )
                parsed = parse_consultation(text)
                self.assertEqual(len(parsed.replies), len(case["turns"]))
                self.assertEqual(
                    {reply.role for reply in parsed.replies}, {"manager", "visitor"}
                )
