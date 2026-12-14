"""Original exercises. Only public task views cross the service boundary."""

from course_content.sql_schema import Table, Task


def _pair(parent, key, label, target, child, pk, category, value, first, second):
    master = Table(parent, ((key, "INTEGER"), (label, "TEXT"), (target, "INTEGER")),
                   f"PRIMARY KEY ({key}), CHECK ({label} IS NOT NULL AND {target} IS NOT NULL AND {target}>0)")
    events = Table(child, ((pk, "INTEGER"), (key, "INTEGER"), (category, "TEXT"), (value, "INTEGER")),
                   f"PRIMARY KEY ({pk}), FOREIGN KEY ({key}) REFERENCES {parent}({key}), "
                   f"CHECK ({key} IS NOT NULL AND {category} IS NOT NULL AND {category} IN ('{first}','{second}')), "
                   f"CHECK ({value} >= 0)")
    return (master, events), (first, second)


RAIL = _pair("routes", "route_id", "line", "capacity", "trips", "trip_id", "period", "riders", "day", "night")
FARM = _pair("plots", "plot_id", "crop", "goal", "harvests", "batch_id", "season", "kg", "wet", "dry")
STAGE = _pair("halls", "hall_id", "city", "seats", "shows", "show_id", "genre", "sold", "play", "concert")
DEPOT = _pair("bins", "bin_id", "zone", "limit_qty", "moves", "move_id", "direction", "qty", "in", "out")
RUN = _pair("athletes", "athlete_id", "club", "target", "laps", "lap_id", "surface", "seconds", "road", "track")
BUILD = _pair("projects", "project_id", "language", "budget", "builds", "build_id", "branch", "minutes", "main", "dev")
PAIRS = dict((tables, categories) for tables, categories in (RAIL, FARM, STAGE, DEPOT, RUN, BUILD))

# The remaining three families use a many-to-many relationship, a directed
# graph and a single table with two independently nullable numeric columns.
EXPO = (
    Table("artists", (("artist_id", "INTEGER"), ("country", "TEXT")), "PRIMARY KEY (artist_id), CHECK(country IS NOT NULL)"),
    Table("rooms", (("room_id", "INTEGER"), ("floor_no", "INTEGER")), "PRIMARY KEY (room_id), CHECK(floor_no IS NOT NULL)"),
    Table("works", (("work_id", "INTEGER"), ("artist_id", "INTEGER"), ("room_id", "INTEGER"), ("price", "INTEGER")),
          "PRIMARY KEY (work_id), FOREIGN KEY (artist_id) REFERENCES artists(artist_id), "
          "FOREIGN KEY (room_id) REFERENCES rooms(room_id), CHECK(artist_id IS NOT NULL), CHECK(price>=0)"),
)
GRAPH = (
    Table("stations", (("station_id", "INTEGER"), ("district", "TEXT")),
          "PRIMARY KEY(station_id), CHECK(district IS NOT NULL)"),
    Table("links", (("link_id", "INTEGER"), ("src", "INTEGER"), ("dst", "INTEGER"), ("cost", "INTEGER")),
          "PRIMARY KEY(link_id), FOREIGN KEY(src) REFERENCES stations(station_id), "
          "FOREIGN KEY(dst) REFERENCES stations(station_id), CHECK(src IS NOT NULL AND dst IS NOT NULL AND cost>=0 AND cost IS NOT NULL)"),
)
POWER = (Table("meters", (("sample_id", "INTEGER"), ("site", "TEXT"), ("day_no", "INTEGER"),
                          ("supply", "INTEGER"), ("demand", "INTEGER")),
               "PRIMARY KEY(sample_id), CHECK(site IS NOT NULL AND day_no IS NOT NULL), CHECK(supply>=0), CHECK(demand>=0)"),)


def _exercise(schema, identifier, title, topic, concepts, instruction, answer, *, ordered=False, require=(), forbid=()):
    if schema is EXPO:
        tables = schema
        rules = ("各表首列为主键。作品必须关联艺术家，可以未分配展厅（room_id 为 NULL）。"
                 "同国艺术家、同层展厅、同一组合均可重复。price 为非负整数或 NULL。")
    elif schema is GRAPH:
        tables = schema
        rules = ("各表首列为主键。src、dst 均为站点外键，可自环、可平行，方向有别。"
                 "cost 为非负整数。district 可重复，所有列非空。")
    elif schema is POWER:
        tables = schema
        rules = ("sample_id 是主键。同一站点同一天可多次采样。site 和 day_no 非空。"
                 "supply 与 demand 分别为非负整数或 NULL。")
    else:
        tables, (a, b) = schema
        parent, child = tables
        pk, label, target = [col[0] for col in parent.columns]
        category, value = [col[0] for col in child.columns[2:]]
        rules = (f"两表首列为主键。{child.name}.{pk} 为非空外键。{label} 非空且可重复，"
                 f"{target} 是正整数。{category} 只取 {a} 或 {b}，{value} 是非负整数或 NULL。")
    if not ordered:
        rules += "不要求行顺序。"
    # Keep starter text neutral: choosing relations and join types is part of the exercise.
    return Task(identifier, title, topic, tuple(concepts.split()), instruction + rules,
                "SELECT /* 选择输出列 */ FROM /* 选择数据表 */;", tables, answer,
                ordered, require, forbid)


ADVANCED_TASKS = (
    _exercise(RAIL, "over_capacity", "找出超载班次", "join", "join where",
              "只列出人数严格超过线路容量的班次，输出 trip_id 和超出的人数。未知人数不计。",
              "SELECT trip_id, riders-capacity FROM trips t JOIN routes r ON t.route_id=r.route_id WHERE riders>capacity"),
    _exercise(RAIL, "route_peak", "按线路找出并列高峰", "subquery", "subquery aggregate",
              "按线路找出所有达到本线路最高已知客流的班次，输出 route_id、trip_id、riders。全未知线路无结果。",
              "SELECT route_id,trip_id,riders FROM trips t WHERE riders=(SELECT MAX(riders) FROM trips u WHERE u.route_id=t.route_id)"),
    _exercise(RAIL, "night_flow", "夜班客流缺报", "null", "null conditions",
              "输出夜班 night 中人数未知或为零的 trip_id 和标记，未知标为 missing，零标为 empty。",
              "SELECT trip_id,CASE WHEN riders IS NULL THEN 'missing' ELSE 'empty' END FROM trips "
              "WHERE period='night' AND (riders IS NULL OR riders=0)"),
    _exercise(RAIL, "line_coverage", "按线路名称统计开班覆盖", "join", "left_join distinct aggregate",
              "请用 LEFT JOIN。每个 line 输出名称、有日班 day 记录的不同 route_id 数。无日班时也要显示 0。",
              "SELECT line,COUNT(DISTINCT t.route_id) FROM routes r LEFT JOIN trips t "
              "ON r.route_id=t.route_id AND period='day' GROUP BY line", require=("left_join",)),
    _exercise(RAIL, "daily_mean", "按客流均值选线路", "aggregate", "group_by having null",
              "使用 HAVING，输出至少两条已知日班 day 客流且其平均数不低于 30 的 route_id 与日班平均数。保留小数。",
              "SELECT route_id,AVG(riders) FROM trips WHERE period='day' GROUP BY route_id "
              "HAVING COUNT(riders)>=2 AND AVG(riders)>=30", require=("having",)),
    _exercise(RAIL, "unused_capacity", "找出没有班次的线路", "subquery", "subquery exists",
              "请使用子查询找出从未开过任何班次的线路。输出 route_id、capacity。",
              "SELECT route_id,capacity FROM routes r WHERE NOT EXISTS (SELECT 1 FROM trips t WHERE t.route_id=r.route_id)",
              require=("subquery",)),

    _exercise(FARM, "wet_share", "雨季收成与全部收成", "aggregate", "group_by case null",
              "每个出现过的地块输出 plot_id、雨季 wet 总重量、全年总重量。未知重量当 0，同重也逐批相加。",
              "SELECT plot_id,SUM(CASE WHEN season='wet' THEN COALESCE(kg,0) ELSE 0 END),"
              "SUM(COALESCE(kg,0)) FROM harvests GROUP BY plot_id"),
    _exercise(FARM, "crop_totals", "两季均有收获的作物", "aggregate", "aggregate distinct join",
              "按作物名称合并地块。仅保留两季均出现过正重量记录的 crop，输出 crop 和不同地块的数量，仅计正重量地块。",
              "SELECT crop,COUNT(DISTINCT p.plot_id) FROM plots p JOIN harvests h ON p.plot_id=h.plot_id "
              "WHERE kg>0 GROUP BY crop HAVING COUNT(DISTINCT season)=2"),
    _exercise(FARM, "shortfall", "计算地块产量缺口", "join", "left_join aggregate conditions",
              "列出已知总重量未达目标的地块，输出 plot_id 和缺口（目标减去总量）。无记录、全未知均按 0 计算。",
              "SELECT p.plot_id,goal-COALESCE(SUM(kg),0) FROM plots p LEFT JOIN harvests h ON p.plot_id=h.plot_id "
              "GROUP BY p.plot_id HAVING COALESCE(SUM(kg),0)<goal"),
    _exercise(FARM, "below_average", "低于季节均值的批次", "subquery", "subquery aggregate",
              "使用子查询，输出重量低于同季节全体已知批次平均值的 batch_id 和 season。",
              "SELECT batch_id,season FROM harvests h WHERE kg<(SELECT AVG(kg) FROM harvests x WHERE x.season=h.season)",
              require=("subquery",)),
    _exercise(FARM, "lightest", "选择最轻的三个批次", "select", "order limit null",
              "输出最轻的三个已知批次的 batch_id、kg，按重量升序，同重按 batch_id 降序。不足三个时全部返回。",
              "SELECT batch_id,kg FROM harvests WHERE kg IS NOT NULL ORDER BY kg ASC,batch_id DESC LIMIT 3", ordered=True),
    _exercise(FARM, "dry_only", "只有旱季记录的作物", "set_ops", "group_by having conditions",
              "按作物名输出只有旱季 dry 记录且至少有一条记录的 crop，重量不限。禁止使用子查询。",
              "SELECT crop FROM plots p JOIN harvests h ON p.plot_id=h.plot_id GROUP BY crop "
              "HAVING SUM(CASE WHEN season='wet' THEN 1 ELSE 0 END)=0", forbid=("subquery",)),

    _exercise(STAGE, "full_shows", "场馆满座率分子与分母", "aggregate", "aggregate join null",
              "每个有演出的场馆输出 hall_id、售票达到或超过座位数的场次、售票数已知的场次。",
              "SELECT h.hall_id,COUNT(CASE WHEN sold>=seats THEN 1 END),COUNT(sold) "
              "FROM halls h JOIN shows s ON h.hall_id=s.hall_id GROUP BY h.hall_id"),
    _exercise(STAGE, "seat_band", "场馆容量分档", "select", "case conditions",
              "按场馆输出 hall_id 以及容量分档，座位少于 30 为 S，30 到 60 含两端为 M，更多为 L。",
              "SELECT hall_id,CASE WHEN seats<30 THEN 'S' WHEN seats<=60 THEN 'M' ELSE 'L' END FROM halls"),
    _exercise(STAGE, "unsold", "计算每场剩余空位", "conditions", "case join null",
              "输出所有 show_id 和剩余座位数，超卖按 0 算，售票未知保留 NULL。",
              "SELECT show_id,CASE WHEN sold>seats THEN 0 ELSE seats-sold END FROM shows s JOIN halls h ON s.hall_id=h.hall_id"),
    _exercise(STAGE, "city_capacity", "找出总座位数最多的城市", "subquery", "subquery aggregate",
              "输出总座位数最高的所有城市 city 及对应总座位数。同城的场馆各计一次。",
              "SELECT city,SUM(seats) FROM halls GROUP BY city HAVING SUM(seats)="
              "(SELECT MAX(n) FROM (SELECT SUM(seats) AS n FROM halls GROUP BY city) x)"),
    _exercise(STAGE, "missing_play", "有话剧缺报的场馆", "distinct", "distinct null",
              "使用 DISTINCT，输出至少有一场话剧 play 售票数未知的 hall_id，每个编号出现一次。",
              "SELECT DISTINCT hall_id FROM shows WHERE sold IS NULL AND genre='play'", require=("distinct",)),
    _exercise(STAGE, "smallest_city", "相同城市中的较小场馆", "subquery", "subquery exists",
              "输出同城另有更大场馆的 hall_id、city。即使有多个更大场馆也仅列一次。",
              "SELECT h.hall_id,h.city FROM halls h WHERE EXISTS (SELECT 1 FROM halls k WHERE k.city=h.city AND k.seats>h.seats)"),

    _exercise(DEPOT, "net_moves", "计算各库位净入库量", "aggregate", "case group_by null",
              "每个有流水的库位输出 bin_id 和净入库量。入库 in 加，出库 out 减，未知按 0。保留负数。",
              "SELECT bin_id,SUM(CASE WHEN direction='in' THEN COALESCE(qty,0) ELSE -COALESCE(qty,0) END) "
              "FROM moves GROUP BY bin_id"),
    _exercise(DEPOT, "zero_moves", "清点已知零数量流水", "join", "left_join null aggregate",
              "使用 LEFT JOIN，输出每个 bin_id 与数量为零的流水条数，全未知或没有流水均显示 0。",
              "SELECT b.bin_id,COUNT(m.move_id) FROM bins b LEFT JOIN moves m ON b.bin_id=m.bin_id AND qty=0 "
              "GROUP BY b.bin_id", require=("left_join",)),
    _exercise(DEPOT, "busy_zones", "各区出库次数排名", "join", "aggregate order limit",
              "只考虑有出库 out 的区域。输出 zone、出库流水条数，按条数降序、区域名升序，跳过第一名，最多取两行。",
              "SELECT zone,COUNT(*) FROM bins b JOIN moves m ON b.bin_id=m.bin_id WHERE direction='out' "
              "GROUP BY zone ORDER BY COUNT(*) DESC,zone ASC LIMIT 2 OFFSET 1", ordered=True),
    _exercise(DEPOT, "small_batches", "小额流水配对", "join", "join conditions",
              "找出同库位且方向不同、已知数量相等的流水对。每对输出入库 move_id、出库 move_id。保留全部组合。",
              "SELECT a.move_id,b.move_id FROM moves a JOIN moves b ON a.bin_id=b.bin_id AND a.qty=b.qty "
              "WHERE a.direction='in' AND b.direction='out'"),
    _exercise(DEPOT, "over_limit", "筛选超限记录", "where", "where join conditions",
              "输出单笔入库 in 超过库位上限，或单笔出库 out 达到上限的 move_id、direction。",
              "SELECT move_id,direction FROM moves m JOIN bins b ON m.bin_id=b.bin_id "
              "WHERE (direction='in' AND qty>limit_qty) OR (direction='out' AND qty>=limit_qty)"),
    _exercise(DEPOT, "no_known_move", "有流水但数量全缺失", "aggregate", "aggregate null having",
              "只输出存在流水且全部流水数量未知的 bin_id 和流水总数。必须使用分组。",
              "SELECT bin_id,COUNT(*) FROM moves GROUP BY bin_id HAVING COUNT(qty)=0", require=("group_by",)),

    _exercise(RUN, "race_best", "每个俱乐部最快用时", "join", "join aggregate null",
              "输出每个 club 和已知的最短正用时。0 为无效读数，没有有效用时的俱乐部保留 NULL。",
              "SELECT club,MIN(seconds) FROM athletes a LEFT JOIN laps l ON l.athlete_id=a.athlete_id AND seconds>0 GROUP BY club"),
    _exercise(RUN, "race_goal", "两种场地都达标", "set_ops", "aggregate distinct having",
              "两种场地均有正用时且不高于个人目标的运动员，输出 athlete_id。每位只显示一次。",
              "SELECT l.athlete_id FROM laps l JOIN athletes a ON a.athlete_id=l.athlete_id "
              "WHERE seconds>0 AND seconds<=target GROUP BY l.athlete_id HAVING COUNT(DISTINCT surface)=2"),
    _exercise(RUN, "surface_window", "筛选指定训练区间", "conditions", "conditions where null",
              "输出公路 road 用时在 30 到 60 间（含端点），以及跑道 track 用时未知的 lap_id、seconds。",
              "SELECT lap_id,seconds FROM laps WHERE (surface='road' AND seconds BETWEEN 30 AND 60) "
              "OR (surface='track' AND seconds IS NULL)"),
    _exercise(RUN, "race_span", "用时波动超过阈值", "aggregate", "aggregate having",
              "以正用时为准，输出最大与最小用时相差严格超过 30 的 athlete_id 和差值。",
              "SELECT athlete_id,MAX(seconds)-MIN(seconds) FROM laps WHERE seconds>0 "
              "GROUP BY athlete_id HAVING MAX(seconds)-MIN(seconds)>30"),
    _exercise(RUN, "race_distinct", "同场地不同训练用时", "distinct", "aggregate distinct",
              "每个有记录的场地输出 surface 和不同正用时的个数，没有正用时输出 0。",
              "SELECT surface,COUNT(DISTINCT CASE WHEN seconds>0 THEN seconds END) FROM laps GROUP BY surface"),
    _exercise(RUN, "race_club", "统计缺少训练的队员", "subquery", "subquery group_by",
              "使用子查询。仅输出有队员从未训练的 club 和其中从未训练的队员数。用时未知也算训练。",
              "SELECT club,COUNT(*) FROM athletes a WHERE NOT EXISTS (SELECT 1 FROM laps l "
              "WHERE l.athlete_id=a.athlete_id) GROUP BY club", require=("subquery",)),

    _exercise(BUILD, "main_cost", "主分支构建耗时", "aggregate", "join aggregate null",
              "按语言合并项目。输出每个 language、主分支 main 总分钟数和主分支缺失分钟数的构建次数。无记录时均为 0。",
              "SELECT language,COALESCE(SUM(minutes),0),COUNT(build_id)-COUNT(minutes) "
              "FROM projects p LEFT JOIN builds b ON p.project_id=b.project_id AND branch='main' GROUP BY language"),
    _exercise(BUILD, "dev_budget", "开发分支超预算", "join", "join where",
              "列出开发分支 dev 已知耗时大于等于两倍项目预算的 build_id 和 project_id。",
              "SELECT build_id,b.project_id FROM builds b JOIN projects p ON p.project_id=b.project_id "
              "WHERE branch='dev' AND minutes>=2*budget"),
    _exercise(BUILD, "slow_main", "查找比全部开发构建慢的主分支", "subquery", "subquery aggregate",
              "输出主分支 main 耗时严格高于同项目所有已知 dev 耗时的 build_id。没有已知 dev 耗时时不输出。",
              "SELECT build_id FROM builds b WHERE branch='main' AND minutes>(SELECT MAX(minutes) FROM builds x "
              "WHERE x.project_id=b.project_id AND x.branch='dev')"),
    _exercise(BUILD, "duplicate_build", "按项目和分支找重复时长", "aggregate", "group_by having null",
              "按项目、分支和已知时长分组，输出重复至少两次的 project_id、branch、minutes 和次数。",
              "SELECT project_id,branch,minutes,COUNT(*) FROM builds WHERE minutes IS NOT NULL "
              "GROUP BY project_id,branch,minutes HAVING COUNT(*)>=2"),
    _exercise(BUILD, "project_cohort", "预算高于同语言均值", "subquery", "aggregate subquery",
              "仅比较项目预算，输出预算高于所属语言平均预算的 project_id 和 language。",
              "SELECT project_id,language FROM projects p WHERE budget>(SELECT AVG(budget) FROM projects q WHERE p.language=q.language)"),
    _exercise(BUILD, "build_percent", "计算预算使用百分比", "select", "join round null",
              "输出每个 build_id 和耗时占项目预算的百分比，乘以 100 后保留一位小数。未知耗时保留 NULL。",
              "SELECT build_id,ROUND(minutes*100.0/budget,1) FROM builds b JOIN projects p ON p.project_id=b.project_id"),
)

ADVANCED_TASKS += (
    _exercise(EXPO, "exhibit_floor", "按楼层统计参展国家", "join", "join distinct aggregate",
              "使用 LEFT JOIN，按楼层输出 floor_no、不同参展国家数。没有作品的楼层显示 0。未分配展厅的作品不计。",
              "SELECT floor_no,COUNT(DISTINCT country) FROM rooms r LEFT JOIN works w ON r.room_id=w.room_id "
              "LEFT JOIN artists a ON w.artist_id=a.artist_id GROUP BY floor_no", require=("left_join",)),
    _exercise(EXPO, "unassigned_art", "找出只有未布展作品的艺术家", "aggregate", "aggregate null having",
              "仅输出至少有一件作品且所有作品都没有分配展厅的 artist_id、作品数。",
              "SELECT artist_id,COUNT(*) FROM works GROUP BY artist_id HAVING COUNT(room_id)=0"),
    _exercise(EXPO, "free_rooms", "没有作品的展厅", "subquery", "subquery null",
              "使用子查询列出没有作品的 room_id、floor_no。注意未分配展厅的记录。",
              "SELECT room_id,floor_no FROM rooms r WHERE NOT EXISTS (SELECT 1 FROM works w WHERE w.room_id=r.room_id)",
              require=("subquery",)),
    _exercise(EXPO, "catalogue", "跨楼层展出的作者", "aggregate", "join distinct group_by",
              "输出在两个及以上不同楼层展出的 artist_id 和不同楼层数。",
              "SELECT artist_id,COUNT(DISTINCT floor_no) FROM works w JOIN rooms r ON w.room_id=r.room_id "
              "GROUP BY artist_id HAVING COUNT(DISTINCT floor_no)>=2"),
    _exercise(EXPO, "priced_art", "一楼展品价格榜", "select", "order join limit",
              "输出一楼 floor_no=1 有已知价格的 work_id、country、price，价格降序，价格相同时 work_id 升序，最多四行。",
              "SELECT work_id,country,price FROM artists a JOIN works w ON a.artist_id=w.artist_id "
              "JOIN rooms r ON w.room_id=r.room_id WHERE floor_no=1 AND price IS NOT NULL ORDER BY price DESC,work_id LIMIT 4",
              ordered=True),
    _exercise(EXPO, "country_price", "按国家汇总待布展作品价值", "join", "join aggregate null",
              "每个 country 输出未分配展厅作品的已知价格合计，无已知价格填 0。同价作品逐件计。",
              "SELECT country,COALESCE(SUM(price),0) FROM artists a LEFT JOIN works w "
              "ON a.artist_id=w.artist_id AND room_id IS NULL GROUP BY country"),

    _exercise(GRAPH, "incoming", "计算各站入度", "join", "join aggregate",
              "输出每个 station_id 和以该站为终点的线路条数，平行线路分别计数，自环计一次，无入站线路显示 0。",
              "SELECT station_id,COUNT(link_id) FROM stations LEFT JOIN links ON station_id=dst GROUP BY station_id"),
    _exercise(GRAPH, "two_steps", "恰好两段可达", "distinct", "distinct join",
              "输出恰好经过两段有向线路能到达的起点编号和终点编号。排除起终点相同的组合，对组合去重。",
              "SELECT DISTINCT a.src,b.dst FROM links a JOIN links b ON a.dst=b.src WHERE a.src<>b.dst"),
    _exercise(GRAPH, "reciprocal", "查找互通站点", "subquery", "subquery distinct",
              "两站之间双向均有直达线路时，输出较小站号、较大站号，每对一次。自环不计。",
              "SELECT DISTINCT src,dst FROM links a WHERE src<dst AND EXISTS "
              "(SELECT 1 FROM links b WHERE b.src=a.dst AND b.dst=a.src)"),
    _exercise(GRAPH, "district_cost", "跨区线路平均成本", "join", "join aggregate",
              "只考虑跨区直达线路，按起点所在区输出 district 和平均 cost。保留平行线路的权重。",
              "SELECT a.district,AVG(cost) FROM links JOIN stations a ON a.station_id=src "
              "JOIN stations b ON b.station_id=dst WHERE a.district<>b.district GROUP BY a.district"),
    _exercise(GRAPH, "sinks", "只进不出的站点", "set_ops", "subquery exists",
              "请使用子查询，输出有入站线路、没有出站线路的 station_id，去重。",
              "SELECT station_id FROM stations WHERE EXISTS (SELECT 1 FROM links WHERE dst=station_id) "
              "AND NOT EXISTS (SELECT 1 FROM links WHERE src=station_id)", require=("subquery",)),
    _exercise(GRAPH, "cheapest", "每对站点最便宜的平行线路", "aggregate", "having group_by",
              "同一有向起终点组合有多条线路时输出 src、dst、最低 cost。包括自环。",
              "SELECT src,dst,MIN(cost) FROM links GROUP BY src,dst HAVING COUNT(*)>1"),

    _exercise(POWER, "meter_gap", "电量缺口", "conditions", "case null",
              "逐条输出 sample_id 和缺口，需求大于供应时为需求减供应，否则为 0。任一未知时保留 NULL。",
              "SELECT sample_id,CASE WHEN demand<=supply THEN 0 ELSE demand-supply END FROM meters"),
    _exercise(POWER, "meter_missing", "只有一项读数缺失", "null", "null conditions",
              "仅列出供需两项中恰有一个为 NULL 的 sample_id、site。",
              "SELECT sample_id,site FROM meters WHERE (supply IS NULL AND demand IS NOT NULL) "
              "OR (demand IS NULL AND supply IS NOT NULL)"),
    _exercise(POWER, "complete_days", "所有读数完整的日子", "aggregate", "having null",
              "按站点和天分组。只输出该组所有记录供需两项均已知的 site、day_no、总供应和总需求。",
              "SELECT site,day_no,SUM(supply),SUM(demand) FROM meters GROUP BY site,day_no "
              "HAVING COUNT(supply)=COUNT(*) AND COUNT(demand)=COUNT(*)"),
    _exercise(POWER, "first_report", "各站首日的全部记录", "subquery", "subquery aggregate",
              "输出每个站最早一天的全部 sample_id、site、day_no，不合并同日记录。",
              "SELECT sample_id,site,day_no FROM meters m WHERE day_no=(SELECT MIN(day_no) FROM meters n WHERE n.site=m.site)"),
    _exercise(POWER, "rising_demand", "需求连续两日增加", "join", "join distinct",
              "输出 site、后一天的 day_no，要求存在相邻两天的一对读数，后一天需求严格更高。组合去重。",
              "SELECT DISTINCT b.site,b.day_no FROM meters a JOIN meters b "
              "ON a.site=b.site AND b.day_no=a.day_no+1 WHERE b.demand>a.demand"),
    _exercise(POWER, "top_supply", "次高供应量及其全部样本", "subquery", "subquery order distinct",
              "输出全表第二高的不同已知供应量对应的所有 sample_id、supply，按 sample_id 升序。没有第二高时返回空。",
              "SELECT sample_id,supply FROM meters WHERE supply=(SELECT DISTINCT supply FROM meters "
              "WHERE supply IS NOT NULL ORDER BY supply DESC LIMIT 1 OFFSET 1) ORDER BY sample_id", ordered=True),
)


def populate_advanced(task, scenario, fill, rows, rng):
    """Key assignment is seeded separately from domain content. 'empty' is handled by the caller."""
    tables = task.tables
    n = rng.randint(2, 5)
    if tables == POWER:
        examples = {
            "sample": [("北", 1, 30, 45), ("北", 2, 60, 65), ("南", 1, 80, 50)],
            "boundary": [("东", 1, None, 0), ("东", 1, 0, None), ("西", 1, None, None),
                         ("东", 2, 0, 0), ("东", 4, 0, 10), ("西", 2, 100, 100), ("西", 3, 90, 1), ("西", 5, 37, 5)],
            "duplicates": [("A", 1, 30, 30)] * n + [("A", 2, 20, 40)] * n + [("B", 2, 40, 30)],
            "sparse": [("", 0, None, None), ("", 0, 0, 0)],
            "mixed": [("南", 1, 0, 9), ("南", 2, 0, None), ("南", 2, 30, 10), ("南", 3, 30, 11)]
                     + [(rng.choice(("a", "A", "北")), rng.randrange(1, 5), rng.choice((None, 0, 60)),
                         rng.choice((None, 0, 40))) for _ in range(n + 5)],
        }
        fill("meters", examples[scenario])
        return
    if tables == GRAPH:
        fill("stations", [(v,) for v in ("北", "北", "西", "南", "西", "东")])
        keys = [row[0] for row in rows["stations"]]
        edges = {
            "sample": [(0, 1, 2), (1, 0, 3), (1, 2, 6), (2, 3, 9)],
            "boundary": [(0, 0, 0), (0, 1, 1), (1, 0, 0), (1, 1, 9), (1, 2, 10), (2, 1, 4), (3, 2, 0), (3, 4, 1), (2, 5, 0)],
            "duplicates": [(0, 1, 30), (1, 2, 0), (1, 0, 5)] * n + [(0, 1, 29)],
            "sparse": [(1, 1, 0)],
            "mixed": [(0, 0, 1), (0, 0, 0), (3, 4, 100), (0, 2, 0), (2, 0, 1)]
                     + [(rng.randrange(4), rng.randrange(5), rng.randrange(20)) for _ in range(n + 6)],
        }[scenario]
        fill("links", [(keys[a], keys[b], c) for a, b, c in edges])
        return
    if tables == EXPO:
        fill("artists", [(v,) for v in ("CN", "JP", "CN", "FR", "GB")])
        fill("rooms", [(f,) for f in (1, 1, 2, 3, -1)])
        artists = [row[0] for row in rows["artists"]]
        rooms = [row[0] for row in rows["rooms"]]
        works = {
            "sample": [(0, 0, 10), (0, 2, 20), (1, 1, 12), (2, None, 15)],
            "boundary": [(0, 0, None), (0, 1, 0), (1, 2, 0), (1, None, 10), (3, None, None), (2, None, 0), (1, 4, 999), (1, 0, 1), (4, 2, 0)],
            "duplicates": [(0, 0, 60), (2, 1, 60), (1, None, 25)] * n + [(1, 0, 100)],
            "sparse": [(1, None, None)],
            "mixed": [(0, 0, 1), (1, 1, 1), (2, 2, 30), (0, None, 30), (0, 3, 0), (3, None, 1)]
                     + [(rng.randrange(3), rng.choice((None, 0, 1, 2)), rng.choice((None, 0, 60, 100)))
                        for _ in range(n + 4)],
        }[scenario]
        fill("works", [(artists[a], None if r is None else rooms[r], price) for a, r, price in works])
        return

    parent, child = tables
    categories = PAIRS[tables]
    # Equal names with distinct primary keys, boundary capacities and a parent
    # with no child. Category coverage is deliberately asymmetric per parent.
    parents = {
        "sample": [("A", 50), ("B", 20), ("C", 70)],
        "boundary": [("A", 30), ("B", 60), ("A", 61), ("C", 29), ("D", 1), ("D", 60)],
        "duplicates": [("A", 30), ("A", 30), ("B", 60), ("C", 30)],
        "sparse": [("A", 1), ("A", 60), ("B", 100)],
        "mixed": [("A", 20), ("A", 40), ("a", 60), ("", 80), ("D", 1), ("B", rng.randint(1, 100)),
                  ("少量", 50), ("跨季", 25), ("缺报", 90), ("未知", 12), ("达标", 90), ("未使用", 20)],
    }[scenario]
    fill(parent.name, parents)
    examples = {
        "sample": [(0, 0, 30), (0, 1, 65), (1, 1, 10), (1, 0, 60), (2, 0, 70)],
        "boundary": [(0, 0, v) for v in (None, 0, 1, 29, 30, 31, 60, 61, 100)]
                    + [(0, 1, v) for v in (None, 0, 30, 60, 61)]
                    + [(1, 1, 60), (1, 0, 60), (1, 0, 0), (2, 0, None), (3, 1, 0), (4, 1, 2)],
        "duplicates": [(0, 0, 60), (0, 1, 30), (1, 0, 60), (1, 1, 60), (2, 1, None)] * n
                      + [(2, 1, 1), (1, 1, 30)],
        "sparse": [(0, 0, None), (0, 1, None), (1, 1, 0)],
        "mixed": [(0, 0, None), (0, 1, 0), (1, 1, 80), (1, 1, 90), (2, 0, 60),
                  (2, 0, 30), (2, 1, 30), (3, 1, 40), (4, 1, 1), (4, 1, None),
                  (6, 0, 10), (6, 0, 11), (7, 0, 20), (7, 1, 0),
                  (8, 0, None), (8, 0, None), (9, 1, None), (10, 0, 50), (10, 0, 50)]
                 + [(rng.randrange(4), rng.randrange(2), rng.choice((None, 0, 1, 60, rng.randint(0, 120))))
                    for _ in range(n + 4)],
    }
    fill(child.name, [(rows[parent.name][p][0], categories[c], v) for p, c, v in examples[scenario]])
