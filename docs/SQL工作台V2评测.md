# SQL 工作台 V2 评测与复现

> 本页为历史版本。当前工作台已扩展至 84 道题、六个场景，详见 [V3 评测与复现](SQL工作台V3评测.md)。

2026-12-12 · [本机评测摘要 JSON](workbench-v2-results.json)

## 判题器多发现了哪些错误

在 439 条有语义错误的程序中，依次检查样例、边界、空表、重复值、稀疏数据。以种子 0 为例，样例直接发现 363 条，边界数据新增 58 条，重复值新增 13 条，最后一组稀疏数据又发现 5 条。空表在这次顺序中没有新增检出，仍可单独验证空输入时是否返回汇总行。

| 实作题 | 原四组数据漏掉的写法 | 新反例 |
|---|---|---|
| 汇总可空金额 | 用 `NULLIF(amount, 0)` 或 `WHERE amount > 0` 丢掉零金额 | 只有 0 与 NULL 时应返回 0 |
| 稳定选出评分前三产品 | 提前过滤所有 NULL | 只有两条有效评分时，第三行可以是 NULL |
| 取第二高的不同分数 | 未排除缺考成绩 | 仅有一个已知分数时，不应返回第二行 |
| 按得分选前两场主场比赛 | 未过滤缺失分数 | 主场得分全未知时，结果应为空 |

工作台共 30 题。新版新增图书借阅、传感器读数、考试成绩、门店销售、比赛得分 5 组表结构，每组 4 道。题库和出题数据在 `course_content/sql_tasks.py` 与 `course_content/practice_sets.py`，另用 Python 独立计算新题的预期结果，在 `tests/test_workbench_v2.py` 与真实 SQLite 对照。

### 案例和标签

| 集合 | 题目 | 正确写法 | 语义错误 | 不支持的语法 | 合计 |
|---|---:|---:|---:|---:|---:|
| V2 开发集 | 18 | 80 | 240 | 36 | 356 |
| V2 测试集 | 12 | 57 | 199 | 24 | 280 |
| V2 全集 | 30 | 137 | 439 | 60 | 636 |

`evals/workbench_v2.py` 使用 SQLGlot 对可信参考查询做 AST 变换，结合逐题编写的常见错法，按 SQLite 规范化 SQL 去重。每条有稳定 ID、变换理由和预设标签。12 种学生提问按 SQL 哈希分配，不根据答案选问法。案例集指纹在回归测试中冻结。复现本次指纹使用 SQLGlot 28.10.1。

- 预期正确的查询，必须在所有场景和种子上通过。预期有误的查询，每个种子都应至少找到一个反例。预期超出语法范围的查询，必须始终被拒绝。执行异常或超时会使审计失败。
- 在 636 条程序 × 5 个场景 × 3 个种子（0、17、73）上完成 9,540 次核验。引擎检出 439/439 条错误写法，137 条正确写法无误判，60 条不支持的写法全部被拒绝。拒绝类集中于 CTE 和 UNION。审计代码保留失败记录，禁止根据执行结果自动改写标签。
- V1 的 100 条及 4 场景标签审计仍可复现。V2 的开发集吸收了已经检查过的全部旧题，留出考试、门店和比赛三组表结构。两组共享数据生成和变异规则。新题数据与变异规则在开发中一起调试过，当前统计适合做内部回归。未知学生写法、外部泛化及教学质量仍需独立验证。
- 在 `--validate-labels` 模式只运行判题器。报告的 `engine_baseline` 与模型评测的 `summary` 分开，前者不计为模型准确率。

## 如何本地复跑

从仓库根目录进入已安装项目依赖的 Python 3.11 环境。本机可用 `artifacts/diagnostics-venv/bin/python` 代替 `python`。输出文件需使用新路径。以下命令无需外部聊天模型。

```bash
python -m evals.workbench --suite v2 --split test --limit 3 --validate-labels
python -m evals.workbench --suite v2 --split all --validate-labels --concurrency 3 \
  --output artifacts/workbench-v2-audit-local.json
python -m evals.workbench --suite v1 --split all --validate-labels --concurrency 3
python -m evals.diagnosis --extended --strategies evidence_first --concurrency 2 \
  --output artifacts/diagnosis-extended-local.json
python -m evals.workbench_load --users 6
python -m pytest -q
(cd web && npm run build)
```

`--suite` 默认保留 V1。V2 的案例 ID 可从报告的 `case_manifest` 获取，通过 `--cases` 选择。完整审计即使已找到反例也会执行其余场景，在线提交则在第一个反例处停止。

## 诊断、记忆和检索

| 评测 | 规模 | 本轮验证 |
|---|---:|---|
| 错题诊断 | 180 | 纯证据流程验证 179 条，1 条含糊问题进入澄清，外部模型调用为 0 |
| 记忆可见范围 | 136 | 在临时数据库逐条验证用户、主题和删除状态组合 |
| 旧版错题教练 | 156 | 已接入 `evals.coach_holdout --extended`，本轮没有调用付费模型复测 |
| 课程检索 | 218 | 178 条正例、40 条负例 |
| Tutor 检索 | 187 | 154 条正例、33 条负例 |

多个问题共用同一知识点或输入数据。两套检索集也共享跨知识点问题，规模不可直接相加为独立样本数。诊断中保留了原案例 `join-06` 的预期值。问题只提到“条件位置变化”，当前路由请求澄清，按严格的验证标准记为未命中。

使用同一份 42 张课程卡片索引及本地 BGE 模型，比较课程范围过滤和算子重排调整前后。Recall@3 的分母是正例要求的证据组总数。MRR@3 看首个命中位置，nDCG@3 对同组重复命中只计一次。误召回是负例返回了至少一张卡片，不能据此推断最终答复有误。

| 本地混合检索 | Recall@3 | MRR@3 | nDCG@3 | 负例误召回 |
|---|---:|---:|---:|---:|
| 课程集 | 71.5% → 76.4% | 0.711 → 0.772 | 0.683 → 0.743 | 21/40 → 2/40 |
| Tutor 集 | 74.0% → 77.2% | 0.739 → 0.785 | 0.712 → 0.755 | 18/33 → 1/33 |

原跨知识点评测中，定向检索双证据齐备保持 57/60，负例误召回由 6/10 降至 0/10。范围过滤规则参考过这些开发案例，对没有课程词汇的口语追问仍可能过度过滤。

按[本地启动与体验手册](QueryStep%20本地启动与体验手册.md)配置索引路径与嵌入模型后可分别复跑。以下命令用本地模型，不向聊天模型发请求。

```bash
for suite in course tutor
do
  python -m evals.course_search --suite "$suite" --index "$QUERYSTEP_KNOWLEDGE_INDEX" \
    --model "$QUERYSTEP_EMBEDDING_MODEL" --output "artifacts/retrieval-$suite-local.json"
done
python -m evals.evidence_coverage --index "$QUERYSTEP_KNOWLEDGE_INDEX" \
  --model "$QUERYSTEP_EMBEDDING_MODEL" --output artifacts/evidence-local.json
```

## 个性化评测与消融

```bash
python -m evals.workbench_profiles --epikt-run artifacts/epikt-dbe-fold0 \
  --catalog artifacts/dbe-sql-approved.json --profiles 5
```

以上命令只做本地推断并输出汇总。本次用 10 条不同的留出学习者记录，为每个主题选取 5 条不同学习历史，同主题的任务共享这些历史。30 题共组成 150 个任务与历史配对，基础 4、边界 49、迁移 97。真实数据分层不均衡，不能解读为 150 名独立学生。

模型评测沿用 `evals.workbench`。移除 `--validate-labels` 并指定 `--output` 后会调用配置的外部聊天模型，运行次数随案例、分层和对照组数相乘。使用真实记录前应确认数据授权与模型服务的处理范围。

- `--synthetic-snapshot tiers-v2` 为每条 SQL 提供 6 组合成历史，每层两组。真实权重改用 `--epikt-run`、`--epikt-catalog` 和 `--epikt-profiles 5`。两种来源互斥。
- `--arms` 可选直接回答 `direct`、一次检索 `rag`、先验证再回答 `fixed`、禁用检索 `agent_without_rag`、不提供学习历史 `agent_without_context` 和完整 `agent`。各组使用同一条 SQL 和题面，调用上限随方案不同。报告保留预算、降级、令牌和延迟。
- `profile_summary` 记录各层判定、分层使用和降级次数。`--annotation-output` 生成去除显式分组名的待评阅文件，支持记录提示是否适合学习水平、是否直接泄露答案。人工评阅与真实学习收益仍未完成。
- 若已有获得授权的独立修正和迁移记录，可用 `python -m evals.workbench_profiles --outcomes 文件路径` 统计。输入为 JSON 数组，每条含匿名 `assignment_id`、`arm`、`stage`（`revision` 或 `transfer`）、布尔值 `correct` 和 `assisted`。每个分配编号的每个阶段最多一条，辅助后作答不计入独立正确率。未作答者不会自动计为错误，分析时另行报告缺失情况。

## 工作台运行与兼容性

- 草稿允许为空。正式提交在入队前校验请求类型、幂等键、非空、6000 字符和 8192 字节上限。MCP 复用文本规则。Worker 独立执行 AST 检查、只读授权和资源限制。
- 进程内仅缓存成功的标准查询结果，上限 512 项，按题库版本、题目、参考 SQL、场景、种子区分。学生 SQL 每次独立执行，失败或取消不写入缓存。修改生成逻辑须更新题库版本并重启服务。
- `sql_workbench_001` 增量建立队列及任务历史索引，历史草稿保留。旧版任务可回看，重新提交后按五场景计入新版本。错题跳转使用稳定的 `topic_id`，展示仍保留中文主题。
- 本地临时 SQLite 和进程内 ASGI 服务下，6 个并发会话各提交一次，再重复一轮。执行中位数由 977 ms 降至 488 ms，含排队与轮询的中位数由 2060 ms 降至 1022 ms。样本很小，不能外推生产吞吐量。运行面板新增运行编号和排队时间，可与工具事件对照。
- 浏览器回归覆盖错题跳转、输入上限、五组验证、反例、取消、草稿恢复及 320 像素宽度。联调使用临时数据库、真实 MCP 与 SQL Worker、脚本模拟的模型回复。本轮未在 PostgreSQL 或 Docker 上复跑。
