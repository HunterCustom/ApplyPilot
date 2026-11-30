"""Enrichment must survive a local model whose loaded context is smaller than the page.

Reproduces the 2026-11-30 real run: LM Studio loaded qwen3-14b with 8192 tokens, every
30,000-char enrichment prompt got HTTP 400 and the job kept no description.
"""
import atexit
import unittest
from unittest import mock

from applypilot.apply import chrome
from applypilot.enrichment import detail

atexit.unregister(chrome.cleanup_on_exit)


class SmallContextLLM:
    def __init__(self, max_prompt_chars):
        self.max = max_prompt_chars
        self.sizes = []

    def ask(self, prompt, **_kw):
        self.sizes.append(len(prompt))
        if len(prompt) > self.max:
            raise RuntimeError("Client error '400 Bad Request' for url 'http://127.0.0.1:1234/v1/chat/completions'")
        return '{"full_description": "Repair servers on site.", "application_url": null}'


class Page:
    def title(self):
        return "Field Technician"


class EnrichmentBudgetTests(unittest.TestCase):
    def run_with(self, llm, content_len=40000):
        with mock.patch.object(detail, "extract_main_content", return_value="x" * content_len), \
                mock.patch.object(detail, "get_client", return_value=llm):
            return detail.extract_with_llm(Page(), "https://example.org/job/1")

    def test_retries_with_less_content_after_400(self):
        llm = SmallContextLLM(max_prompt_chars=16000)
        out = self.run_with(llm)
        self.assertEqual(out["full_description"], "Repair servers on site.")
        self.assertEqual(len(llm.sizes), 2)
        self.assertGreater(llm.sizes[0], llm.sizes[1])

    def test_gives_up_after_smallest_budget(self):
        llm = SmallContextLLM(max_prompt_chars=100)
        self.assertIsNone(self.run_with(llm)["full_description"])
        self.assertEqual(len(llm.sizes), len(detail.CONTENT_BUDGETS))

    def test_other_errors_are_not_retried(self):
        llm = mock.Mock()
        llm.ask.side_effect = RuntimeError("connection refused")
        self.assertIsNone(self.run_with(llm)["full_description"])
        self.assertEqual(llm.ask.call_count, 1)


if __name__ == "__main__":
    unittest.main()
