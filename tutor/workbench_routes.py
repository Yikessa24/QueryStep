"""High-precision shortcuts for explicit, single-intent requests in the SQL workbench.

An unknown or compound request goes to the existing bounded planner. User-supplied
SQL never becomes a tool argument here; the API binds it to the original run.
"""

import asyncio
from dataclasses import dataclass
import re
from time import monotonic
import unicodedata

from course_content.sql_tasks import SCENARIOS

VERSION = "workbench-router-v1"


@dataclass(frozen=True)
class Route:
    kind: str
    concept: str = ""


# Concept lookups accept only complete definitions of known course topics.
# A top-ranked text about a different topic is never quoted as an answer.
CONCEPTS = {
    "leftjoin": ("LEFT JOIN 保留左表", "join", "left-join/preserves-left"),
    "innerjoin": ("INNER JOIN 匹配", "join", "join-types/inner-matches"),
    "groupby": ("GROUP BY 分组", "aggregate", "grouping/group-count"),
    "having": ("HAVING 筛选组", "aggregate", "having/filter-groups"),
    "count(*)": ("COUNT(*) 总行数", "aggregate", "count/row-count"),
    "distinct": ("DISTINCT 去重", "distinct", "distinct/whole-row"),
    "null": ("NULL 未知值", "null", "null/unknown"),
    "where": ("WHERE 过滤记录", "where", "where-filter/matching"),
    "exists": ("EXISTS 存在", "subquery", "subqueries/exists"),
    "unionall": ("UNION ALL 保留重复", "set_ops", "set-operations/union-all"),
    "union": ("UNION 去重", "set_ops", "set-operations/union"),
}
ALIASES = {"左连接": "leftjoin", "内连接": "innerjoin", "空值": "null", "分组": "groupby"}
_PATTERNS = {
    "clarify": r"为什么|哪里错了|哪里不对|帮我看看|看看|怎么办|help|why|不懂|我不会|不会做|帮帮我|",
    "hint": r"(?:[先只再]*给(?:我)?|[只先]要|来|需要)?(?:一?个|一点|点)?(?:提示|思路|线索)(?:就好|即可|吧)?(?:别给答案|不要给答案)?",
    "inspect": r"(?:只|仅|先)?(?:帮我)?(?:检测|检查|看|查)(?:一下|看)?(?:这条|我的|当前)?(?:sql)?(?:的)?语法(?:是否正确|有没有错|有无错误|错误)?|(?:这条|我的)?(?:sql)?语法(?:对吗|有错吗|正确吗)",
    "run": r"(?:只|先|仅)?(?:帮我)?(?:跑|执行|运行)(?:一下|一遍|下)?(?:这条|我的|当前)?(?:样例|示例|样例数据|示例数据|sql|查询)(?:看看)?",
    "check": r"(?:只|先)?(?:帮我)?(?:提交验证|判题|验证全部场景|检查所有场景|检查结果|验证这条sql|检查对错|判断对错|找个反例|找反例|这条sql对吗|我的sql对吗|我写对了吗)",
    "revision": r"(?:我)?(?:已经|又)?(?:改了|改好了|修改了|改完了|改过了)(?:请)?(?:再|重新)(?:验证|判题|检查|测)(?:一次|一下|下)?",
}


def route_for(message: str) -> Route:
    text = unicodedata.normalize("NFKC", message).lower()
    text = re.sub(r"[\s,.。!?、]", "", text)
    text = re.sub(r"^(?:麻烦你|能不能|能否|请问|请)", "", text)
    concept = re.fullmatch(r"(?:什么是|(?:只)?解释(?:一下)?|介绍(?:一下)?)(.{1,14})|(.{1,14}?)(?:是什么意思|是什么|的含义|怎么理解)", text)
    if concept:
        token = concept[1] or concept[2]
        key = ALIASES.get(token, token)
        if key in CONCEPTS:
            return Route("definition", key)
    for route, pattern in _PATTERNS.items():
        if re.fullmatch(pattern, text):
            return Route(route)
    # A refusal to execute must never get turned into an execution by the planner.
    if re.search(r"(?:不要|不用|禁止|不允许|别|勿|不必|不能|不想|不需要|先不|请不|donot|don't)(?:再|帮我|直接)?(?:执行|跑|运行|调用|验证|判题|提交|检索|run|execute)", text):
        return Route("hint" if re.search(r"提示|思路|线索", text) else "clarify")
    return Route("agent")


def _hint(task, context):
    from tutor.workbench_coach import QUESTIONS

    tier = (context.get("guidance") or {}).get("recommended_context_use")
    if tier == "foundation":
        return "先圈出题目要输出的列，再手算一条应该保留的记录。最后只检查决定它去留的条件。", QUESTIONS["expected_rows"]
    if tier == "transfer":
        return "先构造一条能区分两种写法的记录，再预测输出。", QUESTIONS["transfer"]
    tags = set(task.get("concepts", [])) | {task.get("topic")}
    key = ("predict_null" if "null" in tags else "predict_unmatched" if "join" in tags else
           "predict_duplicates" if tags & {"distinct", "aggregate", "set_ops"} else "expected_rows")
    return "先固定一小组输入，手算结果再和样例对照。一次只调整一个条件。", QUESTIONS[key]


async def direct_reply(route, task, context, *, tool, publish):
    """Return one evidence-bound response with at most one tool and no model calls."""
    from tutor.workbench_coach import QUESTIONS, TOOL_VERSION, _observation, _summary, _unsafe_text

    if route.kind == "agent":
        raise ValueError("A planner task has no direct response.")
    started = monotonic()
    await publish({"type": "routed", "data": {"route": route.kind}})
    evidence, citations = [], []
    result = {"kind": "coach", "mode": "routed", "learning_context": context,
              "evidence": evidence, "citations": citations}
    reason = route.kind
    tool_ms = 0.0
    if route.kind == "clarify":
        text, question = "还没有执行查询。可以先指定语法、样例、判题或一个课程概念。", QUESTIONS["goal"]
    elif route.kind == "hint":
        text, question = _hint(task, context)
    else:
        if route.kind == "definition":
            query, topic, card_id = CONCEPTS[route.concept]
            name, args = "search_course", {"query": query, "topic": topic}
        elif route.kind == "inspect":
            name, args = "inspect_student_sql", {}
        elif route.kind == "run":
            name, args = "run_student_sql", {"scenario": "sample", "seed": 0}
        elif route.kind in ("check", "revision"):
            name, args = "check_student_sql", {"scenarios": list(SCENARIOS), "seed": 0}
        else:
            raise ValueError("Unknown request type.")
        await publish({"type": "tool_started", "tool": name})
        t = monotonic()
        try:
            async with asyncio.timeout(12):
                data = _observation(name, await tool(name, args), "e1")
        except (TimeoutError, ValueError, RuntimeError) as error:
            # A tool failure must not turn into a learner error or a provider retry.
            reason = "tool_timeout" if isinstance(error, TimeoutError) else "tool_error"
            text, question = "工具没有返回可用证据，暂不判断这次作答。可以稍后重试。", None
            result["mode"] = "evidence_only"
        else:
            entry = {"id": "e1", "tool": name, "args": args, "data": data}
            evidence.append(entry)
            if route.kind == "definition":
                card = next((c for c in data["cards"] if c["id"] == card_id), None)
                # Some lessons end with a worked SQL block. Quote only a
                # contiguous prose prefix, and still apply the text guard.
                excerpt = card["text"].split("```", 1)[0].strip() if card else ""
                if card and excerpt and not _unsafe_text(excerpt):
                    text, question = excerpt, QUESTIONS["explain_rule"]
                    citations.append({"id": card["citation_id"], "title": card["title"], "url": card["url"], "text": text})
                else:
                    text, question, reason = "没有找到直接对应的课程依据。", QUESTIONS["goal"], "no_source"
            else:
                text = _summary(entry)
                question = QUESTIONS["trace_counterexample"] if data.get("counterexample") else None
                if route.kind == "run":
                    result["query"] = data
                elif route.kind in ("check", "revision"):
                    result["check"] = data
        tool_ms = round((monotonic()-t)*1000, 3)
        await publish({"type": "tool_completed" if evidence else "tool_failed", "tool": name, "elapsed_ms": tool_ms})
    tier = (context.get("guidance") or {}).get("recommended_context_use") if route.kind == "hint" else None
    metrics = {"route": route.kind, "finish_reason": reason, "workflow_version": VERSION, "tool_version": TOOL_VERSION,
               "model": None, "model_calls": 0, "tool_calls": int(route.kind not in ("hint", "clarify")),
               "tool_latency_ms": tool_ms, "model_latency_ms": 0, "elapsed_ms": round((monotonic()-started)*1000, 3),
               "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}, "cost": None,
               "context_use": tier or "none", "epikt_guidance_applied": bool(tier and context["guidance"].get("source") == "epikt")}
    return {**result, "text": text, "question": question, "metrics": metrics}
