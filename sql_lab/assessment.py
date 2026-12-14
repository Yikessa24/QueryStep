"""Map execution evidence to teaching outcomes. Never count infrastructure failures as student errors."""

from course_content.sql_tasks import SCENARIOS

VERDICTS = ("unanswered", "invalid_format", "syntax_error", "unsupported", "unsafe_operation",
            "requirement_mismatch", "semantic_error", "passed", "inconclusive", "system_error")
_INVALID_QUERY = {"syntax_error", "invalid_sql", "unknown_column", "unknown_table",
                  "ambiguous_column", "invalid_aggregate", "invalid_identifier"}
_SYSTEM = {"worker_error", "sql_parser_unavailable", "sandbox_unavailable", "reference_execution_failed"}


def input_verdict(raw):
    return "unanswered" if isinstance(raw, str) and not raw.strip() else "invalid_format"


def classify(result):
    """Use the returned evidence only. Running an example is never a full check."""
    check = result.get("check") or {}
    query = result.get("query") or {}
    status = check.get("status") or query.get("status")
    code = check.get("message") or query.get("error")
    if not status:
        # Inspection-only routes have no top-level query or check. A successful
        # syntax inspection alone carries no evidence of semantic correctness.
        evidence = result.get("evidence") or []
        for entry in evidence:
            data = entry.get("data") or {}
            if (not entry.get("error") and entry.get("tool") == "inspect_student_sql"
                    and data.get("valid") is False):
                status, code = "rejected", data.get("error")
                break
        else:
            reason = (result.get("metrics") or {}).get("finish_reason")
            if reason == "tool_error" or (evidence and all(e.get("error") for e in evidence)):
                return "system_error"
    if status == "mismatch" and check.get("counterexample"):
        return "semantic_error"
    if status == "requirement_mismatch":
        return "requirement_mismatch"
    if (status == "passed" and check.get("passed") and check.get("checked") == len(SCENARIOS)
            and check.get("total") == len(SCENARIOS)):
        return "passed"
    if code in _SYSTEM:
        return "system_error"
    if code in _INVALID_QUERY:
        return "syntax_error"
    if code in {"unsafe_operation", "query_not_allowed"}:
        return "unsafe_operation"
    if code in {"query_timeout", "query_cancelled", "memory_limit_exceeded", "result_limit_exceeded"}:
        return "inconclusive"
    if status == "rejected":
        return "unsupported"
    if status == "error" and code not in {"result_limit_exceeded", "memory_limit_exceeded", "query_error"}:
        return "system_error"
    return "inconclusive"


def assessment(result):
    verdict = classify(result)
    check = result.get("check") or {}
    method = check.get("requirements")
    semantic = {"semantic_error": "different", "passed": "matched"}.get(verdict, "unverified")
    if (verdict == "requirement_mismatch" and check.get("checked") == len(SCENARIOS)
            and check.get("total") == len(SCENARIOS)):
        semantic = "matched"
    return {"verdict": verdict, "semantic": semantic,
            "method": ("unassessed" if not method else
                       "met" if method["satisfied"] else "alternative" if method["allow_alternative"] else "unmet"),
            "scenarios_checked": check.get("checked", 0), "scenarios_available": len(SCENARIOS)}
