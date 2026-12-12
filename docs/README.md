# NextPath 产品文档中心

本入口管理产品与技术过程；学校、招生政策、人数统计等业务资料入口为[业务资料目录](business/README.md)。分类边界见[信息域规范](governance/information-domains.md)。业务年度、可信度与审核状态不能用软件版本替代。

文档导航版本 1.2.0 · 维护日期 2026-11-22 · 状态 effective。当前服务对象为 2027 届。2026 测试包与真实历史资料分别管理。

## 分类与有效依据

[游客首页动画示例卡 DES-HOME-018 v1.0.0](design/DES-HOME-018-guest-home-value-card.md) · 首屏价值表达与录入主操作，替代 PLAN-LAUNCH-015 首页主按钮条款。

[推广阶段方案 PLAN-GROWTH-016 v0.4.0](design/PLAN-GROWTH-016-promotion-phase.md) · 冷启动与推广工作包；已完成仓库迁移与分享卡，执行游客首屏，知识卡暂缓。[分享卡设计 DES-SHARE-017 v1.0.0](design/DES-SHARE-017-share-cards.md)。

[首次使用引导与免登录体验整改 PLAN-LAUNCH-015 v1.0.0](design/PLAN-LAUNCH-015-guest-onboarding-review-fix.md) · 微信重新提审 P0 方案：免登录查校、模考分析示例、主动录入时登录及真机复验。

[大模型接入方案 PLAN-AI-014 v0.1.0](design/PLAN-AI-014-parent-actions-and-data-quality.md) · 改进报告「下一步」，辅助后台积累可核验数据，并独立验收自有预测模型。开发评审稿。

[后台日常运营操作与交互复核 REVIEW-OPS-013](testing/admin-operations-review-20261125/PRODUCT-REVIEW.md) · 2026-11-25，数据源、采集任务、审核批量选择、弹框及同类问题清单。

[中考小问题推广方案 DES-GROWTH-011 v1.0.0](design/DES-GROWTH-011-quiz-promotion.md) · 已确认知识卡风格、随机抽题、答案核验和成绩录入衔接，待开发验收。

| 分类 | 当前入口 | 使用说明 |
|---|---|---|
| 产品需求 | [当前阶段产品需求](current-stage-product-requirements.md)、[第一阶段清单](phase-one-launch-worklist.md) | 当前阶段范围；后续明确用户决策优先，见变更记录 |
| 专项需求 | [学校资料库REQ-SCH-001](requirements/REQ-SCH-001-school-library.md)、[分析](analysis-engine-requirements.md)、[数据运营](data-operations-requirements.md)、[报告](score-analysis-report-requirements.md) | 专项验收条目 |
| 设计 | [架构](architecture.md)、[学校库设计](design/DES-SCH-001-school-library.md)、[视觉规范](design-system.md) | 架构含规划，已部署事实以发布记录为准 |
| 决策 | [考前预测原则](preexam-forecast-operating-principles.md)、[学校资料发布决策](decisions/ADR-001-school-library-publication.md)、[两组稳冲保推荐](decisions/ADR-002-two-school-recommendation-groups.md) | 已确认的产品与业务取舍 |
| 计划 | [开发计划](development-plan.md)、[首期种子用户计划](seed-user-iteration-plan-202610.md) | 计划不表示验收完成 |
| 测试 | [11月15日起测试记录](testing/phase-one-20261115/TEST-REPORT.md)、[11月21日阶段回归](testing/phase-one-20261121/TEST-REPORT.md)、[学校库本批测试](testing/school-library-20261121/TEST-REPORT.md) | 按批保留环境、输入、结果、限制 |
| 业务测评 | [家长使用测评 2.0.0](testing/phase-one-20261121/PARENT-PLANNING-ASSESSMENT-v2.0.0.md)、[家长测评历史基线](testing/phase-one-20261121/PARENT-PLANNING-ASSESSMENT.md) | 家长需要做的判断、当前产品帮助、优先改进与版本关系 |
| 发布运维 | [发布索引](releases/README.md)、[运营恢复说明](testing/phase-one-20261121/OPERATIONS.md) | 代码/数据/模型/小程序分别记录，不把上传等同微信正式发布 |
| 调研与证据 | [internal目录](internal)、[旧库盘点](design/legacy-school-inventory-20261121.json) | 候选/诊断不是生产事实；保留来源与用途 |
| 反馈/交接 | [产品反馈](miniprogram-product-optimization-feedback.md)、[交接](SESSION-HANDOFF.md) | 用于检索上下文，不能代替需求基准或测试证据 |
| 文档治理 | [分类版本规则](governance/document-control.md)、[文档登记册](governance/document-register.json)、[变更记录](CHANGELOG.md) | 每批基线冻结内容哈希和Git提交 |

## 本批后台运营整理

[后台专项需求](requirements/REQ-OPS-002-operations-workspaces.md) → [设计](design/DES-OPS-002-workspaces.md) → [测试及部署](testing/operations-workspaces-20261121/TEST-REPORT.md)。日常操作见[业务运营说明](business/OPERATIONS-GUIDE.md)。业务资料与技术过程采用独立索引；[信息域边界](governance/information-domains.md)说明运行数据和混合材料如何处理。

## 2026-11-22两组推荐与UI

[本批测试与发布](testing/two-groups-20261122/TEST-REPORT.md)、[UI-001两端规范](design-system.md)、[预测与样本专项需求](requirements/REQ-PRED-003-score-rank-samples.md)、[业务采集核验规范](business/BIZ-SAMPLE-001-mock-final-evidence.md)。

[家长首页设计评审稿](design/DES-HOME-003-parent-home-review.md)记录开发版布局差异及已确认的小程序设计。

[UI 2.1.0 两端验收记录](testing/ui-2.1-20261122/TEST-REPORT.md)记录学校库、家长端和微信预览的验证结果。

[模考到中考预测与统招学校推荐设计评审稿 0.2.0](design/DES-PRED-004-mock-to-admission-forecast.md)记录预测、校考位次、同校同卷样本校准、统招分档和验证计划，供开发组评审。

[家长端视觉与交互规范 DES-UI-009 v1.1.0](design/DES-UI-009-parent-visual-interaction.md)固定浅色配色、三项图标底栏、成绩录入和报告交互。后台执行[运营台规范 DES-UI-010](design/DES-UI-010-operations-visual-interaction.md)。

[家长端页面迁移与首版实施计划](design/DES-FLOW-005-parent-ui-and-prediction-rollout.md)记录真机差异、路由去留、UI 逐页整改及首版预测验收，供评审。

[首版实施计划 PLAN-LAUNCH-006](design/PLAN-LAUNCH-006-parent-report-implementation.md)记录工作包、依赖顺序、文档同步矩阵和发布验收条件。

[家长报告 0.3.4 测试与部署](testing/parent-report-20261122/TEST-REPORT.md)记录本批实测、模拟器证据、微信上传和待验事项。

[首页加载与链接对齐 0.3.5](testing/home-recovery-20261122/TEST-REPORT.md)记录真实生产请求、异常恢复用例、UI 规则和微信预览。

[核心推荐与报告 0.3.6](testing/core-recommendations-20261122/TEST-REPORT.md)记录新推荐与报告规则、线上三场回看、两类查找学校和初中结构核验。

## 当前有效产品决策

- 新版家长端主体采用「按现在的成绩看」「按中考预估看」两组学校推荐，每组按「冲、稳、保」直接展示。[产品决策](decisions/ADR-002-two-school-recommendation-groups.md)
- 成绩录入只保留截图和手填，手填分科默认收起，截图识别后展开，体育与成绩单总分分别呈现。开发按[成绩录入简化修改说明](design/DES-ENTRY-008-score-entry-simplification.md)验收。
- 学校库位于基础数据内，学校资料独立发布；推荐与学校详情共用来源，精细匹配门槛不阻断代表学校展示。
- 后台正式HTTPS入口为`https://nextpath.top/ops/`。
- 历史测试文档中的0.2.0等版本、人数乘120%的回退和学校资料未接通说明是历史事实，已被后续版本替代，不作为当前规则。

文档冲突时：最新明确用户决策 → 本批已确认专项需求/决策 → 当前阶段需求 → 专项旧文档。发现冲突需记录更正，不能静默改写历史测试结论。


[手机报告与学校详情 0.3.7](testing/report-mobile-20261123/TEST-REPORT.md)记录7项调整、线上学校检查和微信模拟器验证。

成绩录入简化 0.3.8 的验收与发布记录见 testing/entry-simplification-20261123/TEST-REPORT.md。

[前后台视觉实施 0.3.9](testing/ui-rollout-20261125/TEST-REPORT.md)记录新 UI 的实际验收、录入修复及服务端、微信开发版发布。
