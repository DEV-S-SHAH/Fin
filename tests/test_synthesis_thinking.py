"""The main answer call's request options per backend.

Nemotron's reasoning trace on the answer call is opt-in (``RAG_THINKING``),
because with it on the reader waited for the whole trace before any answer.
"""

import unittest

from sandbox_engine import llm_client


class SynthesisThinkingTests(unittest.TestCase):
    """The answer call must not pay for a reasoning trace unless asked to.

    With thinking on, Nemotron Ultra wrote a long trace over ~27k characters of
    evidence before the first word of the answer, and the route is
    non-streaming, so the reader waited for all of it.
    """

    def test_nvidia_answers_without_thinking_by_default(self):
        extra = llm_client.synthesis_extra_body("nvidia", thinking=False)
        self.assertEqual(extra, {"chat_template_kwargs": {"enable_thinking": False}})

    def test_thinking_is_opt_in(self):
        extra = llm_client.synthesis_extra_body("nvidia", thinking=True)
        self.assertEqual(extra, {"chat_template_kwargs": {"enable_thinking": True}})

    def test_default_setting_is_off(self):
        self.assertFalse(llm_client.RAG_THINKING)

    def test_ollama_keeps_its_context_options(self):
        extra = llm_client.synthesis_extra_body("ollama", thinking=False)
        self.assertEqual(extra["options"]["num_ctx"], llm_client.RAG_NUM_CTX)

    def test_other_backends_send_no_extra_body(self):
        self.assertIsNone(llm_client.synthesis_extra_body("openai", thinking=False))
