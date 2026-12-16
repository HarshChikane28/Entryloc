"""A tool-using agent: the model chooses tools, code runs them, and every call is logged.

How to teach it (Harsh's requirement, 2026-11-05), cheapest first:
1. Describe each tool well: a clear name, a description and typed arguments (a Pydantic model).
2. Add worked examples to teach/tool_examples.json. The most relevant ones go into the prompt.
3. Measure on the golden set; fine-tune (LoRA) only if this plateaus.

Tools are marked with their effect. "read" and "compute" tools run straight away. "propose" tools never
change anything themselves: they return a proposal, and a CA approves it in the app.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal, Sequence

from pydantic import BaseModel, ValidationError

from .audit import AuditLog
from .llm import LLM

Effect = Literal["read", "compute", "propose", "sandbox"]  # sandbox: writes only to a test or shadow company

AGENT_SYSTEM = (
    "You are an assistant in an Indian chartered accountant's office.\n"
    "- Use the tools for every calculation, GST split and lookup. Never do arithmetic yourself.\n"
    "- Amounts use Indian digit grouping (1,18,000 = one lakh eighteen thousand); pass plain numbers to tools.\n"
    "- If the tools can't answer, or the question needs a CA's judgement, say so plainly.\n"
    "- Tools that change records only create proposals; a CA approves them.\n"
    "- Answer in one or two short sentences that state the amounts."
)


def _inline_refs(node: Any, defs: dict) -> Any:
    """Replace Pydantic's $ref links with the definitions they point to. Ollama passes only plain schema keys
    to the model, so a nested argument (a list of voucher entries, say) must be spelled out in place."""
    if isinstance(node, dict):
        if "$ref" in node:
            target = defs[node["$ref"].rsplit("/", 1)[-1]]
            return _inline_refs({**target, **{k: v for k, v in node.items() if k != "$ref"}}, defs)
        return {k: _inline_refs(v, defs) for k, v in node.items() if k != "$defs"}
    if isinstance(node, list):
        return [_inline_refs(v, defs) for v in node]
    return node


def _clean_schema(node: Any, in_properties: bool = False) -> Any:
    """Drop Pydantic's 'title' keys (noise for the model), keeping any argument that happens to be named 'title'."""
    if isinstance(node, dict):
        if in_properties:
            return {name: _clean_schema(schema) for name, schema in node.items()}
        return {k: _clean_schema(v, in_properties=(k == "properties")) for k, v in node.items()
                if not (k == "title" and isinstance(v, str))}
    if isinstance(node, list):
        return [_clean_schema(v) for v in node]
    return node


@dataclass
class Tool:
    name: str
    description: str
    args_model: type[BaseModel]
    func: Callable[[Any], Any]
    effect: Effect = "compute"

    def schema(self) -> dict:
        return {"type": "function", "function": {
            "name": self.name, "description": self.description,
            "parameters": _clean_schema(_inline_refs(schema := self.args_model.model_json_schema(),
                                                      schema.get("$defs", {})))}}


class ToolRegistry:
    def __init__(self, tools: Sequence[Tool] = ()):
        self._tools: dict[str, Tool] = {}
        for tool in tools:
            self.add(tool)

    def add(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"tool {tool.name!r} is already registered")
        self._tools[tool.name] = tool

    def names(self) -> list[str]:
        return list(self._tools)

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def schemas(self) -> list[dict]:
        return [t.schema() for t in self._tools.values()]

    def call(self, name: str, raw_args: Any) -> dict:
        """Run a tool. Never raises: problems go back to the model as {"error": ...} so it can correct itself."""
        tool = self._tools.get(name)
        if tool is None:
            return {"error": f"unknown tool {name!r}; available tools: {', '.join(self._tools)}"}
        args = raw_args
        if isinstance(args, str):
            try:
                args = json.loads(args) if args.strip() else {}
            except json.JSONDecodeError:
                return {"error": "the arguments were not valid JSON"}
        try:
            parsed = tool.args_model.model_validate(args or {})
        except ValidationError as e:
            details = "; ".join(f"{'.'.join(str(p) for p in err['loc']) or 'arguments'}: {err['msg']}" for err in e.errors())
            return {"error": f"bad arguments: {details}"}
        try:
            result = tool.func(parsed)
        except Exception as e:  # report to the model; the audit log keeps the details
            return {"error": f"{type(e).__name__}: {e}"}
        return result if isinstance(result, dict) else {"result": result}


@dataclass
class ToolExample:
    task: str
    steps: list[dict]  # [{"tool": ..., "args": {...}, "result": {...}}]
    answer: str


def load_examples(path: Path) -> list[ToolExample]:
    path = Path(path)
    if not path.exists():
        return []
    return [ToolExample(e["task"], e.get("steps", []), e["answer"]) for e in json.loads(path.read_text(encoding="utf-8"))]


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]+", text.lower()) if len(w) > 2}


def pick_examples(examples: Sequence[ToolExample], task: str, k: int = 4) -> list[ToolExample]:
    """The worked examples that share the most words with the task."""
    target = _words(task)
    scored = sorted(((len(target & _words(e.task)), i) for i, e in enumerate(examples)), reverse=True)
    return [examples[i] for score, i in scored[:k] if score > 0]


def render_examples(examples: Sequence[ToolExample]) -> str:
    blocks = []
    for n, ex in enumerate(examples, 1):
        lines = [f"Example {n}", f"Task: {ex.task}"]
        for step in ex.steps:
            lines.append(f"Call {step['tool']} {json.dumps(step.get('args', {}), ensure_ascii=False)} "
                         f"→ {json.dumps(step.get('result', {}), ensure_ascii=False)}")
        lines.append(f"Answer: {ex.answer}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


@dataclass
class AgentStep:
    tool: str
    args: Any
    result: dict


@dataclass
class AgentResult:
    answer: str
    steps: list[AgentStep] = field(default_factory=list)
    proposals: list[dict] = field(default_factory=list)
    finished: bool = True


class Agent:
    def __init__(self, llm: LLM, registry: ToolRegistry, audit: AuditLog | None = None,
                 examples: Sequence[ToolExample] = (), max_rounds: int = 6, system: str | None = None,
                 max_tokens: int = 600, compact: bool = False):
        self.separators = (",", ":") if compact else None  # compact JSON: fewer tokens for the model to read
        self.system = system or AGENT_SYSTEM
        self.max_tokens = max_tokens
        self.llm = llm
        self.registry = registry
        self.audit = audit
        self.examples = list(examples)
        self.max_rounds = max_rounds

    def _log(self, action: str, details: dict) -> None:
        if self.audit is not None:
            self.audit.append("ai", action, {"model": getattr(self.llm, "model", None), **details})

    def system_prompt(self, task: str) -> str:
        shown = pick_examples(self.examples, task)
        if not shown:
            return self.system
        return f"{self.system}\n\nWorked examples of good tool use:\n\n{render_examples(shown)}"

    def run(self, task: str, context: str = "", history: Sequence[dict] = ()) -> AgentResult:
        """history: earlier {"role": "user"|"assistant", "content"} turns of a conversation, oldest first."""
        messages: list[dict] = [
            {"role": "system", "content": self.system_prompt(task)},
            *({"role": t["role"], "content": t["content"]} for t in history),
            {"role": "user", "content": f"{task}\n\nContext:\n{context}" if context else task},
        ]
        steps: list[AgentStep] = []
        proposals: list[dict] = []
        for _ in range(self.max_rounds):
            reply = self.llm.chat(messages, tools=self.registry.schemas(), max_tokens=self.max_tokens)
            if not reply.tool_calls:
                answer = reply.content.strip()
                self._log("agent_answer", {"task": task, "answer": answer, "tool_calls": len(steps)})
                return AgentResult(answer, steps, proposals, True)
            messages.append({"role": "assistant", "content": reply.content, "tool_calls": reply.tool_calls})
            for call in reply.tool_calls:
                fn = call.get("function") or {}
                name, args = fn.get("name", ""), fn.get("arguments", {})
                result = self.registry.call(name, args)
                tool = self.registry.get(name)
                if tool is not None and tool.effect == "propose" and "proposal" in result:
                    proposals.append(result["proposal"])
                steps.append(AgentStep(name, args, result))
                self._log("tool_call", {"tool": name, "args": args, "result": result})
                messages.append({"role": "tool", "content": json.dumps(result, ensure_ascii=False, default=str,
                                                                        separators=self.separators),
                                 "tool_name": name})
        self._log("agent_gave_up", {"task": task, "tool_calls": len(steps), "max_rounds": self.max_rounds})
        return AgentResult("", steps, proposals, False)
