"""M19.2 USD price policy tests: no network or billable API calls."""
from decimal import Decimal
from types import SimpleNamespace

import pytest

from radich.api import create_app
from radich.integrations.costs import (
    BudgetCaps, CostAccountingError, CostGuard, CostLimitExceeded,
    TokenRates,
)
from radich.integrations.llm import LLMResult


class MemoryLedger:
    def __init__(self, *, cap="0.05"):
        self.calls = {}
        self.month_spent = Decimal(0)
        self.month_reserved = Decimal(0)
        self.cap = Decimal(cap)

    def reserve(self, run_id, month, model, usd):
        if run_id in self.calls:
            raise CostLimitExceeded("Duplicate LLM call forbidden")
        if self.month_spent + self.month_reserved + usd > self.cap:
            raise CostLimitExceeded("Monthly budget exceeded")
        self.calls[run_id] = {"status": "RESERVED", "month": month,
                              "model": model, "reserved": usd}
        self.month_reserved += usd

    def settle(self, run_id, usd, input_tokens, output_tokens):
        row = self.calls[run_id]
        if row["status"] != "RESERVED":
            raise CostAccountingError("Already settled")
        row.update(status="SETTLED", charged=usd, input=input_tokens, output=output_tokens)
        self.month_reserved -= row["reserved"]
        self.month_spent += usd

    def flag_uncertain(self, run_id):
        if self.calls[run_id]["status"] == "RESERVED":
            self.calls[run_id]["status"] = "UNCERTAIN"


class FakeAdapter:
    model = "test-model"
    max_output_tokens = 20

    def __init__(self, *, fail=False, usage=(8, 5), model="test-model"):
        self.calls = []
        self.fail = fail
        self.usage = usage
        self.returned_model = model

    def generate(self, text):
        self.calls.append(text)
        if self.fail:
            raise RuntimeError("redacted provider failure")
        return LLMResult("openai", self.returned_model, "resultado",
                         self.usage[0], self.usage[1])


def test_rate_math_and_price_validation():
    rates = TokenRates("1.25", "5.00")
    assert rates.estimate(1000, 100) == Decimal("0.001750000000")
    assert rates.estimate(0, 0) == Decimal("0E-12")
    for bad in ("nan", "-1", "0", "infinity", 0.01, True):
        with pytest.raises(ValueError):
            TokenRates(bad, "1")
    with pytest.raises(ValueError):
        BudgetCaps("5", "1")
    with pytest.raises(CostAccountingError):
        rates.estimate(None, 0)


def test_success_reserves_before_network_and_reconciles_tokens():
    ledger = MemoryLedger(cap="1")
    adapter = FakeAdapter()
    guard = CostGuard(ledger, TokenRates("1", "4"))
    result = guard.generate_for_run("r1", "hola", adapter)
    assert result.text == "resultado"
    assert adapter.calls == ["hola"]
    row = ledger.calls["r1"]
    assert row["status"] == "SETTLED"
    assert row["charged"] == Decimal("0.000028000000")
    assert row["input"] == 8 and row["output"] == 5
    with pytest.raises(CostLimitExceeded):
        guard.generate_for_run("r1", "replay", adapter)
    assert len(adapter.calls) == 1


def test_budget_blocked_before_provider_call():
    adapter = FakeAdapter()
    ledger = MemoryLedger(cap="0.000001")
    guard = CostGuard(ledger, TokenRates("5", "20"))
    with pytest.raises(CostLimitExceeded):
        guard.generate_for_run("blocked", "hola", adapter)
    assert adapter.calls == []


def test_uncertain_holds_reservation_and_prevents_replay():
    ledger = MemoryLedger(cap="1")
    adapter = FakeAdapter(fail=True)
    guard = CostGuard(ledger, TokenRates("1", "1"))
    with pytest.raises(RuntimeError):
        guard.generate_for_run("r2", "hola", adapter)
    assert ledger.calls["r2"]["status"] == "UNCERTAIN"
    assert ledger.month_reserved > 0
    with pytest.raises(CostLimitExceeded):
        guard.generate_for_run("r2", "hola", adapter)
    assert len(adapter.calls) == 1


@pytest.mark.parametrize("usage", [(None, 5), (3, None), (-1, 7)])
def test_bad_provider_usage_holds_reservation(usage):
    ledger = MemoryLedger(cap="1")
    adapter = FakeAdapter(usage=usage)
    guard = CostGuard(ledger, TokenRates("1", "1"))
    with pytest.raises(CostAccountingError, match="reservation retained"):
        guard.generate_for_run("r3", "hola", adapter)
    assert ledger.calls["r3"]["status"] == "UNCERTAIN"


def test_provider_model_mismatch_holds_reservation():
    ledger = MemoryLedger(cap="1")
    adapter = FakeAdapter(model="unexpected-model")
    with pytest.raises(CostAccountingError, match="model mismatch"):
        CostGuard(ledger, TokenRates("1", "1")).generate_for_run(
            "r4", "hola", adapter
        )
    assert ledger.calls["r4"]["status"] == "UNCERTAIN"


class DummyCostReader:
    def get_budget(self):
        return dict(month_utc="2027-01-01", currency="USD", cap_usd="5",
                    spent_usd="1", reserved_usd="2", remaining_usd="2",
                    alert="OK")

    def get_run_cost(self, run_id):
        if run_id != "known":
            return None
        return dict(run_id=run_id, month_utc="2027-01-01", currency="USD",
                    model="test-model", status="SETTLED", reserved_usd="0.01",
                    charged_usd="0.005", input_tokens=10, output_tokens=5)


def test_cost_read_endpoints_are_authenticated_and_opt_in():
    from fastapi.testclient import TestClient

    app = create_app(
        runner=SimpleNamespace(run=lambda *args: None),
        repository=SimpleNamespace(get_run=lambda *args: None),
        api_key="private-only", cost_reader=DummyCostReader(),
    )
    client = TestClient(app)
    assert client.get("/v1/costs/budget").status_code == 401
    assert client.get("/v1/runs/known/cost").status_code == 401
    headers = {"X-API-Key": "private-only"}
    assert client.get("/v1/costs/budget", headers=headers).json()["remaining_usd"] == "2"
    assert client.get("/v1/runs/known/cost", headers=headers).json()["charged_usd"] == "0.005"
    assert client.get("/v1/runs/unknown/cost", headers=headers).status_code == 404
    default_app = create_app(
        runner=SimpleNamespace(run=lambda *args: None),
        repository=SimpleNamespace(get_run=lambda *args: None),
        api_key="private-only",
    )
    assert TestClient(default_app).get("/v1/costs/budget", headers=headers).status_code == 404
