import unittest

from excutor.excutor_runners.benchflow_cli import execution_overrides


class ExecutionGatewayTests(unittest.TestCase):
    def test_execution_role_without_method_credentials(self):
        source = {"EXECUTION_BASE_URL": "https://gateway.example/v1",
                  "EXECUTION_API_KEY": "execution", "METHOD_API_KEY": "method"}
        overrides = execution_overrides("openhands", "openai/deepseek-flash", None, source)
        self.assertEqual(overrides, {"BENCHFLOW_PROVIDER_BASE_URL": source["EXECUTION_BASE_URL"],
                                     "BENCHFLOW_PROVIDER_API_KEY": "execution"})

    def test_explicit_override_wins_without_mutation(self):
        explicit = {"BENCHFLOW_PROVIDER_API_KEY": "explicit"}
        result = execution_overrides("openhands", "openai/test", explicit,
                                     {"EXECUTION_API_KEY": "execution"})
        self.assertEqual(result, explicit)
        self.assertIsNot(result, explicit)

    def test_unrelated_agents_and_providers_unchanged(self):
        source = {"EXECUTION_API_KEY": "execution", "EXECUTION_BASE_URL": "https://gateway.example/v1"}
        for agent, model in [("codex", "openai/test"), ("openhands", "anthropic/test")]:
            with self.subTest(agent=agent, model=model):
                self.assertEqual(execution_overrides(agent, model, None, source), {})
