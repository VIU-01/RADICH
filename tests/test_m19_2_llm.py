"""M19.2 unit tests; no network or OpenAI billing."""
from types import SimpleNamespace

import pytest

from radich.agents.llm import LLM_NODE, build_m19_2_components
from radich.agents import llm_testing_deployment
from radich.contracts import RunState
from radich.integrations.costs import CostGuard, TokenRates
from radich.integrations.llm import (
    LLMProviderError, LLMResult, OpenAIResponsesAdapter,
)
from radich.scheduler import Scheduler


class FakeResponses:
    def __init__(self, response=None, exc=None):
        self.calls = []
        self.response = response or SimpleNamespace(
            status="completed", output_text="Una síntesis fiel.",
            usage=SimpleNamespace(input_tokens=11, output_tokens=6),
        )
        self.exc = exc

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.exc is not None:
            raise self.exc
        return self.response


class FakeLedger:
    def __init__(self):
        self.reservations = []
        self.settlements = []
        self.uncertain = []

    def reserve(self, run_id, month, model, usd):
        self.reservations.append((run_id, month, model, usd))

    def settle(self, run_id, usd, input_tokens, output_tokens):
        self.settlements.append((run_id, usd, input_tokens, output_tokens))

    def flag_uncertain(self, run_id):
        self.uncertain.append(run_id)


class FakeAdapter:
    def __init__(self):
        self.calls = []
        self.model = "fake-model"
        self.max_output_tokens = 256

    def generate(self, text):
        self.calls.append(text)
        return LLMResult("openai", "fake-model", "Interpretación sin herramientas", 10, 7)


def test_openai_adapter_uses_bounded_no_tools_no_storage_response():
    responses = FakeResponses()
    adapter = OpenAIResponsesAdapter(
        api_key="mock-key", model="test-model",
        client=SimpleNamespace(responses=responses),
    )
    result = adapter.generate("Ejemplo")
    assert result == LLMResult("openai", "test-model", "Una síntesis fiel.", 11, 6)
    assert len(responses.calls) == 1
    call = responses.calls[0]
    assert call["store"] is False and call["tools"] == []
    assert call["max_output_tokens"] == 256
    assert call["input"] == [{"role": "user", "content": "Ejemplo"}]
    assert "instructions" in call and "Ejemplo" not in call["instructions"]


def test_openai_adapter_sanitizes_errors_and_rejects_bad_input():
    responses = FakeResponses(exc=RuntimeError("secret-remote-response"))
    adapter = OpenAIResponsesAdapter(
        api_key="mock-key", model="test-model",
        client=SimpleNamespace(responses=responses),
    )
    with pytest.raises(ValueError):
        adapter.generate(" ")
    assert responses.calls == []
    with pytest.raises(LLMProviderError) as exc:
        adapter.generate("texto")
    assert "secret" not in str(exc.value)


def test_openai_adapter_rejects_empty_or_incomplete_output():
    for response in (
        SimpleNamespace(status="incomplete", output_text="partial", usage=None),
        SimpleNamespace(status="completed", output_text="", usage=None),
    ):
        adapter = OpenAIResponsesAdapter(
            api_key="mock-key", model="fake",
            client=SimpleNamespace(responses=FakeResponses(response=response)),
        )
        with pytest.raises(LLMProviderError):
            adapter.generate("texto")


def test_llm_dag_denies_network_without_server_grant():
    adapter = FakeAdapter()
    graph, handlers = build_m19_2_components("run-1", adapter)
    assert graph.topological_order() == ("extract", LLM_NODE)
    result = Scheduler(graph, handlers).run("run-1", {"extract": {"text": "Hola  mundo"}})
    assert result.state == RunState.FAILED
    assert result.outputs[LLM_NODE].error.startswith("DENY")
    assert adapter.calls == []


def test_llm_dag_runs_with_explicit_grant_and_records_usage():
    adapter = FakeAdapter()
    ledger = FakeLedger()
    guard = CostGuard(ledger, TokenRates("1.0", "2.0"))
    graph, handlers = build_m19_2_components(
        "run-2", adapter, grant_llm=True, cost_guard=guard
    )
    result = Scheduler(graph, handlers).run("run-2", {"extract": {"text": "  Hola mundo  "}})
    assert result.state == RunState.COMPLETED
    assert adapter.calls == ["Hola mundo"]
    output = result.outputs[LLM_NODE].payload
    assert output["interpretation"] == "Interpretación sin herramientas"
    assert output["usage"] == {"input_tokens": 10, "output_tokens": 7}
    assert len(ledger.reservations) == 1
    assert len(ledger.settlements) == 1
    assert ledger.uncertain == []


def test_granted_llm_requires_cost_guard():
    with pytest.raises(ValueError, match="durable cost guard"):
        build_m19_2_components("run", FakeAdapter(), grant_llm=True)



@pytest.mark.parametrize("flag", [None, "", "1", "true", "YES"])
def test_llm_factory_is_disabled_by_default(monkeypatch, flag):
    if flag is None:
        monkeypatch.delenv("RADICH_M19_LLM_TESTING_ENABLED", raising=False)
    else:
        monkeypatch.setenv("RADICH_M19_LLM_TESTING_ENABLED", flag)
    with pytest.raises(RuntimeError, match="disabled by default"):
        llm_testing_deployment.build_app()


def test_llm_factory_requires_dedicated_config(monkeypatch):
    monkeypatch.setenv("RADICH_M19_LLM_TESTING_ENABLED", "yes")
    for key in (
        "RADICH_M19_DATABASE_URL", "RADICH_M19_API_KEY",
        "RADICH_M19_OPENAI_API_KEY", "RADICH_M19_OPENAI_MODEL",
        "RADICH_M19_INPUT_USD_PER_1M", "RADICH_M19_OUTPUT_USD_PER_1M",
        "RADICH_M19_MAX_RUN_USD", "RADICH_M19_MAX_MONTH_USD",
    ):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(RuntimeError, match="requires dedicated"):
        llm_testing_deployment.build_app()


def test_llm_factory_passes_only_server_selected_model_and_credentials(monkeypatch):
    monkeypatch.setenv("RADICH_M19_LLM_TESTING_ENABLED", "yes")
    values = {
        "RADICH_M19_DATABASE_URL": "postgresql://isolated",
        "RADICH_M19_API_KEY": "sandbox-only",
        "RADICH_M19_OPENAI_API_KEY": "mock-secret",
        "RADICH_M19_OPENAI_MODEL": "model-from-server",
        "RADICH_M19_INPUT_USD_PER_1M": "1.25",
        "RADICH_M19_OUTPUT_USD_PER_1M": "5.00",
        "RADICH_M19_MAX_RUN_USD": "0.10",
        "RADICH_M19_MAX_MONTH_USD": "5.00",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    received = {}
    monkeypatch.setattr(
        llm_testing_deployment, "_build_llm_app",
        lambda **kwargs: received.update(kwargs) or "app",
    )
    assert llm_testing_deployment.build_app() == "app"
    assert received == {
        "dsn": "postgresql://isolated", "api_key": "sandbox-only",
        "openai_key": "mock-secret", "model": "model-from-server",
        "input_rate": "1.25", "output_rate": "5.00",
        "run_cap": "0.10", "month_cap": "5.00",
    }
