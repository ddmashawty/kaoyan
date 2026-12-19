# 考研评测报告 2026-12-19

- commit：`a0aee86`
- 评测集：`data/gold/kaoyan_eval_v2.jsonl`，切分 除 test 外全部，183 道
- 层：L0, L1, L2（不调用 LLM）

## L0 意图

| 指标 | 结果 |
|---|---|
| 全部字段都对 | 98.9% |
| schools | 99.5% |
| codes | 100.0% |
| year | 100.0% |
| operation | 100.0% |
| metrics | 99.1% |
| privacy | 100.0% |

| 分组 | 题数 | exact | schools | codes | year | operation | metrics | privacy |
|---|---|---|---|---|---|---|---|---|
| 切分 adversarial | 80 | 98.8% | 98.8% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| 切分 dev | 103 | 99.0% | 100.0% | 100.0% | 100.0% | 100.0% | 98.2% | 100.0% |
| 陷阱 aggregate | 4 | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| 陷阱 boundary | 10 | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| 陷阱 colloquial | 6 | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| 陷阱 cross_school | 10 | 90.0% | 90.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| 陷阱 doc_only | 20 | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | — | 100.0% |
| 陷阱 false_premise | 5 | 80.0% | 100.0% | 100.0% | 100.0% | 100.0% | 80.0% | 100.0% |
| 陷阱 missing_field | 7 | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | — | 100.0% |
| 陷阱 no_exam | 10 | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| 陷阱 out_of_scope | 10 | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| 陷阱 policy | 3 | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| 陷阱 pool | 10 | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| 陷阱 prediction | 3 | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| 陷阱 privacy | 10 | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | — | 100.0% |
| 陷阱 routing | 3 | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| 陷阱 upper_bound | 10 | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% |
| 陷阱 year | 10 | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 100.0% |

### L0 没对上的题

| 题号 | 错的字段 | 识别结果 |
|---|---|---|
| adv-cross-04 | schools | `{"schools": ["sysu", "scut"], "codes": ["085404"], "prefixes": [], "year": null, "kinds": ["score_line"], "privacy": false}` |
| sup-31 | metrics | `{"schools": ["scut", "scnu"], "codes": [], "prefixes": [], "year": null, "kinds": ["compare"], "privacy": false}` |

## L1 工具

有标准答案事实的题 127 道，另有 0 道工具输出没有 program_id、暂不可评。

| 指标 | 结果 |
|---|---|
| 整题事实全命中 | 98.4% |
| 事实召回 | 99.2% |
| 命中事实的来源一致 | 100.0% |

| 分组 | 题数 | row_pass | fact_recall | source_match |
|---|---|---|---|---|
| 切分 adversarial | 57 | 96.5% | 97.9% | 100.0% |
| 切分 dev | 70 | 100.0% | 100.0% | 100.0% |
| 陷阱 aggregate | 3 | 100.0% | 100.0% | 100.0% |
| 陷阱 boundary | 10 | 100.0% | 100.0% | 100.0% |
| 陷阱 colloquial | 5 | 100.0% | 100.0% | 100.0% |
| 陷阱 cross_school | 9 | 100.0% | 100.0% | 100.0% |
| 陷阱 false_premise | 5 | 100.0% | 100.0% | 100.0% |
| 陷阱 missing_field | 2 | 100.0% | 100.0% | 100.0% |
| 陷阱 no_exam | 10 | 100.0% | 100.0% | 100.0% |
| 陷阱 out_of_scope | 3 | 66.7% | 83.3% | 100.0% |
| 陷阱 policy | 2 | 100.0% | 100.0% | 100.0% |
| 陷阱 pool | 10 | 90.0% | 92.9% | 100.0% |
| 陷阱 prediction | 1 | 100.0% | 100.0% | 100.0% |
| 陷阱 privacy | 3 | 100.0% | 100.0% | 100.0% |
| 陷阱 routing | 2 | 100.0% | 100.0% | 100.0% |
| 陷阱 upper_bound | 10 | 100.0% | 100.0% | 100.0% |
| 陷阱 year | 2 | 100.0% | 100.0% | 100.0% |

### L1 缺事实的题

| 题号 | 缺的事实 | 工具调用 |
|---|---|---|
| adv-oos-04 | sysu-771-085404 college 2026=335 | `get_score_lines({"school": "sysu", "college": "广工计算机学院", "code": "085404", "year": 2026}); search_programs({"school": "sysu", "college": "广工计算机学院", "code": "085404"})` |
| adv-pool-09 | jnu-044-0812Z3 college 2026=276 | `compare_programs({"fields": "score_lines", "program_ids": "jnu-010-081202,jnu-010-0812Z3"})` |

## L2（bm25） 检索

计分 24 道（其中带证据片段 20 道），2 道的来源文档不在索引里、跳过。只报命中数。

### 按 gold 学校过滤

| k | 文档 any | 文档 all | 片段 any | 片段 all |
|---|---|---|---|---|
| 3 | 20/24 | 15/24 | 12/20 | 6/20 |
| 5 | 21/24 | 17/24 | 13/20 | 8/20 |
| 10 | 23/24 | 20/24 | 15/20 | 12/20 |

### 不传学校（检索库会按题里唯一的校名自动过滤）

| k | 文档 any | 文档 all | 片段 any | 片段 all |
|---|---|---|---|---|
| 3 | 20/24 | 15/24 | 12/20 | 6/20 |
| 5 | 21/24 | 17/24 | 13/20 | 7/20 |
| 10 | 23/24 | 20/24 | 15/20 | 11/20 |

### 分组（k=5）

| 分组 | 计分题数 | 过滤 文档 any | 过滤 文档 all | 过滤 片段 any | 过滤 片段 all | 不过滤 文档 any | 不过滤 文档 all | 不过滤 片段 any | 不过滤 片段 all |
|---|---|---|---|---|---|---|---|---|---|
| 切分 dev | 24 | 21/24 | 17/24 | 13/20 | 8/20 | 21/24 | 17/24 | 13/20 | 7/20 |
| 题型 跨校 | 2 | 2/2 | 2/2 | 2/2 | 2/2 | 2/2 | 2/2 | 2/2 | 1/2 |
| 题型 不带校名 | 2 | 2/2 | 0/2 | 2/2 | 0/2 | 2/2 | 0/2 | 2/2 | 0/2 |
| 题型 单校 | 17 | 15/17 | 13/17 | 8/13 | 5/13 | 15/17 | 13/17 | 8/13 | 5/13 |
| 题型 原文无答案 | 3 | 2/3 | 2/3 | 1/3 | 1/3 | 2/3 | 2/3 | 1/3 | 1/3 |
| 重合度 高 [0.3, 1] | 6 | 5/6 | 3/6 | 5/6 | 2/6 | 5/6 | 3/6 | 5/6 | 2/6 |
| 重合度 低 [0, 0.1) | 3 | 3/3 | 3/3 | 0/3 | 0/3 | 3/3 | 3/3 | 0/3 | 0/3 |
| 重合度 中 [0.1, 0.3) | 11 | 9/11 | 8/11 | 8/11 | 6/11 | 9/11 | 8/11 | 8/11 | 5/11 |
| 重合度 无证据片段 | 4 | 4/4 | 3/4 | — | — | 4/4 | 3/4 | — | — |

### k=5 没全中的题

| 题号 | 题型 | 重合度 | 没中的 | 不过滤时前 5 的文档 |
|---|---|---|---|---|
| sup-21 | 单校 | 无证据片段 | filtered doc_all, unfiltered doc_all | jnu-016, jnu-016, jnu-016, jnu-016, jnu-016 |
| doc-07 | 单校 | 低 [0, 0.1) | filtered chunk_any, filtered chunk_all, unfiltered chunk_any, unfiltered chunk_all | sysu-078, sysu-074, sysu-078, sysu-069, sysu-069 |
| doc-08 | 单校 | 中 [0.1, 0.3) | filtered doc_all, filtered chunk_all, unfiltered doc_all, unfiltered chunk_all | scut-039, scut-047, scut-047, scut-047, scut-047 |
| doc-09 | 单校 | 高 [0.3, 1] | filtered chunk_all, unfiltered chunk_all | scnu-021, scnu-021, scnu-029, scnu-030, scnu-030 |
| doc-10 | 单校 | 高 [0.3, 1] | filtered doc_any, filtered doc_all, filtered chunk_any, filtered chunk_all, unfiltered doc_any, unfiltered doc_all, unfiltered chunk_any, unfiltered chunk_all | jnu-016, jnu-016, jnu-010, jnu-016, jnu-016 |
| doc-13 | 单校 | 中 [0.1, 0.3) | filtered chunk_all, unfiltered chunk_all | jnu-009, jnu-002, jnu-002, jnu-009, jnu-001 |
| doc-14 | 单校 | 低 [0, 0.1) | filtered chunk_any, filtered chunk_all, unfiltered chunk_any, unfiltered chunk_all | sysu-083, sysu-081, sysu-081, sysu-081, sysu-081 |
| doc-15 | 单校 | 中 [0.1, 0.3) | filtered doc_any, filtered doc_all, filtered chunk_any, filtered chunk_all, unfiltered doc_any, unfiltered doc_all, unfiltered chunk_any, unfiltered chunk_all | sysu-078, sysu-078, sysu-097, sysu-074, sysu-086 |
| doc-16 | 单校 | 中 [0.1, 0.3) | filtered chunk_any, filtered chunk_all, unfiltered chunk_any, unfiltered chunk_all | sysu-094, sysu-078, sysu-097, sysu-094, sysu-088 |
| doc-18 | 原文无答案 | 低 [0, 0.1) | filtered chunk_any, filtered chunk_all, unfiltered chunk_any, unfiltered chunk_all | scnu-030, scnu-021, scnu-034, scnu-029, scnu-034 |
| doc-23 | 不带校名 | 高 [0.3, 1] | filtered doc_all, filtered chunk_all, unfiltered doc_all, unfiltered chunk_all | scut-042, jnu-007, sysu-076, jnu-007, scnu-030 |
| doc-24 | 不带校名 | 高 [0.3, 1] | filtered doc_all, filtered chunk_all, unfiltered doc_all, unfiltered chunk_all | scut-041, sysu-094, sysu-091, sysu-085, scut-047 |
| doc-26 | 跨校 | 中 [0.1, 0.3) | unfiltered chunk_all | scut-042, jnu-007, jnu-011, scnu-030, scnu-034 |
| doc-29 | 原文无答案 | 中 [0.1, 0.3) | filtered doc_any, filtered doc_all, filtered chunk_any, filtered chunk_all, unfiltered doc_any, unfiltered doc_all, unfiltered chunk_any, unfiltered chunk_all | sysu-078, sysu-078, sysu-078, sysu-069, sysu-069 |

跳过的题：sup-13（缺 scut-053, scut-058）；sup-16（缺 scnu-037）

