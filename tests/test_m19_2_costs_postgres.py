"""M19.2 PostgreSQL ledger integration tests.

Only run against a transient test database; NO service calls to OpenAI.
The m09-postgres CI job supplies RADICH_TEST_DATABASE_URL.
"""
import os
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from uuid import uuid4

import pytest

psycopg = pytest.importorskip("psycopg")
from radich.integrations.costs import (
    BudgetCaps, CostAccountingError, CostLimitExceeded, PostgresCostLedger,
)

DSN = os.getenv("RADICH_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="real PostgreSQL required")


def new_ledger():
    ledger = PostgresCostLedger(DSN, BudgetCaps("0.030", "0.050"))
    ledger.initialize_schema()
    return ledger


def test_real_database_monthly_cap_and_duplicate_reservation():
    ledger = new_ledger()
    # Month intentionally isolated from test process's current UTC month.
    month = "2024-03-01"
    first = str(uuid4())
    second = str(uuid4())
    ledger.reserve(first, month, "test-model", Decimal("0.030"))
    with pytest.raises(CostLimitExceeded, match="Per-run"):
        ledger.reserve(str(uuid4()), month, "test-model", Decimal("0.031"))
    with pytest.raises(CostLimitExceeded, match="Monthly"):
        ledger.reserve(second, month, "test-model", Decimal("0.030"))
    ledger.settle(first, Decimal("0.012"), 120, 45)
    ledger.reserve(second, month, "test-model", Decimal("0.030"))
    with pytest.raises(CostLimitExceeded, match="already recorded"):
        ledger.reserve(first, month, "test-model", Decimal("0.001"))
    row = ledger.get_run_cost(first)
    assert row["status"] == "SETTLED" and row["charged_usd"] == "0.012000000000"


def test_uncertain_reservation_holds_until_verified_manual_reconciliation():
    ledger = new_ledger()
    month = "2024-04-01"
    run_id = str(uuid4())
    ledger.reserve(run_id, month, "test-model", Decimal("0.03"))
    ledger.flag_uncertain(run_id)
    assert ledger.get_run_cost(run_id)["status"] == "UNCERTAIN"
    with pytest.raises(CostLimitExceeded):
        ledger.reserve(run_id, month, "test-model", Decimal("0.01"))
    ledger.reconcile_uncertain(run_id, Decimal("0.007"))
    row = ledger.get_run_cost(run_id)
    assert row["status"] == "RECONCILED"
    assert row["charged_usd"] == "0.007000000000"


def test_two_workers_cannot_collect_more_than_monthly_budget():
    ledger = new_ledger()
    month = "2024-05-01"
    runs = [str(uuid4()), str(uuid4())]

    def attempt(run_id):
        try:
            ledger.reserve(run_id, month, "test-model", Decimal("0.030"))
            return "OK"
        except CostLimitExceeded:
            return "BLOCKED"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, runs))
    assert sorted(results) == ["BLOCKED", "OK"]


def test_monthly_cap_cannot_be_changed_by_restart():
    ledger = new_ledger()
    month = "2024-06-01"
    ledger.reserve(str(uuid4()), month, "test-model", Decimal("0.005"))
    other = PostgresCostLedger(DSN, BudgetCaps("0.03", "0.06"))
    with pytest.raises(CostAccountingError, match="configuration changed"):
        other.reserve(str(uuid4()), month, "test-model", Decimal("0.001"))
