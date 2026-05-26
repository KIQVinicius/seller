"""
Testes básicos do orchestrator usando mocks — não precisam de chave OpenAI.
Execute: python -m pytest tests/ -v
"""
import json
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

# ── Stub crewai before importing our modules ──────────────────────────────────
crewai_stub = types.ModuleType("crewai")


class _Agent:
    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)


class _Task:
    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)


class _Crew:
    def __init__(self, agents, tasks, **kw):
        self.tasks = tasks

    def kickoff(self):
        return self.tasks[0].expected_output if self.tasks else ""


class _Process:
    sequential = "sequential"


crewai_stub.Agent = _Agent
crewai_stub.Task = _Task
crewai_stub.Crew = _Crew
crewai_stub.Process = _Process
sys.modules["crewai"] = crewai_stub

from crew.orchestrator import _extract_json, _format_history  # noqa: E402


class TestExtractJson(unittest.TestCase):
    def test_plain_json(self):
        raw = '{"next_agent": "RECEPTOR", "new_state": "INICIANDO", "lead_data": {}, "reasoning": "first"}'
        result = _extract_json(raw)
        self.assertEqual(result["next_agent"], "RECEPTOR")

    def test_markdown_fenced(self):
        raw = '```json\n{"next_agent": "QUALIFICADOR", "new_state": "QUALIFICANDO", "lead_data": {}, "reasoning": "ok"}\n```'
        result = _extract_json(raw)
        self.assertEqual(result["new_state"], "QUALIFICANDO")

    def test_embedded_json(self):
        raw = 'Sure! Here is the result: {"next_agent": "AGENDADOR", "new_state": "PRONTO", "lead_data": {}, "reasoning": "hot"}'
        result = _extract_json(raw)
        self.assertEqual(result["next_agent"], "AGENDADOR")


class TestFormatHistory(unittest.TestCase):
    def test_empty(self):
        result = _format_history([])
        self.assertIn("primeira mensagem", result)

    def test_with_messages(self):
        history = [
            {"role": "user", "content": "Oi, quero saber mais"},
            {"role": "assistant", "content": "Olá! Pode falar."},
        ]
        result = _format_history(history)
        self.assertIn("Lead:", result)
        self.assertIn("Bot:", result)


class TestRunCrew(unittest.TestCase):
    def _make_triage_json(self, state="QUALIFICANDO", agent="QUALIFICADOR"):
        return json.dumps({
            "next_agent": agent,
            "new_state": state,
            "lead_data": {"sector": "industria"},
            "reasoning": "test",
        })

    @patch("crew.orchestrator.Crew")
    def test_human_state_no_response(self, MockCrew):
        call_count = [0]

        def side_effect(agents, tasks, **kw):
            mock = MagicMock()
            if call_count[0] == 0:
                mock.kickoff.return_value = self._make_triage_json(state="HUMANO")
            call_count[0] += 1
            return mock

        MockCrew.side_effect = side_effect

        from crew.orchestrator import run_crew
        result = run_crew("5511999", "quero falar com humano", [], "QUALIFICANDO")
        self.assertEqual(result.new_state, "HUMANO")
        self.assertEqual(result.response, "")

    @patch("crew.orchestrator.Crew")
    def test_normal_flow(self, MockCrew):
        call_count = [0]

        def side_effect(agents, tasks, **kw):
            mock = MagicMock()
            if call_count[0] == 0:
                mock.kickoff.return_value = self._make_triage_json()
            else:
                mock.kickoff.return_value = "Olá! Me conte mais sobre sua empresa."
            call_count[0] += 1
            return mock

        MockCrew.side_effect = side_effect

        from crew.orchestrator import run_crew
        result = run_crew("5511999", "Oi, vi o anúncio", [], "INICIANDO")
        self.assertEqual(result.new_state, "QUALIFICANDO")
        self.assertIn("empresa", result.response)


if __name__ == "__main__":
    unittest.main()
