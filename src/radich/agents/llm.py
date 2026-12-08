"""M19.2: opt-in, permission-guarded cognitive DAG for A01.

This does not replace the existing offline A01 or M15 workflow.
"""
from __future__ import annotations

from ..contracts import EdgeSpec, NodeInput, NodeOutput, NodeSpec
from ..demo import demo_handlers
from ..graph import NodeGraph
from ..integrations.llm import LLMAdapter, LLMResult
from ..policy import AuthorizedHandler, ExecutionContext, NodePolicy, PolicyEngine
from ..registry import NodeRegistry

LLM_NODE = "agent_a01_llm"
LLM_PERMISSION = "llm.openai.generate"


class LLMTextAgent:
    """Only reads text produced by extract; no client-controlled model or tools."""

    def __init__(self, adapter: LLMAdapter):
        if not callable(getattr(adapter, "generate", None)):
            raise TypeError("adapter must provide generate(text)")
        self.adapter = adapter

    def __call__(self, inp: NodeInput) -> NodeOutput:
        if inp.node_id != LLM_NODE:
            return NodeOutput(inp.run_id, inp.node_id, {}, False, "DENY: wrong LLM node")
        if set(inp.payload) != {"dependencies"}:
            return NodeOutput(inp.run_id, inp.node_id, {}, False, "invalid LLM input fields")
        dependencies = inp.payload["dependencies"]
        extract = dependencies.get("extract") if isinstance(dependencies, dict) else None
        text = extract.get("text") if isinstance(extract, dict) else None
        if not isinstance(text, str) or not text.strip():
            return NodeOutput(inp.run_id, inp.node_id, {}, False, "missing extract text")

        result = self.adapter.generate(text)
        if not isinstance(result, LLMResult) or not result.text.strip():
            return NodeOutput(inp.run_id, inp.node_id, {}, False, "invalid LLM result")
        return NodeOutput(
            inp.run_id, inp.node_id, {
                "agent_id": "A01",
                "interpretation": result.text,
                "provider": result.provider,
                "model": result.model,
                "usage": {
                    "input_tokens": result.input_tokens,
                    "output_tokens": result.output_tokens,
                },
            }, True,
        )


def build_m19_2_components(
    run_id: str, adapter: LLMAdapter, *, grant_llm: bool = False,
) -> tuple[NodeGraph, dict]:
    """Explicit grant is server-side; defaults to denying the network-capable node."""
    if type(grant_llm) is not bool:
        raise TypeError("grant_llm must be bool")
    registry = NodeRegistry()
    graph = NodeGraph(registry)
    registry.register(NodeSpec("extract", "demo.extract", "1.0"))
    registry.register(NodeSpec(LLM_NODE, "agent.llm", "0.1",
                               config={"agent_id": "A01", "provider": "openai"}))
    graph.add_node("extract")
    graph.add_node(LLM_NODE)
    graph.add_edge(EdgeSpec("extract", LLM_NODE))

    context = ExecutionContext(
        run_id=run_id,
        actor="m19.2-llm-testing",
        permissions=frozenset({LLM_PERMISSION}) if grant_llm else frozenset(),
    )
    llm_handler = AuthorizedHandler(
        LLMTextAgent(adapter), PolicyEngine(), context,
        NodePolicy(required_permission=LLM_PERMISSION),
    )
    return graph, {"extract": demo_handlers()["extract"], LLM_NODE: llm_handler}
