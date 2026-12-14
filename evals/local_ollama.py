"""Opt-in loopback-only structured decoding for reproducible, unbilled evaluations.

This is a separate model interface, not a silent repair of invalid responses.
No labels, reference queries or unobserved counterexamples enter the grammar.
"""

import json
from time import monotonic

import httpx

from course_content.sql_tasks import SCENARIOS
from tutor.provider import ChatModel


def _object(**fields):
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def _choice(*values):
    return {"type": "string", "enum": list(values)}


def _one(schema):
    return {"type": "array", "items": schema, "minItems": 1, "maxItems": 1}


def response_grammar(messages):
    """Constrain the syntax of a single decision. Model still chooses its action or abstains."""
    payload = json.loads(messages[-1]["content"])
    if "available_citations" not in payload:
        return _object(
            verdict=_choice("passed", "mismatch", "rejected", "requirement_mismatch", "unknown"),
            hint={"type": "string", "minLength": 1, "maxLength": 300},
            counterexample={"anyOf": [{"type": "null"}, _object(scenario=_choice(*SCENARIOS), seed={"const": 0})]},
        )

    choices = []
    done = {a["name"] for a in payload["completed_actions"]}
    actions = {
        "check_student_sql": _object(scenarios={"const": list(SCENARIOS)}, seed={"const": 0}),
        "inspect_student_sql": _object(),
        "run_student_sql": _object(scenario=_choice(*SCENARIOS), seed={"const": 0}),
        "search_course": _object(query={"type": "string", "minLength": 1, "maxLength": 100}),
    }
    if "课程检索工具已禁用" in messages[0]["content"]:
        actions.pop("search_course")
    for name, args in actions.items():
        if name not in done and payload["remaining_tools"] and payload["remaining_model_calls_after_this"]:
            choices.append(_object(actions=_one(_object(name=_choice(name), args=args))))
    refs = payload["available_citations"]
    for need_quote in (False, True):
        ids = [r["id"] for r in refs if r["quote_required"] == need_quote]
        if ids:
            fields = {"id": _choice(*ids)}
            if need_quote:
                fields["quote"] = {"type": "string", "minLength": 1, "maxLength": 240}
            choices.append(_object(finish=_object(kind=_choice("answer"), citations=_one(_object(**fields)),
                                                  context_use=_choice("none", "foundation", "boundary", "transfer"))))
    choices.extend([_object(finish=_object(kind=_choice("clarify"), question=_choice("goal", "expected_rows"))),
                    _object(finish=_object(kind=_choice("insufficient")))])
    return {"oneOf": choices}


class LocalOllama:
    """Use local streaming for measured first-content latency and full completion timing."""

    def __init__(self, seed=3407, *, transport=None):
        self.seed = seed
        self.client = httpx.AsyncClient(base_url="http://127.0.0.1:11434", trust_env=False,
                                        follow_redirects=False, transport=transport)

    async def aclose(self):
        await self.client.aclose()

    async def reply_json(self, messages, timeout, *, model, max_tokens=256):
        if not model or "/" in model or "cloud" in model.lower():
            raise ValueError("Supply a locally installed model tag.")
        record = ChatModel._start_call()
        if record is None:
            record = {}
        grammar = response_grammar(messages)
        request = {"model": model, "messages": messages, "stream": True, "format": grammar,
                   "options": {"temperature": 0, "seed": self.seed, "num_ctx": 8192, "num_predict": max_tokens}}
        start = monotonic()
        chunks = []
        try:
            async with self.client.stream("POST", "/api/chat", json=request, timeout=timeout) as response:
                if not response.is_success:
                    record.update(error="http_error", http_status=response.status_code)
                    response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line:
                        continue
                    event = json.loads(line)
                    token = event.get("message", {}).get("content", "")
                    if token:
                        if not chunks:
                            record["ttft_ms"] = round((monotonic() - start) * 1000, 3)
                        chunks.append(token)
                    if not event.get("done"):
                        continue
                    for field in ("load", "prompt_eval", "eval"):
                        duration = event.get(field + "_duration")
                        if type(duration) is int:
                            record[field + "_ms"] = round(duration / 1e6, 3)
                    n, m = event.get("prompt_eval_count"), event.get("eval_count")
                    if type(n) is int and type(m) is int:
                        record.update(prompt_tokens=n, completion_tokens=m, total_tokens=n+m)
                    return {"content": "".join(chunks), "finish_reason": event.get("done_reason")}
            raise ValueError("Incomplete stream.")
        finally:
            record["latency_ms"] = round((monotonic() - start)*1000, 3)
