"""Versioned, schema-disjoint internal fixtures for the V3 workbench.

The manifest is built without executing SQL. Broad mutations, independent
regression examples and metamorphic controls are deliberately distinguished.
"""

from dataclasses import asdict, dataclass
from hashlib import sha256
import json

from sqlglot import exp, parse_one

from course_content.advanced import BUILD, DEPOT, EXPO, GRAPH, POWER, RUN, STAGE
from course_content.sql_tasks import SCENARIOS, TASK_IDS, V2_TASK_IDS, _get_task
from evals.workbench_cases import Case, SEEDS
from evals.workbench_v2 import _MESSAGES, _mutations

VERSION = "workbench-mutations-v3"
PROVENANCE = {
    "source": "Repository-authored synthetic SQLite tasks and transformations with coding assistant support",
    "split": "Disjoint table families, shared mutation grammar. Previously inspected V1/V2 tasks are development.",
    "external_independent": False, "human_reviewed": False,
    "labels": "Declared by transformation before execution; no inferred or automatically repaired labels.",
    "limitations": "Internal regression suite; cannot estimate prevalence in real submissions or prove equivalence.",
}


def _split(task):
    if task.tables in (GRAPH, POWER):
        return "challenge"
    if task.tables in (RUN[0], BUILD[0], EXPO):
        return "test"
    if task.tables in (DEPOT[0], STAGE[0]):
        return "validation"
    return "dev"


SPLITS = ("dev", "validation", "test", "challenge")
TASK_SPLITS = {group: tuple(k for k in TASK_IDS if _split(_get_task(k)) == group) for group in SPLITS}
DEV_TASKS, VALIDATION_TASKS, TEST_TASKS, CHALLENGE_TASKS = TASK_SPLITS.values()


@dataclass(frozen=True)
class Program(Case):
    scenarios = SCENARIOS
    suite = "v3"

    @property
    def split(self):
        return _split(_get_task(self.task_id))


# Outside the old mutation set: cases motivated by concrete design-review failures.
_REGRESSIONS = {
    "order_top": [
        ("mismatch", "SELECT product_id,name,score FROM products ORDER BY COALESCE(score,0) DESC,product_id LIMIT 3",
         "同分顺序把 NULL 排在真实零分之前"),
        ("passed", "SELECT product_id,name,score FROM products ORDER BY score IS NULL,score DESC,product_id LIMIT 3",
         "显式把 NULL 放到末尾"),
    ],
    "both_terms": [
        ("requirement_mismatch", "SELECT course_id FROM exams GROUP BY course_id HAVING COUNT(DISTINCT term)=2",
         "结果一致但缺少指定子查询"),
        ("passed", "SELECT DISTINCT e.course_id FROM exams e WHERE term='fall' AND EXISTS "
         "(SELECT 1 FROM exams f WHERE f.course_id=e.course_id AND f.term='spring')", "相关子查询改写"),
    ],
    "offline_only": [
        ("requirement_mismatch", "SELECT shop_id FROM sales GROUP BY shop_id HAVING MAX(channel)='store'",
         "只有两种渠道，使用分组排除了线上销售，却未使用子查询"),
    ],
    "unused_capacity": [
        ("requirement_mismatch", "SELECT r.route_id,capacity FROM routes r LEFT JOIN trips t "
         "ON t.route_id=r.route_id WHERE trip_id IS NULL", "外连接反查不符合子查询约束"),
    ],
    "zero_moves": [
        ("requirement_mismatch", "SELECT bin_id,(SELECT COUNT(*) FROM moves m WHERE m.bin_id=b.bin_id AND qty=0) FROM bins b",
         "标量子查询未使用指定 LEFT JOIN"),
    ],
    "missing_play": [
        ("requirement_mismatch", "SELECT hall_id FROM shows WHERE genre='play' AND sold IS NULL GROUP BY hall_id",
         "分组去重但未使用 DISTINCT"),
    ],
    "free_rooms": [
        ("mismatch", "SELECT room_id,floor_no FROM rooms WHERE room_id NOT IN (SELECT room_id FROM works)",
         "未分配展厅导致 NOT IN 遇到未知值"),
        ("requirement_mismatch", "SELECT r.room_id,r.floor_no FROM rooms r LEFT JOIN works w "
         "ON w.room_id=r.room_id WHERE work_id IS NULL", "反连接未使用指定的子查询"),
    ],
    "sinks": [
        ("requirement_mismatch", "SELECT DISTINCT station_id FROM stations s JOIN links a ON a.dst=s.station_id "
         "LEFT JOIN links b ON s.station_id=b.src WHERE b.src IS NULL", "反连接未使用指定的子查询"),
    ],
    "meter_missing": [
        ("mismatch", "SELECT sample_id,site FROM meters WHERE supply IS NULL OR demand IS NULL",
         "未排除两项同时未知的记录"),
    ],
}


# Explicit semantic review BEFORE freezing V3. The initial draft's blanket
# "all operator edits change meaning" assumption fails on closed domains.
_EQUIVALENT = {
    "crop_totals.623869c4ee26": "season 只有两个非空取值，至少两种即恰好两种",
    "race_goal.5e8d752cc968": "surface 只有两类，计数不可能超过二",
    "dry_only.0657998b993c": "非空组中 0/1 标记的最大值为零与总和为零等价",
    "dry_only.72a04f4e0c7f": "非空组中 0/1 标记的均值为零与总和为零等价",
    "over_limit.c54558874b86": "所有超限入库和出库均入选，仅等于上限时需判断方向",
    "slow_main.6a389ad18396": "dev 耗时不可能超过含自身的 dev 最大值，分支条件冗余",
    "cheapest.68939f9ed769": "已形成的组至少一行，组大小不等于一即大于一",
}


def _v3_variants(task):
    for expected, sql, reason in _REGRESSIONS.get(task.id, ()):
        yield "regression", expected, sql, reason
    tree = parse_one(task.reference_sql, read="sqlite")
    yield "reference_control", "passed", task.reference_sql, "标准答案的正对照"
    for family, expected, sql, reason in _mutations(task):
        # HAVING without GROUP BY or any projected aggregate is a SQLite
        # execution error. These two are kept in the nonstandard suite.
        if task.id in {"dry_only", "race_goal"} and family == "missing_group":
            continue
        if task.forbidden_features and family == "derived_table":
            expected = "requirement_mismatch"
            reason = "引入了禁止使用的子查询"
        yield family, expected, sql, reason
    # Extra projections, row-count vs detail and missing NULL checks catch
    # classes of error not generated by replacing one comparison operator.
    def render(node):
        return node.sql(dialect="sqlite")

    yield "debug_column", "mismatch", render(tree.select("0 AS debug_flag")), "保留调试列，列数不合要求"
    if len(tree.expressions) >= 2:
        yield "count_instead", "mismatch", f"SELECT COUNT(*) FROM ({task.reference_sql}) result", "只统计行数，缺少明细"
    if tree.args.get("where"):
        condition = tree.args["where"].this
        out = tree.copy()
        out.set("where", exp.Where(this=exp.not_(condition.copy())))
        yield "negated_where", "mismatch", render(out), "反转整段筛选逻辑"
    # Semantics-preserving, generated independently of the reference rows.
    for i, node in enumerate(tree.walk()):
        copy = tree.copy()
        if isinstance(node, (exp.Or, exp.And)):
            list(copy.walk())[i].replace(type(node)(this=node.expression.copy(), expression=node.this.copy()))
            yield "boolean_commute", "passed", render(copy), "交换同一逻辑运算的两侧"
        elif isinstance(node, exp.Count) and isinstance(node.this, exp.Star):
            list(copy.walk())[i].set("this", exp.Literal.number(1))
            yield "count_constant", "passed", render(copy), "以非空常量统计行数"
        elif isinstance(node, (exp.Sub, exp.Add, exp.Mul, exp.Div)):
            replacement = {exp.Add: exp.Sub, exp.Sub: exp.Add, exp.Mul: exp.Add, exp.Div: exp.Mul}[type(node)]
            list(copy.walk())[i].replace(replacement(this=node.this.copy(), expression=node.expression.copy()))
            yield "arithmetic", "mismatch", render(copy), "算术运算符误用"
        elif isinstance(node, exp.Is) and isinstance(node.expression, exp.Null):
            list(copy.walk())[i].replace(exp.EQ(this=node.this.copy(), expression=exp.Null()))
            yield "equals_null", "mismatch", render(copy), "用普通等号比较 NULL"
    if task.id not in V2_TASK_IDS:
        yield "unsupported_window", "rejected", render(tree.select("ROW_NUMBER() OVER ()")), "窗口函数超出当前支持范围"


def build_cases():
    rows, seen = [], {}
    for task_id in TASK_IDS:
        task = _get_task(task_id)
        for family, expected, sql, reason in _v3_variants(task):
            canonical = parse_one(sql, read="sqlite").sql(dialect="sqlite")
            key = sha256(canonical.encode()).hexdigest()
            identifier = f"{task_id}.{key[:12]}"
            if identifier in _EQUIVALENT:
                family, expected, reason = "domain_equivalence", "passed", _EQUIVALENT[identifier]
            if canonical in seen:
                if seen[canonical][1] != expected:
                    raise ValueError(f"Conflicting transformations: {canonical}")
                continue
            seen[canonical] = (task_id, expected)
            message = _MESSAGES[int(key[:8], 16) % len(_MESSAGES)]
            rows.append(Program(identifier, task_id, family, expected, canonical,
                                reason, message=message))
    return tuple(rows)


CASES = build_cases()


def suite_hash():
    payload = {"version": VERSION, "cases": [asdict(c) for c in CASES], "splits": TASK_SPLITS,
               "provenance": PROVENANCE, "seeds": SEEDS, "scenarios": SCENARIOS}
    return sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def select_cases(split="test", ids=None, limit=None):
    if split not in (*SPLITS, "all") or (limit is not None and limit < 1):
        raise ValueError("Invalid split or limit.")
    pool = [c for c in CASES if split == "all" or c.split == split]
    if ids and set(ids) - {case.id for case in pool}:
        raise ValueError("Unknown case or wrong split.")
    return [case for case in pool if not ids or case.id in ids][:limit]
