"""Retrieval challenge: short student questions, compositions and hard negatives.

The two columns after a key are independent wording and examples. Combinations
share facts. Grouped analysis uses primary card families, not question count.
"""

from course_content.knowledge_index import load_lessons
from evals.extended_cases import retrieval_cases


# Topic keys come from the published syllabus, never from a search result.
PROMPTS = {
    "aggregate-values/min-null": ("MIN 遇到一组缺考记录会返回什么", "最低用时查询应跳过缺失读数吗", "同时选 MIN 和 COUNT 得到几列"),
    "aggregate-values/count-distinct": ("一人访问十次如何只计一个访客", "COUNT(DISTINCT id) 包不包括未知编号", "统计去重后的非空客户数该怎么做"),
    "conditions/and-or": ("两项条件只满足其一时 AND 会通过吗", "SQL 需要满足任意一条时选哪个运算符", "WHERE 同时限定门店和渠道用什么连接"),
    "conditions/precedence": ("先算 AND 还是 OR", "三项判断里括号会影响入选的行吗", "价格限制对两个渠道都生效时如何写括号"),
    "conditions/overlapping-or": ("两个 OR 分支都命中会返回两遍吗", "同一行同时满足两项条件是否需要去重", "一个订单两种优惠都有，OR 会让数量翻倍吗"),
    "correlated-queries/outer-key": ("子查询为什么能用外面的表别名", "想按每位作者查自己的作品，内外两层怎样关联", "漏了外层键时 EXISTS 为什么所有行都通过"),
    "correlated-queries/anti-exists": ("怎样反查没有乘客的线路", "NOT EXISTS 适合查未开课的老师吗", "我想列出没有任何成功记录的账号，子查询怎么反选"),
    "correlated-queries/filtered-membership": ("只保留参加春季考试的学生，IN 内层可以先筛学期吗", "成员子查询中的 WHERE 在哪层限定渠道", "能否先在子查询过滤状态再做 IN 判断"),
    "correlated-queries/not-in-null": ("NOT IN 的候选有一个空值就全空了", "反选时子查询里有 NULL 要先排除吗", "内层出现未知编号为什么 NOT IN 反而找不到未匹配的人"),
    "count/row-count": ("COUNT(*) 的星号如何理解", "整行数据都是空值也要计一条吗", "按流水条数计数要包括缺报项"),
    "count/column-count": ("COUNT(成绩) 会数缺考的人吗", "为什么订单号为空的那条没被 COUNT 计进去", "统计已知读数有几条应该选择哪一列"),
    "count/sum-null": ("所有交易金额都未知时合计是多少", "SUM 会自动把空表算成零吗", "混入 NULL 是让总和为空还是忽略它"),
    "distinct/whole-row": ("SELECT DISTINCT 选两列会分别去重吗", "名字相同编号不同会被合并吗", "同一客户的不同金额在 DISTINCT 后有几行"),
    "distinct/null": ("有三个城市都未知，去重后还有几个空项", "DISTINCT 会不会删光 NULL", "为什么空值不相等但 DISTINCT 把它们合到一起"),
    "grouping/group-count": ("每个门店一共几笔交易怎么统计", "GROUP BY 后的计数单位是什么", "班级里的记录数应该在哪个阶段数"),
    "grouping/filter-order": ("先过滤无效记录再统计达标组用 WHERE 还是 HAVING", "行级筛选与分组筛选谁先执行", "把 WHERE 挪到分组之后结果能一样吗"),
    "grouping/output-groups": ("GROUP BY 后只剩三行正常吗", "如何根据不同分组键个数推断输出行数", "按年级分组最终一人一行还是一年级一行"),
    "having/filter-groups": ("怎么只保留总销量达标的分组", "筛选每组的汇总结果应该用哪一个子句", "HAVING 会直接删掉源表的一行吗"),
    "having/strict-inclusive": ("三条也算达标时 HAVING 怎么比较", "HAVING 大于二和至少二有什么区别", "为什么等于门槛的分组不见了"),
    "join-types/cartesian": ("漏写连接条件导致两张表行数相乘", "逗号连接为什么像全排列", "CROSS JOIN 两张非空表会输出多少条"),
    "join-types/inner-matches": ("内连接会保留没有配对的左行吗", "一个客户对应三份合同，INNER JOIN 会有几条", "双方都满足关联条件才输出要怎么连表"),
    "join-types/natural-names": ("NATURAL JOIN 怎么知道按哪列匹配", "自然连接的两张表多了同名字段会怎样", "为什么自然连接没有手写 ON 也能运行"),
    "join-types/qualified-columns": ("两张表都有 id 时怎么避免歧义", "连接结果里如何指定右边的同名列", "ambiguous column name 是不是要补表别名"),
    "left-join/preserves-left": ("没有班次的线路如何仍显示一行", "LEFT JOIN 没有匹配时右边显示什么", "为什么左连接保留了无订单客户"),
    "left-join/match-condition": ("ON 子句决定了哪两行可以配对吗", "连接时加上付款状态会影响哪些匹配", "为什么关联字段一致仍没有匹配记录"),
    "null/unknown": ("NULL 是否等同于空白字符串", "数据库里没填和填零有什么区别", "为什么未知成绩不能直接当作 0"),
    "null/compare": ("等号可以查找 NULL 吗", "查出未填电话的客户该用什么判断", "IS NULL 和等于空值有何差异"),
    "select-projection/columns": ("结果列的顺序由哪个子句决定", "能否先返回金额再返回编号", "选择输出的列与表定义顺序有关系吗"),
    "select-projection/rows": ("只查一列为什么还有相同的好几行", "普通投影是否会改变行数", "SELECT 城市这一列会自动去重吗"),
    "select-projection/ordered-limit": ("同分时怎么保证前三名顺序稳定", "只写 LIMIT 能取到评分最高的吗", "想从第四名开始看结果该先排序吗"),
    "select-projection/star-columns": ("SELECT 星号会展开什么内容", "新增字段后 SELECT * 的输出是否改变", "多表查询星号会把另一张表的列也带上吗"),
    "set-operations/union": ("UNION 合并名单时同名项目会出现几次", "两个班的学号求并集怎么去重", "重复结果希望在合并时只留一次"),
    "set-operations/except": ("春季有而秋季没有的课程怎么求", "EXCEPT 左右两边可以换位吗", "差集结果保留哪一侧独有的元素"),
    "set-operations/union-all": ("合并交易流水时如何保留重复记录", "UNION ALL 会不会合并两条内容相同的票据", "两个结果行数直接相加用什么集合操作"),
    "subqueries/exists": ("EXISTS 关心子查询实际返回哪一列吗", "内层返回一行但内容为 NULL 算存在吗", "如何只检查有没有相关记录"),
    "subqueries/in": ("IN 后的子查询可返回多条吗", "一个编号只要出现在候选集合里就选它怎么写", "如何用子查询的一批值做成员判断"),
    "text-case/lower-ascii": ("LOWER 适合转换英文邮箱里的大小写吗", "为什么 LOWER 没有把非英文字符都转成小写", "SQLite 中转换 ASCII 大写字母的函数是什么"),
    "where-after-join/predicate-placement": ("为什么 LEFT JOIN 加上 WHERE 后把空匹配删掉了", "付款过滤写在 ON 和 WHERE 的区别是什么", "外连接后筛选右表状态会漏哪种人"),
    "where-after-join/matching-only": ("所有人都有付款订单时为何 ON 和 WHERE 看不出差别", "两条左连接在样例上一样能说明等价吗", "要暴露连接条件位置的差异应该补哪类数据"),
    "where-filter/matching": ("WHERE 条件计算出未知值会怎样", "筛选行时哪种真假值才会被保留", "为什么 WHERE 排除了缺失分数的那条"),
    "where-filter/boundary": ("价格正好等于下限时怎么试算", "WHERE 条件从大于改成大于等于多出哪些行", "临界分数本身应当用来做边界测试吗"),
    "where-filter/literal-equality": ("文本常量比较是每行都做一次吗", "WHERE 如何只挑出 paid 状态", "等号筛选订单状态时对照的是哪两个值"),
}


def challenge_cases():
    cards = load_lessons()
    if set(PROMPTS) != set(cards):
        raise ValueError("Unreviewed change in the lesson index.")
    by_topic = {}
    for i, (card, prompts) in enumerate(PROMPTS.items()):
        topic = cards[card]["topic"]
        by_topic.setdefault(topic, []).append(card)
        for j, prompt in enumerate(prompts):
            yield {"id": f"short-{i}-{j}", "family": card, "kind": "short", "topic": topic,
                   "query": prompt+"？", "expected": [[card]]}

    # Two within/across-topic compositions per card, two phrasings per pair.
    all_cards = list(PROMPTS)
    pairs = set()
    for i, first in enumerate(all_cards):
        topic = cards[first]["topic"]
        related = by_topic[topic]
        candidates = [related[(related.index(first)+1) % len(related)], all_cards[(i+7) % len(all_cards)]]
        for second in candidates:
            pair = tuple(sorted((first, second)))
            if pair in pairs or first == second:
                continue
            pairs.add(pair)
            for j in (0, 1):
                text = PROMPTS[first][j] + "？" + ("另外，" if not j else "我还想确认，") + PROMPTS[second][2-j] + "？"
                yield {"id": f"composed-{i}-{all_cards.index(second)}-{j}", "family": first, "topic": topic,
                       "kind": "composed", "query": text, "expected": [[first], [second]]}
    for i, text in enumerate((
        "把项目日志复制到备份磁盘", "帮我部署 SQLite 管理工具", "怎么清理浏览器的缓存", "PDF 转换失败了",
        "怎么查 PostgreSQL 的连接池占用", "SQL Server 许可证续费", "我想升级数据库驱动", "查一下我的机票状态",
        "如何给数据库服务器做磁盘快照", "帮我把文档合并去重后发邮件", "给商品照片按大小排序", "能帮我校对英文拼写吗",
        "我想换实习方向，怎么写简历", "数据可视化应该选什么颜色", "我的机器还有多少可用内存", "帮我装 Python",
        "如何提升网络质量", "Excel 冻结首行怎么操作", "请给我讲一讲数据库的历史", "这个英语连词如何发音",
        "SQL 日志里哪个接口比较慢", "解释一下数据库写入的事务日志", "压缩包的密码在哪里填写", "SQLite 安装路径在哪里",
    )):
        yield {"id": f"negative-{i}", "family": f"negative-{i}", "kind": "near_negative", "topic": "select",
               "query": text+"。", "expected": []}


def all_queries():
    data = retrieval_cases("course") + list(challenge_cases())
    if len({c["id"] for c in data}) != len(data) or len({c["query"] for c in data}) != len(data):
        raise ValueError("Duplicate retrieval fixture.")
    return data
