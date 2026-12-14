"""Five compact relational datasets for the second workbench curriculum."""

from course_content.sql_schema import Table, Task


def _pair(parent, key, label, child, pk, kind, value):
    return (
        Table(parent, ((key, "INTEGER"), (label, "TEXT")),
              f"PRIMARY KEY ({key}), CHECK ({label} IS NOT NULL)"),
        Table(child, ((pk, "INTEGER"), (key, "INTEGER"), (kind, "TEXT"), (value, "INTEGER")),
              f"PRIMARY KEY ({pk}), FOREIGN KEY ({key}) REFERENCES {parent}({key}), "
              f"CHECK ({key} IS NOT NULL AND {kind} IS NOT NULL), CHECK ({value} BETWEEN 0 AND 100)"),
    )


BOOKS = _pair("books", "book_id", "title", "loans", "loan_id", "state", "days")
SENSORS = _pair("sensors", "sensor_id", "zone", "readings", "reading_id", "quality", "value")
CLASSES = _pair("courses", "course_id", "subject", "exams", "exam_id", "term", "score")
SHOPS = _pair("shops", "shop_id", "city", "sales", "sale_id", "channel", "amount")
TEAMS = _pair("teams", "team_id", "division", "matches", "match_id", "venue", "points")

# Duplicate labels, multiple events per entity, a missing parent match and
# mixed/one-sided categories are intentional. Labels need not identify rows.
_VALUES = {
    BOOKS: (("夜航", "远山", "日落", "回声"), ("open", "closed")),
    SENSORS: (("北区", "东区", "南区", "西区"), ("ok", "bad")),
    CLASSES: (("数学", "音乐", "历史", "英语"), ("spring", "fall")),
    SHOPS: (("杭州", "上海", "成都", "北京"), ("web", "store")),
    TEAMS: (("甲组", "乙组", "丙组", "丁组"), ("home", "away")),
}


def _task(pair, key, title, topic, concepts, prompt, starter, sql, *, ordered=False, required=()):
    parent, child = pair
    pk, label = (c[0] for c in parent.columns)
    event, _, kind, value = (c[0] for c in child.columns)
    rules = (f" {parent.name}.{pk} 与 {child.name}.{event} 分别为主键，{child.name}.{pk} 为非空外键。"
             f"{label} 非空且可重复，{kind} 只取 {' 或 '.join(_VALUES[pair][1])}，"
             f"{value} 为 0 到 100 的整数或 NULL。")
    if not ordered:
        rules += "不要求行顺序。"
    return Task(key, title, topic, tuple(concepts.split()), prompt + rules, starter, pair, sql, ordered, required)


EXTRA_TASKS = (
    _task(BOOKS, "overdue", "查询逾期未还的借阅", "conditions", "where conditions null",
          "列出仍在借阅（open）且天数严格超过 30 的记录，输出 loan_id、days。未知天数不算逾期。",
          "SELECT loan_id, days FROM loans WHERE /* 条件 */;",
          "SELECT loan_id, days FROM loans WHERE state='open' AND days > 30"),
    _task(BOOKS, "never_borrowed", "找出无人借过的书", "subquery", "subquery exists",
          "列出从未有借阅记录的书，输出 book_id、title。已归还的记录也算借阅。",
          "SELECT book_id, title FROM books b WHERE /* 子查询 */;",
          "SELECT book_id, title FROM books b WHERE NOT EXISTS "
          "(SELECT 1 FROM loans l WHERE b.book_id=l.book_id)"),
    _task(BOOKS, "open_books", "去重列出在借书名", "distinct", "distinct join where",
          "仅输出存在 open 借阅记录的 title。同名书只列出一次。",
          "SELECT /* 书名 */ FROM books b JOIN loans l ON /* 关联条件 */;",
          "SELECT DISTINCT b.title FROM books b JOIN loans l ON b.book_id=l.book_id WHERE l.state='open'"),
    _task(BOOKS, "loan_duration", "各书最长借阅天数", "join", "join aggregate null",
          "每本书输出 book_id、最长已知借阅天数。没有记录或全部未知时返回 NULL。",
          "SELECT b.book_id, /* 聚合 */ FROM books b LEFT JOIN loans l ON /* 条件 */ GROUP BY b.book_id;",
          "SELECT b.book_id, MAX(l.days) FROM books b LEFT JOIN loans l ON l.book_id=b.book_id GROUP BY b.book_id"),
    _task(SENSORS, "reading_band", "筛选正常区间读数", "where", "where conditions",
          "仅取质量为 ok 且读数在闭区间 [30, 60] 的记录。输出 reading_id、value。",
          "SELECT reading_id, value FROM readings WHERE /* 区间 */;",
          "SELECT reading_id, value FROM readings WHERE quality='ok' AND value BETWEEN 30 AND 60"),
    _task(SENSORS, "missing_readings", "统计缺失读数", "aggregate", "aggregate null",
          "每个出现过的 sensor_id 输出两列，分别为 sensor_id 和 value 未知的记录数。没有缺失时计为 0。",
          "SELECT sensor_id, /* 缺失数 */ FROM readings GROUP BY sensor_id;",
          "SELECT sensor_id, COUNT(*)-COUNT(value) FROM readings GROUP BY sensor_id"),
    _task(SENSORS, "max_readings", "保留所有并列最高读数", "subquery", "subquery aggregate",
          "输出达到全表最高已知读数的 reading_id、value。保留并列，全部未知时不返回行。",
          "SELECT reading_id, value FROM readings WHERE /* 子查询 */;",
          "SELECT reading_id, value FROM readings WHERE value=(SELECT MAX(value) FROM readings)"),
    _task(SENSORS, "zone_min", "各区域最低可信读数", "join", "join where aggregate",
          "仅考虑质量为 ok 的记录。按 zone 输出区域名和最低读数，合并同名区域，仅有未知值时保留 NULL。"
          "没有 ok 记录的区域不输出。",
          "SELECT zone, /* 最低读数 */ FROM sensors s JOIN readings r ON /* 条件 */;",
          "SELECT s.zone, MIN(r.value) FROM sensors s JOIN readings r ON s.sensor_id=r.sensor_id "
          "WHERE r.quality='ok' GROUP BY s.zone"),
    _task(CLASSES, "passing_grades", "标记考试是否达标", "select", "select conditions null",
          "按记录输出 exam_id、达标标记。分数达到 60 为 1，未达到为 0，缺考（NULL）保留 NULL。",
          "SELECT exam_id, /* 标记 */ FROM exams;",
          "SELECT exam_id, CASE WHEN score IS NULL THEN NULL WHEN score>=60 THEN 1 ELSE 0 END FROM exams"),
    _task(CLASSES, "scored_courses", "筛出有多次成绩的课程", "aggregate", "aggregate having null",
          "按课程输出 course_id 和已知成绩的数量。只保留至少有两次已知成绩的课程。",
          "SELECT course_id, /* 次数 */ FROM exams GROUP BY course_id HAVING /* 条件 */;",
          "SELECT course_id, COUNT(score) FROM exams GROUP BY course_id HAVING COUNT(score)>=2"),
    _task(CLASSES, "both_terms", "求两个学期课程的交集", "set_ops", "set_ops subquery distinct",
          "输出春季 spring 和秋季 fall 都有考试记录的 course_id。去重，缺考也算记录。请用子查询求交集。",
          "SELECT DISTINCT course_id FROM exams WHERE /* 两个学期 */;",
          "SELECT DISTINCT course_id FROM exams WHERE term='spring' AND course_id IN "
          "(SELECT course_id FROM exams WHERE term='fall')", required=("subquery",)),
    _task(CLASSES, "second_score", "取第二高的不同分数", "select", "order limit distinct null",
          "从非空成绩中取第二高的不同分数，仅输出一列 score。不同分数不足两个时返回零行。",
          "SELECT /* 去重 */ FROM exams WHERE /* 条件 */ ORDER BY /* 排序 */;",
          "SELECT DISTINCT score FROM exams WHERE score IS NOT NULL ORDER BY score DESC LIMIT 1 OFFSET 1",
          ordered=True),
    _task(SHOPS, "online_total", "统计各门店线上销售额", "join", "join aggregate null",
          "输出每家店的 shop_id、线上（web）销售额合计。没有已知线上金额时填 0。重复金额逐笔相加。",
          "SELECT s.shop_id, /* 合计 */ FROM shops s LEFT JOIN sales t ON /* 条件 */ GROUP BY s.shop_id;",
          "SELECT s.shop_id, COALESCE(SUM(t.amount),0) FROM shops s LEFT JOIN sales t "
          "ON s.shop_id=t.shop_id AND t.channel='web' GROUP BY s.shop_id"),
    _task(SHOPS, "offline_only", "找出只在线下销售的门店", "set_ops", "set_ops subquery distinct",
          "仅输出有 store 销售记录、没有 web 销售记录的 shop_id。去重，记录的金额不限。请用子查询求差集。",
          "SELECT DISTINCT shop_id FROM sales WHERE /* 条件 */;",
          "SELECT DISTINCT shop_id FROM sales WHERE channel='store' AND shop_id NOT IN "
          "(SELECT shop_id FROM sales WHERE channel='web')", required=("subquery",)),
    _task(SHOPS, "sales_range", "计算渠道销售额极差", "aggregate", "aggregate null",
          "按出现过的 channel 输出渠道及最高与最低已知金额之差。全部未知时差值为 NULL。",
          "SELECT channel, /* 极差 */ FROM sales GROUP BY channel;",
          "SELECT channel, MAX(amount)-MIN(amount) FROM sales GROUP BY channel"),
    _task(SHOPS, "zero_sales", "区分零元与未知金额", "where", "where null conditions",
          "输出金额为 0 或金额未知的 sale_id、channel。其他交易不显示。",
          "SELECT sale_id, channel FROM sales WHERE /* 条件 */;",
          "SELECT sale_id, channel FROM sales WHERE amount=0 OR amount IS NULL"),
    _task(TEAMS, "best_matches", "按得分选前两场主场比赛", "select", "order limit where",
          "仅选主场 home 且分数已知的比赛，输出 match_id、points。按得分降序、同分按 match_id 升序，最多两行。",
          "SELECT match_id, points FROM matches WHERE /* 条件 */ ORDER BY /* 排序 */;",
          "SELECT match_id, points FROM matches WHERE venue='home' AND points IS NOT NULL "
          "ORDER BY points DESC, match_id ASC LIMIT 2", ordered=True),
    _task(TEAMS, "away_points", "筛选有客场得分的队伍", "conditions", "where conditions",
          "输出客场 away 得分大于 0 且小于 60 的 team_id、points。保留重复行。",
          "SELECT team_id, points FROM matches WHERE /* 条件 */;",
          "SELECT team_id, points FROM matches WHERE venue='away' AND points>0 AND points<60"),
    _task(TEAMS, "division_teams", "各赛区有比赛的队数", "join", "join distinct aggregate",
          "每个赛区输出 division 和参加过比赛的不同队伍数。未参赛队伍不计，没有参赛队伍的赛区也输出 0。",
          "SELECT t.division, /* 队数 */ FROM teams t LEFT JOIN matches m ON /* 条件 */ GROUP BY t.division;",
          "SELECT t.division, COUNT(DISTINCT m.team_id) FROM teams t LEFT JOIN matches m "
          "ON t.team_id=m.team_id GROUP BY t.division"),
    _task(TEAMS, "perfect_teams", "寻找拿过满分的队伍", "subquery", "subquery exists",
          "列出至少有一次得分为 100 的队伍。输出 team_id、division，每队一行。",
          "SELECT team_id, division FROM teams t WHERE /* 子查询 */;",
          "SELECT team_id, division FROM teams t WHERE EXISTS "
          "(SELECT 1 FROM matches m WHERE m.team_id=t.team_id AND m.points=100)"),
)


def populate(task, scenario, fill, rows, rng):
    parent, child = task.tables
    labels, kinds = _VALUES[task.tables]
    # (parent position, category, nullable measurement) before key assignment.
    if scenario == "mixed":
        # Mix distinct owners with equal labels, threshold ties, missing values
        # and a parent with no child. Vary both multiplicity and category.
        labels = (labels[0], labels[0], labels[1], labels[2], labels[3])
        events = [(0, 0, None), (0, 1, 0), (1, 1, None), (2, 1, 100),
                  (2, 1, 100), (3, 0, 60), (3, 0, 60), (3, 1, 59)]
        events.extend((rng.randrange(4), rng.randrange(2),
                       rng.choice((None, 0, 1, 29, 31, 60, 61, rng.randrange(101))))
                      for _ in range(rng.randint(2, 10)))
    elif scenario == "sparse":
        labels = labels[:2]
        events = [(0, 0, None), (0, 1, 0 if task.id == "second_score" else None)]
    elif scenario == "sample":
        events = [(0, 0, 70), (0, 1, 25), (1, 0, 45), (1, 0, 10), (2, 1, 90)]
    elif scenario == "boundary":
        events = [(0, 0, v) for v in (0, 29, 30, 31, 59, 60, 61, 100, None)]
        events += [(1, 1, v) for v in (0, 30, 60, 100, None)]
        events += [(2, 0, None), (2, 1, 50)]
        if task.id == "both_terms":
            events.append((1, 0, 60))
        if task.id == "offline_only":
            events.append((3, 1, 30))
    else:
        labels = (labels[0], labels[0], labels[2], labels[3])
        events = [(0, 0, 100), (1, 0, 100), (2, 1, None)] * rng.randint(2, 5)
        events += [(0, 1, 30), (0, 1, 30), (1, 0, 40)]
    fill(parent.name, [(label,) for label in labels])
    fill(child.name, [(rows[parent.name][owner][0], kinds[kind], value) for owner, kind, value in events])
