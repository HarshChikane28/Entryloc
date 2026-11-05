import json

from pydantic import BaseModel

from ca_ai.agent import Agent, Tool, ToolRegistry, load_examples, pick_examples
from ca_ai.audit import AuditLog
from ca_ai.llm import ChatReply
from ca_ai.service import TOOL_EXAMPLES
from ca_ai.tools import builtin_tools

from conftest import LEDGERS, FakeLLM


def scripted(*replies):
    queue = list(replies)
    return FakeLLM(lambda *_: queue.pop(0))


def tool_call(name, args):
    return ChatReply("", tool_calls=[{"function": {"name": name, "arguments": args}}])


def test_the_agent_calls_a_tool_then_answers_and_everything_is_logged(tmp_path):
    llm = scripted(tool_call("gst_split_inclusive", {"total": "118000", "rate": 18}),
                   ChatReply("Taxable value Rs 1,00,000.00 and GST Rs 18,000.00."))
    audit = AuditLog(tmp_path / "audit.jsonl")
    agent = Agent(llm, ToolRegistry(builtin_tools()), audit, load_examples(TOOL_EXAMPLES))
    result = agent.run("Rs 1,18,000 includes GST at 18%. Split it into taxable value and GST.")
    assert result.finished and "18,000" in result.answer
    assert result.steps[0].result == {"taxable_value": "100000.00", "gst": "18000.00"}
    tool_message = llm.calls[1]["messages"][-1]
    assert tool_message["role"] == "tool" and "100000.00" in tool_message["content"]
    assert "Worked examples" in llm.calls[0]["messages"][0]["content"]  # teaching examples go into the prompt
    assert [e["action"] for e in audit.entries()] == ["tool_call", "agent_answer"]
    assert audit.verify()[0]


def test_bad_tool_calls_are_reported_back_to_the_model_not_raised():
    registry = ToolRegistry(builtin_tools())
    assert "bad arguments" in registry.call("calculate", {"expr": "1+1"})["error"]
    assert "unknown tool" in registry.call("send_email", {})["error"]
    assert "CalcError" in registry.call("calculate", {"expression": "__import__('os')"})["error"]
    assert registry.call("calculate", '{"expression": "2*3"}')["result"] == "6.00"


def test_tool_schemas_are_clean_json_schema():
    schemas = ToolRegistry(builtin_tools(LEDGERS)).schemas()
    assert [s["function"]["name"] for s in schemas] == ["calculate", "gst_split_inclusive", "gst_tax",
                                                        "validate_gstin", "find_ledger"]
    assert '"title"' not in json.dumps([s["function"]["parameters"] for s in schemas])
    assert schemas[2]["function"]["parameters"]["required"] == ["taxable_value", "rate", "intra_state"]


def test_find_ledger():
    registry = ToolRegistry(builtin_tools(LEDGERS))
    matches = registry.call("find_ledger", {"query": "shah"})["matches"]
    assert matches[0]["name"] == "Shah Metals (Sundry Creditors)"


def test_propose_tools_only_collect_proposals():
    class Args(BaseModel):
        ledger: str

    tool = Tool("propose_ledger", "Propose a ledger for the CA to approve.", Args,
                lambda a: {"proposal": {"kind": "ledger", "ledger": a.ledger}}, effect="propose")
    llm = scripted(tool_call("propose_ledger", {"ledger": "Rent"}), ChatReply("Proposed Rent for the CA."))
    result = Agent(llm, ToolRegistry([tool])).run("What ledger for the rent payment?")
    assert result.proposals == [{"kind": "ledger", "ledger": "Rent"}]


def test_the_agent_stops_after_max_rounds():
    llm = FakeLLM(lambda *_: tool_call("calculate", {"expression": "1+1"}))
    result = Agent(llm, ToolRegistry(builtin_tools()), max_rounds=3).run("loop forever")
    assert not result.finished and len(result.steps) == 3


def test_examples_are_picked_by_topic():
    examples = load_examples(TOOL_EXAMPLES)
    picked = pick_examples(examples, "What is the TDS on a contractor payment of Rs 50,000?", k=1)
    assert picked and "TDS" in picked[0].task
