# 实施任务：前次分析复盘卡片（已实施）

按顺序执行；每步完成后运行对应验证，全部通过再进入下一步。

## 1. 后端评估服务

* [x] 新建 `src/services/prev_analysis_evaluator.py`
  * 常量：`EVAL_WINDOW_TRADE_DAYS=5`、`EVAL_LOOKBACK_DAYS=30`、`RECENT_EVALUATION_LIMIT=10`、`NEUTRAL_BAND_PCT=2.0`
  * `build_prev_analysis_evaluation(...)` 入口，fail-open 返回 `{}`
  * 个股：方向 / 价位 / 目标三维打分，`basis=full|direction_only`
  * 大盘：`market_light.status` 立场 + 指数方向命中，`basis=direction_only`
  * `recent_evaluations` 滚动去重截断 10 条
* [x] 验证：`.\.venv\Scripts\python.exe -m py_compile src/services/prev_analysis_evaluator.py`

## 2. 后端单测

* [x] 新建 `tests/test_prev_analysis_evaluator.py`，覆盖：
  * 方向命中 / 未命中
  * ideal\_buy / take\_profit 触及、stop\_loss 击穿
  * `not_down` / `not_up` 容差
  * 前向行情缺失 → `{}`
  * 无价位计划 → `basis=direction_only`
  * `recent_evaluations` 最多 10 条且按 report\_id 去重
  * 大盘 `market_light` 缺失 → `{}`；无点位目标 → 仅方向分
* [x] 验证：`.\.venv\Scripts\python.exe -m pytest tests/test_prev_analysis_evaluator.py -q`（9 passed）

## 3. 生成链路接入

* [x] `src/core/pipeline.py` 标准路径保存前注入 `context_snapshot.update(...)`
* [x] `src/core/pipeline.py` Agent 路径保存前注入
* [x] `src/core/market_review.py` `_persist_market_review_history` 落库前注入，传 `current_payload=market_review_payload`
* [x] 验证：`.\.venv\Scripts\python.exe -m py_compile src/core/pipeline.py src/core/market_review.py`
* [x] 回归：`.\.venv\Scripts\python.exe -m pytest tests/test_market_review.py -q`（24 passed；`test_pipeline_market_phase_context.py` 的 15 个失败为仓库既有 `tdx_intel_service` mock 缺失，与本次改动无关）

## 4. 前端类型与组件

* [x] `apps/dsa-web/src/types/analysis.ts` 新增评估类型并扩展 `ReportDetails.contextSnapshot`
* [x] 新建 `apps/dsa-web/src/components/report/PriorAnalysisEvaluationCard.tsx`（中/英/韩，空态「暂无可评估数据」，`data-testid="prior-analysis-evaluation-card"`）
* [x] `apps/dsa-web/src/components/report/index.ts` 导出
* [x] `apps/dsa-web/src/components/report/ReportSummary.tsx` 在 `ReportStrategy` 后挂载
* [x] `apps/dsa-web/src/components/report/MarketReviewReportView.tsx` 在 `SectorFundFlowCard` 后挂载
* [x] 验证：`cd apps/dsa-web && npm run lint`（仅剩仓库既有 StockScreeningPage warning）

## 5. 前端单测

* [x] 新建 `apps/dsa-web/src/components/report/__tests__/PriorAnalysisEvaluationCard.test.tsx`
  * 完整评估渲染：分数、档位、方向、价位、目标、窗口、penalties
  * `basis=direction_only` 口径徽标
  * 空态渲染「暂无可评估数据」
  * 最近 10 次命中率计算
* [x] 验证：`npx vitest run src/components/report/__tests__/PriorAnalysisEvaluationCard.test.tsx`（3 passed）
* [x] `npm run build`（成功）

## 6. 文档

* [x] `docs/CHANGELOG.md` `[Unreleased]` 追加扁平条目 `- [新功能] ...`
* [x] `docs/full-guide.md` 与 `docs/full-guide_EN.md` 补 `prev_evaluation` / `recent_evaluations` 字段契约与口径
* [x] 本目录 `spec.md` / `tasks.md` 保持与实际实现一致

## 7. 交付

* [x] 按 AGENTS.md 输出：改了什么 / 为什么 / 验证情况 / 未验证项 / 风险点 / 回滚方式
* [x] 不执行 `git commit` / `git tag` / `git push`
