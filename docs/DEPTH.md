# 社区种子图书馆配包的模块与故障回归

- 领域：AI/ML - 搜索与推荐
- 社区种子管理员根据园艺教学活动提交的育苗套餐草单生成按可播种期和品类限额生成的借种篮。

## 功能模块

| 模块 | 操作 | 入口 | 核心文件 | 测试 |
| --- | --- | --- | --- | --- |
| M1 seed_editions | 增量登记、发布、回滚并记录当前激活代际 | `POST /releases` | `src/seedround/seed_editions/contracts.py`  `src/seedround/seed_editions/service.py` | `tests/test_seed_editions.py` |
| M2 garden_facets | 按字典改写查询，分面路径可按祖先筛选，同字段并集跨字段交集 | `POST /recommend-seed` | `src/seedround/garden_facets/contracts.py` `src/seedround/garden_facets/field_index.py` `src/seedround/garden_facets/service.py` | `tests/test_garden_facets.py` |
| M3 sowing_proximity | 按半衰期折算观测信号，近期开场作小幅时效加成 | `POST /recommend-seed` | `src/seedround/sowing_proximity/contracts.py` `src/seedround/sowing_proximity/freshness.py` `src/seedround/sowing_proximity/service.py` | `tests/test_sowing_proximity.py` |
| M4 kit_check | 逐项校验配包件的有效期、总件数、必备项与禁止项 | `POST /recommend-seed` | `src/seedround/kit_check/contracts.py` `src/seedround/kit_check/kit.py` `src/seedround/kit_check/service.py` | `tests/test_kit_check.py` |
| M5 variety_basket | 按相关性、覆盖和截止时点重排，候选上限按品类约束 | `POST /recommend-seed` | `src/seedround/variety_basket/contracts.py` `src/seedround/variety_basket/mix.py` `src/seedround/variety_basket/service.py` | `tests/test_variety_basket.py` |
| M6 loan_manifest | 记录决定与后续结果，按窗口查阅去重后的观测 | `GET /activity` | `src/seedround/loan_manifest/contracts.py`  `src/seedround/loan_manifest/service.py` | `tests/test_loan_manifest.py` |
| M7 growing_calendar | 参考地温、仓储周期和借用份额核对种袋可领性 | `POST /recommend-seed` | `src/seedround/growing_calendar/contracts.py` `src/seedround/growing_calendar/growing_calendar_rules.py` | `tests/test_growing_calendar.py` |

## 边界回归

| 编号 | 故障 | 处理位置 | 测试 |
| --- | --- | --- | --- |
| TRAP-23 | 闭区间会重复纳入已经到期的记录 | `src/seedround/kit_check/service.py` | `tests/test_kit_check.py::TestVisibility::test_explicit_end_is_exclusive` |
| TRAP-26 | 陈旧激活代际覆盖新变动 | `src/seedround/seed_editions/service.py` | `tests/test_seed_editions.py::TestCatalog::test_adjacent_versions_compare_epoch` |
| TRAP-41 | 进程重启不能丢失已发布代际 | `src/seedround/seed_editions/service.py` | `tests/test_seed_editions.py::TestCatalog::test_commit_and_restart` |
| TRAP-42 | 未来的运营数据不能影响当前请求 | `src/seedround/sowing_proximity/service.py` | `tests/test_sowing_proximity.py::TestSignal::test_future_clock_does_not_enter_decay` |
| TRAP-43 | 空查询无候选也有确定结果 | `src/seedround/garden_facets/service.py` | `tests/test_garden_facets.py::TestRetrieval::test_empty_request_distinct_from_dirty_row` |
| TRAP-53 | 加入其他候选不改变已存在候选的信号 | `src/seedround/sowing_proximity/service.py` | `tests/test_sowing_proximity.py::TestSignal::test_candidate_invariance_in_mixed_batch` `tests/test_garden_facets.py::TestRetrieval::test_facet_mask_isolates_scores` |
| TRAP-54 | 修改字典后下游不复用上一份索引 | `src/seedround/garden_facets/service.py` | `tests/test_garden_facets.py::TestRetrieval::test_upstream_dictionary_replacement` |
| SPRING-1 | 细路径类目得分必须高于泛上级命中 | `src/seedround/garden_facets/field_index.py` | `tests/test_spring_ranking.py::TestFinePathCategoryScore::test_fine_path_relevance_exceeds_broad_ancestor` |
| SPRING-2 | 园艺类目未知时不得静默回落到泛结果 | `src/seedround/garden_facets/field_index.py` `src/seedround/flow.py` | `tests/test_spring_ranking.py::TestUnknownCategoryNoSilentBroadFallback` |
| SPRING-3 | 临近开播的时效加成不得让缺测批次压过实测达标批次 | `src/seedround/growing_calendar/growing_calendar_rules.py` `src/seedround/variety_basket/mix.py` | `tests/test_spring_ranking.py::TestMeasuredBeforeMissing` |
| SPRING-4 | 补录发版后旧篮失效，同 request_id 按当日观测重排 | `src/seedround/seed_editions/service.py` `src/seedround/loan_manifest/contracts.py` `src/seedround/flow.py` | `tests/test_spring_ranking.py::TestBackfillInvalidatesOldBasket` |

发布安装同一个版本的索引、信号、限制与排序策略。服务以一次读取获得内容和实时限制，每张回执记录使用的版本与激活代际。
