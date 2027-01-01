"""M19.2 opt-in ASGI factory. Not used by existing M15 or A01 containers.

Deploy only as a separately configured experimental service with its own DB.
"""
from __future__ import annotations

import os


def _build_llm_app(*, dsn: str, api_key: str, openai_key: str, model: str,
                   input_rate: str, output_rate: str, run_cap: str, month_cap: str):
    from ..api import create_app
    from ..integrations.llm import OpenAIResponsesAdapter
    from ..integrations.costs import BudgetCaps, CostGuard, PostgresCostLedger, TokenRates
    from .llm import build_m19_2_components
    from .service import M17AgentRepository, M17AgentRunner

    rates = TokenRates(input_rate, output_rate)
    caps = BudgetCaps(run_cap, month_cap)
    ledger = PostgresCostLedger(dsn, caps)
    ledger.initialize_schema()
    guard = CostGuard(ledger, rates)
    adapter = OpenAIResponsesAdapter(api_key=openai_key, model=model)
    repository = M17AgentRepository(dsn)
    repository.initialize_schema()
    runner = M17AgentRunner(
        repository,
        components_builder=lambda run_id: build_m19_2_components(
            run_id, adapter, grant_llm=True, cost_guard=guard
        ),
    )
    return create_app(
        runner=runner, repository=repository, api_key=api_key,
        resume_runner=runner, progress_reader=repository,
        cost_reader=ledger,
    )


def build_app():
    """Fail closed unless an operator explicitly opts in with isolated secrets."""
    if os.environ.get("RADICH_M19_LLM_TESTING_ENABLED") != "yes":
        raise RuntimeError("M19.2 LLM experiment is disabled by default")

    names = (
        "RADICH_M19_DATABASE_URL",
        "RADICH_M19_API_KEY",
        "RADICH_M19_OPENAI_API_KEY",
        "RADICH_M19_OPENAI_MODEL",
        "RADICH_M19_INPUT_USD_PER_1M",
        "RADICH_M19_OUTPUT_USD_PER_1M",
        "RADICH_M19_MAX_RUN_USD",
        "RADICH_M19_MAX_MONTH_USD",
    )
    values = {name: os.environ.get(name, "") for name in names}
    if any(not value.strip() for value in values.values()):
        raise RuntimeError("M19.2 requires dedicated DB, API key, OpenAI key and model")
    return _build_llm_app(
        dsn=values["RADICH_M19_DATABASE_URL"],
        api_key=values["RADICH_M19_API_KEY"],
        openai_key=values["RADICH_M19_OPENAI_API_KEY"],
        model=values["RADICH_M19_OPENAI_MODEL"],
        input_rate=values["RADICH_M19_INPUT_USD_PER_1M"],
        output_rate=values["RADICH_M19_OUTPUT_USD_PER_1M"],
        run_cap=values["RADICH_M19_MAX_RUN_USD"],
        month_cap=values["RADICH_M19_MAX_MONTH_USD"],
    )
