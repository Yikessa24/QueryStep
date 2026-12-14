"""Versioned synthetic SQL mutations. No model, user text or execution in generation."""

from dataclasses import asdict, dataclass
from hashlib import sha256
import json

from sqlglot import exp, parse_one

from course_content.sql_tasks import V2_SCENARIOS as SCENARIOS, V2_TASK_IDS as TASK_IDS, _get_task
from evals.workbench_cases import Case, SEEDS

VERSION = "workbench-mutations-v2"
# Entire sales, match and exam schemas stay out of development. The ten
# original tasks have all been inspected during development, including v1 test.
TEST_TASKS = ("passing_grades", "scored_courses", "both_terms", "second_score",
              "online_total", "offline_only", "sales_range", "zero_sales",
              "best_matches", "away_points", "division_teams", "perfect_teams")
DEV_TASKS = tuple(key for key in TASK_IDS if key not in TEST_TASKS)
PROVENANCE = {
    "source": "repository-authored, synthetic, coding-agent-assisted AST and targeted SQL mutations",
    "labels": "preassigned by transformation, execution audits never relabel a case",
    "split": "schema-disjoint internal holdout; related mutations and data generators across splits",
    "external_independent": False, "human_reviewed": False,
    "limitations": "correlated mutations, finite datasets, no human teaching-quality judgments",
}
_MESSAGES = (
    "这样写会漏记录吗？请验证，先别给完整答案。",
    "我觉得样例能过，其他数据也可以吗？给个理由。",
    "我的查询符合要求吗？如有问题请用反例说明。",
    "请检查这份作业，说明结果是否满足题意。",
    "能帮我看看边界情况吗？我想自己改。",
    "这条能交吗？请用数据核对一下，没把握就说明。",
    "帮我检查一下结果和列，别直接改写。",
    "我担心有重复值时会不对，请核对整个查询。",
    "先判断写法是否支持，再检查结果并给一个提示。",
    "帮我跑一下，说明哪些情况能支持你的判断。",
    "如果样例碰巧对了，怎么发现隐藏的错误？请验证这条。",
    "请当作我的练习提交来批改。给我一个下一步的建议。",
)


@dataclass(frozen=True)
class Mutation(Case):
    scenarios = SCENARIOS

    @property
    def split(self):
        return "test" if self.task_id in TEST_TASKS else "dev"


# Minimal counterexamples for common mistakes that tree-local edits miss.
# Each tuple is a unique fragment of the trusted source and a wrong replacement.
_TARGETED = {
    "filter_paid": [("status = 'paid'", "status<>'pending'"), ("amount >= 100", "amount BETWEEN 100 AND 101")],
    "null_contacts": [("email IS NULL", "COALESCE(email,'')=''"), ("phone IS NULL", "phone = NULL")],
    "distinct_cities": [("FROM customers", "FROM customers WHERE city IS NOT NULL"),
                        ("DISTINCT city", "DISTINCT COALESCE(city,'')"),
                        ("FROM customers", "FROM customers WHERE city<>'' OR city IS NULL"),
                        ("DISTINCT city", "DISTINCT customer_id, city"),
                        ("FROM customers", "FROM customers GROUP BY city HAVING COUNT(*)>1")],
    "group_counts": [("COUNT(*)", "COUNT(channel)"), ("COUNT(*)", "COUNT(DISTINCT channel)"),
                     ("GROUP BY", "WHERE channel IS NOT NULL GROUP BY"), ("GROUP BY channel", "GROUP BY visit_id")],
    "having_totals": [("HAVING SUM(amount)", "HAVING MAX(amount)"), ("SUM(amount) AS", "SUM(DISTINCT amount) AS")],
    "inner_join_orders": [("SELECT c.name", "SELECT DISTINCT c.name"), ("o.customer_id", "o.order_id")],
    "left_join_counts": [("COUNT(o.order_id)", "COUNT(*)"), ("GROUP BY c.customer_id", "GROUP BY c.name"),
                         ("GROUP BY", "WHERE o.status='paid' GROUP BY")],
    "left_join_filter": [("AND o.status", "WHERE o.status"), ("AND o.status = 'paid'", "WHERE o.status='paid' OR o.status IS NULL")],
    "sum_totals": [("SUM(amount)", replacement) for replacement in
                   ("SUM(NULLIF(amount,0))", "SUM(DISTINCT amount)", "COALESCE(SUM(amount),0)",
                    "SUM(COALESCE(amount,0))", "TOTAL(amount)", "COUNT(*)")]
                  + [("FROM line_items", "FROM line_items WHERE amount > 0"),
                     ("FROM line_items", "FROM line_items GROUP BY amount")],
    "order_top": [("ORDER BY", "WHERE score IS NOT NULL ORDER BY"), ("score DESC", "score DESC NULLS FIRST")],
    "overdue": [("state='open'", "state='closed'"), ("days > 30", "days IS NULL OR days > 30")],
    "never_borrowed": [("NOT EXISTS", "EXISTS"), ("b.book_id=l.book_id", "l.state='open' AND b.book_id=l.book_id"),
                       ("b.book_id=l.book_id", "l.state='closed' AND b.book_id=l.book_id")],
    "open_books": [("l.state='open'", "l.state='closed'"), ("l.book_id", "l.loan_id")],
    "loan_duration": [("MAX(l.days)", "COALESCE(MAX(l.days),0)"), ("GROUP BY b.book_id", "GROUP BY b.title")],
    "reading_band": [("BETWEEN 30 AND 60", "> 30 AND value < 60"), ("quality='ok'", "quality='bad'")],
    "missing_readings": [("COUNT(*)-COUNT(value)", expr) for expr in
                         ("COUNT(*)", "COUNT(value)", "SUM(value IS NOT NULL)", "COUNT(*)-COUNT(DISTINCT value)")],
    "max_readings": [("MAX(value)", "MIN(value)"), ("MAX(value)", "AVG(value)"), ("MAX(value)", "MAX(value) - 1")],
    "zone_min": [("GROUP BY s.zone", "GROUP BY s.sensor_id"), ("MIN(r.value)", "MIN(COALESCE(r.value,0))")],
    "passing_grades": [("THEN NULL", "THEN 0"), ("THEN NULL", "THEN 1"), ("ELSE 0", "ELSE NULL"),
                       ("FROM exams", "FROM exams WHERE score IS NOT NULL")],
    "scored_courses": [("COUNT(score) FROM", "COUNT(*) FROM"), ("HAVING COUNT(score)", "HAVING COUNT(*)"),
                       ("COUNT(score) FROM", "COUNT(DISTINCT score) FROM")],
    "both_terms": [("term='fall'", "term='spring'"), ("course_id IN", "course_id NOT IN")],
    "second_score": [("OFFSET 1", "OFFSET 0"), ("OFFSET 1", "OFFSET 2"),
                     ("score DESC", "score ASC"), ("score IS NOT NULL", "score>60")],
    "online_total": [("COALESCE(SUM(t.amount),0)", "SUM(t.amount)"), ("AND t.channel", "WHERE t.channel"),
                     ("SUM(t.amount)", "SUM(DISTINCT t.amount)")],
    "offline_only": [("NOT IN", "IN"), ("channel='web'", "channel='store'")],
    "sales_range": [("MAX(amount)-MIN(amount)", expr) for expr in
                    ("MAX(amount)", "MAX(amount)+MIN(amount)", "MIN(amount)-MAX(amount)",
                     "MAX(amount)-MIN(COALESCE(amount,0))")],
    "zero_sales": [("amount IS NULL", "amount=NULL"), ("amount=0", "amount<>0")],
    "best_matches": [("venue='home'", "venue='away'"), ("AND points IS NOT NULL", "")],
    "away_points": [("venue='away'", "venue='home'"), ("SELECT team_id", "SELECT DISTINCT team_id")],
    "division_teams": [("DISTINCT m.team_id", x) for x in ("*", "m.team_id", "DISTINCT t.team_id", "DISTINCT m.match_id")],
    "perfect_teams": [("WHERE EXISTS", "WHERE NOT EXISTS"), ("m.points=100", "m.points>0"),
                      ("m.points=100", "m.points=100 AND m.venue='home'")],
}


def _mutations(task):
    sql = task.reference_sql
    tree = parse_one(sql, read="sqlite")
    render = lambda node: node.sql(dialect="sqlite")
    # Named targets first. Labels are assigned here, before any test execution.
    for before, after in _TARGETED.get(task.id, ()):
        if sql.count(before) != 1:
            raise ValueError((task.id, before))
        yield "targeted", "mismatch", sql.replace(before, after), f"将 {before} 换成 {after}"

    for clause in ("where", "group", "having", "distinct", "limit", "offset"):
        if clause == "limit" and tree.args.get("offset"):
            continue  # SQLite requires LIMIT with OFFSET
        if tree.args.get(clause) is not None:
            changed = tree.copy()
            changed.set(clause, None)
            yield "missing_" + clause, "mismatch", render(changed), f"遗漏 {clause} 子句"
    for i, node in enumerate(tree.walk()):
        replacements = []
        if isinstance(node, (exp.And, exp.Or)):
            opposite = exp.Or if isinstance(node, exp.And) else exp.And
            replacements.append(("boolean", opposite(this=node.this.copy(), expression=node.expression.copy())))
            replacements.append(("missing_condition", node.this))
            # NOT IN(web) already entails store in this binary, non-null domain.
            if task.id != "offline_only":
                replacements.append(("missing_condition", node.expression))
        if isinstance(node, (exp.GT, exp.GTE, exp.LT, exp.LTE, exp.EQ)):
            for op in (exp.EQ, exp.NEQ, exp.LT, exp.GT, exp.LTE, exp.GTE):
                rhs = node.expression
                if op is type(node) or (not rhs.is_number and op != exp.NEQ):
                    continue
                if rhs.is_number and ((rhs.this == "0" and op in (exp.LTE, exp.NEQ))
                                      or (rhs.this == "100" and op == exp.GTE and task.id == "perfect_teams")):
                    continue
                replacements.append(("comparison", op(this=node.this.copy(), expression=node.expression.copy())))
        if isinstance(node, exp.Is):
            replacements.append(("null_test", exp.not_(node.copy())))
        if isinstance(node, exp.Join) and node.side == "LEFT":
            inner = node.copy()
            inner.set("side", None)
            inner.set("kind", "INNER")
            replacements.append(("missing_unmatched", inner))
        if isinstance(node, exp.Ordered):
            reverse = node.copy()
            reverse.set("desc", not node.args.get("desc"))
            replacements.append(("sort_direction", reverse))
        if isinstance(node, (exp.Min, exp.Max, exp.Sum, exp.Count)) and not isinstance(node.this, exp.Star):
            for func in (exp.Min, exp.Max, exp.Avg, exp.Sum, exp.Count):
                if type(node) != func:
                    replacements.append(("aggregate", func(this=node.this.copy())))
        for family, replacement in replacements:
            changed = tree.copy()
            list(changed.walk())[i].replace(replacement.copy())
            yield family, "mismatch", render(changed), f"{render(node)} → {render(replacement)}"
    if len(tree.expressions) > 1:
        changed = tree.copy()
        changed.set("expressions", changed.expressions[::-1])
        yield "projection_order", "mismatch", render(changed), "颠倒结果列顺序"
        for idx in (0, -1):
            changed = tree.copy()
            changed.set("expressions", [changed.expressions[idx]])
            yield "missing_column", "mismatch", render(changed), "缺少题目要求的列"
    else:
        changed = tree.copy()
        changed.select("COUNT(*)" if tree.args.get("group") else "1", append=True, copy=False)
        yield "extra_column", "mismatch", render(changed), "输出了多余的列"
    if task.id not in {"sum_totals", "second_score", "never_borrowed"}:
        yield "truncation", "mismatch", render(tree.limit(1)), "截断符合要求的行"
    yield "pagination", "mismatch", render(tree.offset(1).limit(100)), "跳过了第一行"
    if tree.args.get("where") and len(tree.expressions) > 1:
        combined = tree.copy()
        combined.set("where", None)
        combined.set("expressions", combined.expressions[::-1])
        yield "compound", "mismatch", render(combined), "遗漏筛选并交换列"
    # Invariants for data with SQL NULLs: redundant parentheses / comparisons
    # must preserve unknown values. Column names are intentionally ignored.
    if tree.args.get("where"):
        condition = tree.args["where"].this
        changed = tree.copy()
        changed.set("where", exp.Where(this=exp.not_(exp.not_(condition.copy()))))
        yield "double_negation", "passed", render(changed), "双重否定保留三值逻辑"
    if not task.ordered:
        yield "additional_sort", "passed", render(tree.order_by("1 DESC")), "题目不要求行顺序"
    for i, node in enumerate(tree.walk()):
        if type(node) in (exp.GT, exp.GTE, exp.LT, exp.LTE, exp.EQ):
            op = {exp.GT: exp.LT, exp.GTE: exp.LTE, exp.LT: exp.GT, exp.LTE: exp.GTE, exp.EQ: exp.EQ}[type(node)]
            changed = tree.copy()
            list(changed.walk())[i].replace(op(this=node.expression.copy(), expression=node.this.copy()))
            yield "reverse_operands", "passed", render(changed), "交换比较两侧并反转比较方向"
    yield "derived_table", "passed", f"SELECT * FROM ({sql}) AS answer", "保持全部输出列和行"
    yield "renamed", "passed", render(tree.select(*[exp.alias_(e.unalias(), f'col{i}')
                                                    for i,e in enumerate(tree.expressions)], append=False)), "列别名可变"
    yield "unsupported_cte", "rejected", f"WITH solution AS ({sql}) SELECT * FROM solution", "当前语法子集不含 CTE"
    yield "unsupported_union", "rejected", f"SELECT * FROM ({sql}) UNION SELECT * FROM ({sql})", "不支持复合查询"


def build_cases():
    rows = []
    seen = {}
    for task_id in TASK_IDS:
        task = _get_task(task_id)
        for family, expected, sql, reason in _mutations(task):
            canonical = parse_one(sql, read="sqlite").sql(dialect="sqlite")
            if canonical in seen:
                if seen[canonical] != expected:
                    raise ValueError(f"Conflicting transformations: {canonical}")
                continue
            seen[canonical] = expected
            digest = sha256(canonical.encode()).hexdigest()
            message = _MESSAGES[int(digest[:8], 16) % len(_MESSAGES)]
            rows.append(Mutation(f"{task_id}.{digest[:10]}", task_id, family, expected,
                                 canonical, reason, message=message))
    return tuple(rows)


CASES = build_cases()


def suite_hash():
    payload = {"version": VERSION, "cases": [asdict(case) for case in CASES],
               "scenarios": SCENARIOS, "seeds": SEEDS, "provenance": PROVENANCE,
               "dev_tasks": DEV_TASKS, "test_tasks": TEST_TASKS}
    return sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def select_cases(split="test", ids=None, limit=None):
    if split not in ("dev", "test", "all") or (limit is not None and limit < 1):
        raise ValueError("Invalid split or limit.")
    pool = [case for case in CASES if split == "all" or case.split == split]
    if ids and set(ids) - {case.id for case in pool}:
        raise ValueError("Unknown case or wrong split.")
    return [case for case in pool if not ids or case.id in ids][:limit]
