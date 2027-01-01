"""M19.2 USD cost guard: durable reservation, reconciliation and fail-closed budgets.

This is a local model-price estimate, NOT the provider's final invoice. Prices
are explicit operator settings, not hardcoded vendor tariffs. No automatic
release of reservations after crashes or ambiguous provider responses.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_UP
from typing import Protocol

USD_QUANTUM = Decimal("0.000000000001")
MILLION = Decimal(1_000_000)
MAX_PROMPT_OVERHEAD_TOKENS = 1024


class CostLimitExceeded(ValueError):
    """The operation was blocked BEFORE sending a billable request."""


class CostAccountingError(RuntimeError):
    """Fail closed if usage or durable accounting cannot be established."""


def _positive_usd(value: object, field: str) -> Decimal:
    try:
        # Decimal(float) is forbidden to avoid silent binary-float errors.
        if isinstance(value, (float, bool)):
            raise ValueError(field)
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"{field} must be a positive USD decimal") from exc
    if not amount.is_finite() or amount <= 0 or amount > Decimal("1000000"):
        raise ValueError(f"{field} must be a finite positive USD amount")
    return amount


def _charge(value: Decimal) -> Decimal:
    return value.quantize(USD_QUANTUM, rounding=ROUND_UP)


def _token_count(value: object, name: str) -> int:
    if type(value) is not int or value < 0:
        raise CostAccountingError(f"Missing or invalid {name}; reservation retained")
    return value


@dataclass(frozen=True)
class TokenRates:
    """USD per 1 million *standard* input/output tokens for ONE configured model.

    Cached input is conservatively billed at the full input rate here; models
    with surcharges, nonstandard tiers or additional tool charges need separate
    verified tariffs and must not be used with this simple cost policy.
    """
    input_per_million: Decimal
    output_per_million: Decimal

    def __post_init__(self):
        object.__setattr__(self, "input_per_million",
                           _positive_usd(self.input_per_million, "input rate"))
        object.__setattr__(self, "output_per_million",
                           _positive_usd(self.output_per_million, "output rate"))

    def estimate(self, input_tokens: int, output_tokens: int) -> Decimal:
        _token_count(input_tokens, "input tokens")
        _token_count(output_tokens, "output tokens")
        return _charge((
            Decimal(input_tokens) * self.input_per_million
            + Decimal(output_tokens) * self.output_per_million
        ) / MILLION)


@dataclass(frozen=True)
class BudgetCaps:
    per_run_usd: Decimal
    per_month_usd: Decimal

    def __post_init__(self):
        object.__setattr__(self, "per_run_usd",
                           _positive_usd(self.per_run_usd, "per-run cap"))
        object.__setattr__(self, "per_month_usd",
                           _positive_usd(self.per_month_usd, "monthly cap"))
        if self.per_run_usd > self.per_month_usd:
            raise ValueError("per-run cap must not exceed monthly cap")


class CostLedger(Protocol):
    def reserve(self, run_id: str, month: str, model: str, usd: Decimal) -> None: ...
    def settle(self, run_id: str, usd: Decimal, input_tokens: int,
               output_tokens: int) -> None: ...
    def flag_uncertain(self, run_id: str) -> None: ...


class PostgresCostLedger:
    """Atomic USD budgets for one isolated M19 PostgreSQL database.

    A transaction locks the UTC-month budget row before every reservation,
    serializing concurrent requests across processes/containers. The monthly
    cap is stored durably and cannot be changed by tweaking a running .env.
    RESERVED and UNCERTAIN amounts continue counting against the budget.
    """
    SCHEMA = (
        """CREATE TABLE IF NOT EXISTS radich_llm_months (
            month_utc DATE PRIMARY KEY,
            cap_usd NUMERIC(24,12) NOT NULL CHECK (cap_usd > 0),
            spent_usd NUMERIC(24,12) NOT NULL DEFAULT 0 CHECK (spent_usd >= 0),
            reserved_usd NUMERIC(24,12) NOT NULL DEFAULT 0 CHECK (reserved_usd >= 0)
        )""",
        """CREATE TABLE IF NOT EXISTS radich_llm_calls (
            run_id TEXT PRIMARY KEY,
            month_utc DATE NOT NULL REFERENCES radich_llm_months(month_utc),
            model TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN
                ('RESERVED','UNCERTAIN','SETTLED','RECONCILED')),
            reserved_usd NUMERIC(24,12) NOT NULL CHECK (reserved_usd >= 0),
            charged_usd NUMERIC(24,12),
            input_tokens INTEGER,
            output_tokens INTEGER,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )""",
    )

    def __init__(self, dsn: str, caps: BudgetCaps):
        if not isinstance(dsn, str) or not dsn.strip():
            raise ValueError("Dedicated M19 PostgreSQL DSN is required")
        if not isinstance(caps, BudgetCaps):
            raise TypeError("caps must be BudgetCaps")
        self.dsn = dsn
        self.caps = caps

    def _connect(self):
        import psycopg
        return psycopg.connect(self.dsn, autocommit=True)

    def initialize_schema(self) -> None:
        with self._connect() as conn:
            with conn.transaction():
                for sql in self.SCHEMA:
                    conn.execute(sql)

    def reserve(self, run_id: str, month: str, model: str, usd: Decimal) -> None:
        if not run_id or not run_id.strip() or not model or not model.strip():
            raise ValueError("run_id and model are required")
        if usd > self.caps.per_run_usd:
            raise CostLimitExceeded("Per-run budget exceeded before LLM request")
        with self._connect() as conn:
            with conn.transaction():
                conn.execute(
                    "INSERT INTO radich_llm_months (month_utc, cap_usd) "
                    "VALUES (%s::date, %s) ON CONFLICT DO NOTHING",
                    (month, self.caps.per_month_usd),
                )
                row = conn.execute(
                    "SELECT cap_usd, spent_usd, reserved_usd FROM radich_llm_months "
                    "WHERE month_utc=%s::date FOR UPDATE", (month,)
                ).fetchone()
                if row[0] != self.caps.per_month_usd:
                    raise CostAccountingError(
                        "Monthly budget configuration changed; operator reconciliation required"
                    )
                if row[1] + row[2] + usd > row[0]:
                    raise CostLimitExceeded("Monthly budget exceeded before LLM request")
                if conn.execute(
                    "SELECT 1 FROM radich_llm_calls WHERE run_id=%s", (run_id,)
                ).fetchone() is not None:
                    raise CostLimitExceeded(
                        "LLM request for this run is already recorded; no automatic replay"
                    )
                # Duplicate run_id concurrent inserts fail atomically/closed.
                conn.execute(
                    "INSERT INTO radich_llm_calls "
                    "(run_id, month_utc, model, status, reserved_usd) "
                    "VALUES (%s, %s::date, %s, 'RESERVED', %s)",
                    (run_id, month, model, usd),
                )
                conn.execute(
                    "UPDATE radich_llm_months SET reserved_usd=reserved_usd+%s "
                    "WHERE month_utc=%s::date", (usd, month),
                )

    def settle(self, run_id: str, usd: Decimal, input_tokens: int,
               output_tokens: int) -> None:
        _token_count(input_tokens, "input tokens")
        _token_count(output_tokens, "output tokens")
        with self._connect() as conn:
            with conn.transaction():
                row = conn.execute(
                    "SELECT month_utc, reserved_usd, status "
                    "FROM radich_llm_calls WHERE run_id=%s FOR UPDATE",
                    (run_id,),
                ).fetchone()
                if row is None or row[2] != "RESERVED":
                    raise CostAccountingError("Missing or already settled cost reservation")
                conn.execute(
                    "UPDATE radich_llm_months SET "
                    "reserved_usd=reserved_usd-%s, spent_usd=spent_usd+%s "
                    "WHERE month_utc=%s", (row[1], usd, row[0]),
                )
                conn.execute(
                    "UPDATE radich_llm_calls SET status='SETTLED', "
                    "charged_usd=%s, input_tokens=%s, output_tokens=%s, "
                    "updated_at=now() WHERE run_id=%s",
                    (usd, input_tokens, output_tokens, run_id),
                )
                # Actual usage might exceed conservative preflight bounds.
                # It is always accounted for; subsequent requests are blocked.

    def flag_uncertain(self, run_id: str) -> None:
        """A timeout/crash may already have incurred charges: keep the hold."""
        with self._connect() as conn:
            with conn.transaction():
                conn.execute(
                    "UPDATE radich_llm_calls SET status='UNCERTAIN', updated_at=now() "
                    "WHERE run_id=%s AND status='RESERVED'", (run_id,)
                )

    def reconcile_uncertain(self, run_id: str, verified_usd: Decimal) -> None:
        """MANUAL ONLY after checking provider billing. Never expose as HTTP API."""
        if isinstance(verified_usd, bool):
            raise ValueError("invalid verified USD")
        try:
            verified_usd = Decimal(str(verified_usd))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError("invalid verified USD") from exc
        if not verified_usd.is_finite() or verified_usd < 0:
            raise ValueError("verified USD must be nonnegative")
        verified_usd = _charge(verified_usd)
        with self._connect() as conn:
            with conn.transaction():
                row = conn.execute(
                    "SELECT month_utc, reserved_usd, status FROM radich_llm_calls "
                    "WHERE run_id=%s FOR UPDATE", (run_id,)
                ).fetchone()
                if row is None or row[2] not in ("UNCERTAIN", "RESERVED"):
                    raise CostAccountingError("No outstanding reservation to reconcile")
                conn.execute(
                    "UPDATE radich_llm_months SET reserved_usd=reserved_usd-%s, "
                    "spent_usd=spent_usd+%s WHERE month_utc=%s",
                    (row[1], verified_usd, row[0]),
                )
                conn.execute(
                    "UPDATE radich_llm_calls SET status='RECONCILED', "
                    "charged_usd=%s, updated_at=now() WHERE run_id=%s",
                    (verified_usd, run_id),
                )

    def get_budget(self) -> dict:
        month = datetime.now(timezone.utc).strftime("%Y-%m-01")
        with self._connect() as conn:
            row = conn.execute(
                "SELECT spent_usd, reserved_usd FROM radich_llm_months "
                "WHERE month_utc=%s::date", (month,)
            ).fetchone()
        spent, reserved = row if row else (Decimal(0), Decimal(0))
        remaining = max(Decimal(0), self.caps.per_month_usd - spent - reserved)
        alert = (
            "BLOCKED" if remaining == 0 else
            "NEAR_LIMIT" if remaining <= self.caps.per_month_usd * Decimal("0.2")
            else "OK"
        )
        return {
            "month_utc": month, "currency": "USD",
            "cap_usd": str(self.caps.per_month_usd),
            "spent_usd": str(spent), "reserved_usd": str(reserved),
            "remaining_usd": str(remaining), "alert": alert,
        }

    def get_run_cost(self, run_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT month_utc, model, status, reserved_usd, charged_usd, "
                "input_tokens, output_tokens FROM radich_llm_calls WHERE run_id=%s",
                (run_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "run_id": run_id, "month_utc": str(row[0]), "currency": "USD",
            "model": row[1], "status": row[2],
            "reserved_usd": str(row[3]),
            "charged_usd": None if row[4] is None else str(row[4]),
            "input_tokens": row[5], "output_tokens": row[6],
        }


class CostGuard:
    """Never start an LLM call without an atomic persistent cost reservation."""

    def __init__(self, ledger: CostLedger, rates: TokenRates):
        self.ledger = ledger
        self.rates = rates

    def generate_for_run(self, run_id: str, text: str, adapter):
        if not isinstance(text, str) or not text.strip():
            raise ValueError("text is required")
        # A conservative local bound: each UTF-8 byte could be a token, plus
        # fixed instructions and protocol overhead. Not an API billing quote.
        from .llm import INSTRUCTIONS, MAX_INPUT_CHARS
        if len(text) > MAX_INPUT_CHARS:
            raise ValueError("text exceeds maximum")
        model = adapter.model
        bound_input = (
            len(text.encode("utf-8")) + len(INSTRUCTIONS.encode("utf-8"))
            + MAX_PROMPT_OVERHEAD_TOKENS
        )
        reserved = self.rates.estimate(bound_input, adapter.max_output_tokens)
        month = datetime.now(timezone.utc).strftime("%Y-%m-01")
        self.ledger.reserve(run_id, month, model, reserved)
        try:
            result = adapter.generate(text)
        except Exception:
            # Unknown vendor response may still be billable; hold reservation.
            self.ledger.flag_uncertain(run_id)
            raise
        if getattr(result, "model", None) != model:
            self.ledger.flag_uncertain(run_id)
            raise CostAccountingError("LLM model mismatch; reservation retained")
        try:
            inp = _token_count(result.input_tokens, "input tokens")
            out = _token_count(result.output_tokens, "output tokens")
            actual = self.rates.estimate(inp, out)
            self.ledger.settle(run_id, actual, inp, out)
        except Exception:
            self.ledger.flag_uncertain(run_id)
            raise
        return result
