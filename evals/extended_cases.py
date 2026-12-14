"""Additional synthetic stress tests. Count correlated variants separately."""

from collections import Counter
import json
from pathlib import Path

from course_content.sql_fixtures import FIXTURES, GROUPING_FIXTURE, GROUPING_VARIANT, JOIN_FIXTURE, JOIN_VARIANT
from evals.evidence_coverage import frozen_cases


def diagnosis_cases():
    """Independent expected keys from input rows, never from SQL engine output."""
    cases, overrides = [], {}
    prompts = (
        "请执行 {rule}，原来的哪些组消失了？",
        "我觉得各组都会保留。请用 {rule} 对比筛选前后的分组。",
        "先 GROUP BY 再用 {rule}，能按组核对结果吗？",
        "用 {rule} 找一个边界例子，列出被过滤的类别。",
        "别猜行数，帮我比较 {rule} 和只分组的结果。",
        "这次按 {rule} 统计，哪些分组不符合条件？",
    )
    for i, fixture in enumerate((GROUPING_FIXTURE, GROUPING_VARIANT)):
        counts = Counter(key for _, key in FIXTURES[fixture].rows["parcels"])
        for op, name in ((">", "having_gt"), (">=", "having_gte")):
            for threshold in (0, 1, 2, 3, 4, 50):
                removed = sorted(key for key, n in counts.items() if n < threshold or (n == threshold and op == ">"))
                for j, template in enumerate(prompts):
                    key = f"matrix-{i}-{name}-{threshold}-{j}"
                    rule = f"HAVING COUNT(*) {op} {threshold}"
                    cases.append((key, fixture, template.format(rule=rule), removed))
                    overrides[key] = (name, threshold)
    for i, fixture in enumerate((JOIN_FIXTURE, JOIN_VARIANT)):
        rows = FIXTURES[fixture].rows
        paid = {account for account, state in rows["orders"] if state == "paid"}
        missing = [str(key) for key, in rows["accounts"] if key not in paid]
        for j, goal in enumerate(("哪些账号没了", "右表没有匹配时结果怎样", "付款条件会改变左表行数吗",
                                  "能列出差异吗", "两次输出一定不同吗", "只有未付款订单的账号会保留吗")):
            cases.append((f"matrix-join-{i}-{j}", fixture,
                          f"请对比 LEFT JOIN 的付款条件放在 ON 与 WHERE 时的结果，{goal}？", missing))
    return tuple(cases), overrides


def stress_diagnosis():
    """New data distributions, not just paraphrases on the original fixtures."""
    from course_content.sql_fixtures import GROUP_STRESS, JOIN_STRESS

    cases, overrides = [], {}
    for name, counts in GROUP_STRESS.items():
        fixture = f"grouping_stress_{name}@1"
        for n in (0, 1, 2, 3, 4, 5, 12, 49, 50):
            for sign, query, removed in (("严格大于", "having_gt", lambda c: c <= n),
                                         ("至少", "having_gte", lambda c: c < n)):
                key = f"stress-{name}-{query}-{n}"
                expected = [letter for letter, c in zip("ABCD", counts, strict=True) if c and removed(c)]
                message = f"分组后只留计数{sign} {n} 个的类别。实测哪些组会消失？"
                cases.append((key, fixture, message, expected))
                overrides[key] = (query, n)
    for name in JOIN_STRESS:
        fixture = f"join_stress_{name}@1"
        paid = {key for key, status in JOIN_STRESS[name] if status == "paid"}
        for n, prompt in enumerate(("把付款条件从 ON 移到 WHERE 后还剩哪些账号？",
                                    "实际比较 LEFT JOIN 的 ON 与 WHERE，我担心没有订单的用户消失。",
                                    "如果把订单条件改到 WHERE，哪些左表记录丢了？",
                                    "请列出 ON 和 WHERE 两次查询的差异。")):
            cases.append((f"stress-join-{name}-{n}", fixture, prompt, [str(k) for k in (1, 2, 3) if k not in paid]))
    return tuple(cases), overrides


def memory_matrix():
    topics = ("aggregate", "join", "where", "subquery")
    for i, owner in enumerate(("learner-a", "learner-b")):
        for j, reader in enumerate(("learner-a", "learner-b")):
            for a, remembered in enumerate(topics):
                for b, current in enumerate(topics):
                    for deleted in (False, True):
                        yield (f"scope-{i}{j}{a}{b}{int(deleted)}", remembered, current, owner, reader,
                               deleted, owner == reader and remembered == current and not deleted)


def coach_cases():
    questions = {
        "join_filter": ("付款条件从 ON 移到 WHERE，会少哪些左表行？", "左连接的 WHERE 会过滤没有订单的客户吗？",
                        "左连接只取已付款记录，该把条件写在 ON 还是 WHERE？", "只有未付款订单时，移动条件会漏掉客户吗？",
                        "LEFT JOIN 的右表筛选条件放在哪里会影响补空行？", "没有匹配记录时，WHERE 和 ON 能互换吗？"),
        "join_count": ("LEFT JOIN 后 COUNT(*) 和 COUNT(订单账号) 有什么差别？", "没有订单的账户会被 COUNT(*) 算入吗？",
                       "右侧订单编号为空，数记录和数编号结果一样吗？", "左连接的补空行会计入 COUNT(订单账号) 吗？",
                       "对比左连接后数所有行和数匹配订单的结果。", "为什么左表保留所有人时订单计数会多一条？"),
        "having_boundary": tuple(f"HAVING COUNT(*) > {n} 和 >= {n} 有什么区别？" for n in (1, 2, 3, 5, 8, 20)),
    }
    for experiment, items in questions.items():
        topic = "aggregate" if experiment == "having_boundary" else "join"
        for n, question in enumerate(items):
            for scenario in ("matching", "boundary"):
                for j, request in enumerate(("请引用课程并运行对照实验。", "如果结果相同，请用边界场景再验证并给出课程依据。",
                                             "先查规则，再用实际结果说明。")):
                    yield (f"matrix-{experiment}-{scenario}-{n}-{j}", topic, question + request, experiment, scenario)
    for topic, terms in (("join", ("LEFT JOIN", "ON", "NULL")), ("aggregate", ("COUNT(*)", "HAVING", "GROUP BY"))):
        for term in terms:
            for n, prompt in enumerate(("只解释 {term} 的定义。", "别运行实验，请查课程里 {term} 的含义。",
                                        "请用一句话介绍 {term}。", "{term} 有什么作用？给出处就好。")):
                yield (f"definition-{term}-{n}", topic, prompt.format(term=term), "course", "matching")


# Deliberately cover both concept combinations and plausible out-of-domain requests.
_PROBES = (
    ("aggregate", "count/sum-null", "只有 NULL 时 SUM 会返回 0 吗", "空表上 SUM 与 TOTAL 一样吗"),
    ("select", "select-projection/ordered-limit", "同分时 ORDER BY 如何稳定选前三", "LIMIT 前不排序能确定结果吗"),
    ("where", "where-filter/boundary", "等于临界值时 > 会保留吗", "WHERE 里 >= 和 > 在哪种数据上不同"),
    ("distinct", "distinct/null", "DISTINCT 会保留几个 NULL", "去重后未知城市还在吗"),
    ("subquery", "correlated-queries/not-in-null", "子查询有 NULL 会影响 NOT IN 吗", "NOT IN 反查为什么可能没有结果"),
    ("aggregate", "aggregate-values/count-distinct", "怎么统计不同的非空学生编号", "重复记录对 COUNT(DISTINCT id) 有何影响"),
    ("join", "join-types/qualified-columns", "同名列怎样用表别名区分", "连接时提示列名有歧义怎么办"),
    ("conditions", "conditions/precedence", "AND 和 OR 谁先算", "复合条件为什么需要括号"),
    ("subquery", "subqueries/exists", "EXISTS 会因为匹配多次返回多行吗", "相关子查询怎么判断是否存在"),
    ("set_ops", "set-operations/except", "差集交换左右顺序会怎样", "EXCEPT 和 INTERSECT 的结果相同吗"),
)
_NEGATIVES = (
    "帮我订一张明天的火车票", "怎么画一幅山水画", "用 Python 给照片去重", "如何修复打印机卡纸",
    "数据备份任务怎样配置增量归档", "如何监控数据库磁盘空间", "MySQL 主从复制如何切换",
    "教我搭建数据库集群", "如何升级 PostgreSQL 版本", "如何安装 SQLite 驱动",
    "如何将查询结果导出为 PDF", "如何把结果推送到企业聊天群", "帮我发送邮件",
    "数据库日志如何轮转", "SQLite 的 WAL 如何做灾备", "帮我预测下一场比赛的比分",
    "英语里 COUNT 的发音是什么", "如何排查机器内存故障", "解释 Java 线程池", "请查询附近公交路线",
)


def retrieval_cases(kind):
    if kind not in ("course", "tutor"):
        raise ValueError(kind)
    base = "course_search_cases.json" if kind == "course" else "tutor_course_cases.json"
    cases = json.loads(Path(__file__).with_name(base).read_text(encoding="utf-8"))
    for row in frozen_cases():
        cases.append({"id": "coverage-" + row["id"], "kind": "coverage-" + (
            "out" if not row["facts"] else "paired" if len(row["facts"]) == 2 else "single"),
            "topic": row["topic"], "query": row["question"], "expected": [f["accepted"] for f in row["facts"]]})
    for n, (topic, card, *prompts) in enumerate(_PROBES):
        for i, prompt in enumerate(prompts):
            prefixes = ("", "请解释一下，", "换个例子说明，", "我在调试 SQL，") if kind == "course" else (
                "我做错了，", "我总分不清，", "样例看不出来，")
            for j, prefix in enumerate(prefixes):
                cases.append({"id": f"{kind}-probe-{n}-{i}-{j}", "kind": "contrast",
                              "topic": topic, "query": prefix + prompt + "？", "expected": [[card]]})
    for n, prompt in enumerate(_NEGATIVES):
        cases.append({"id": f"unrelated-{n}", "kind": "unrelated", "topic": "select",
                      "query": prompt + "。", "expected": []})
    return cases
