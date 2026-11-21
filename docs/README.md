# NextPath 产品文档中心

本入口管理产品与技术过程；学校、招生政策、人数统计等业务资料入口为[业务资料目录](business/README.md)。分类边界见[信息域规范](governance/information-domains.md)。业务年度、可信度与审核状态不能用软件版本替代。

文档体系版本：1.0.0；维护日期：2026-11-21。当前服务对象2027届；2026测试包与真实历史资料分别管理。这里是过程文档导航和有效性入口，旧文件不移动、不删除，避免历史链接失效。

## 分类与有效依据

| 分类 | 当前入口 | 使用说明 |
|---|---|---|
| 产品需求 | [当前阶段产品需求](current-stage-product-requirements.md)、[第一阶段清单](phase-one-launch-worklist.md) | 当前阶段范围；后续明确用户决策优先，见变更记录 |
| 专项需求 | [学校资料库REQ-SCH-001](requirements/REQ-SCH-001-school-library.md)、[分析](analysis-engine-requirements.md)、[数据运营](data-operations-requirements.md)、[报告](score-analysis-report-requirements.md) | 专项验收条目 |
| 设计 | [架构](architecture.md)、[学校库设计](design/DES-SCH-001-school-library.md)、[视觉规范](design-system.md) | 架构含规划，已部署事实以发布记录为准 |
| 决策 | [考前预测原则](preexam-forecast-operating-principles.md)、[学校资料发布决策](decisions/ADR-001-school-library-publication.md) | 解释取舍，后续替代时保留原记录 |
| 计划 | [开发计划](development-plan.md)、[首期种子用户计划](seed-user-iteration-plan-202610.md) | 计划不表示验收完成 |
| 测试 | [11月15日起测试记录](testing/phase-one-20261115/TEST-REPORT.md)、[11月21日阶段回归](testing/phase-one-20261121/TEST-REPORT.md)、[学校库本批测试](testing/school-library-20261121/TEST-REPORT.md) | 按批保留环境、输入、结果、限制 |
| 发布运维 | [发布索引](releases/README.md)、[运营恢复说明](testing/phase-one-20261121/OPERATIONS.md) | 代码/数据/模型/小程序分别记录，不把上传等同微信正式发布 |
| 调研与证据 | [internal目录](internal)、[旧库盘点](design/legacy-school-inventory-20261121.json) | 候选/诊断不是生产事实；保留来源与用途 |
| 反馈/交接 | [产品反馈](miniprogram-product-optimization-feedback.md)、[交接](SESSION-HANDOFF.md) | 用于检索上下文，不能代替需求基准或测试证据 |
| 文档治理 | [分类版本规则](governance/document-control.md)、[文档登记册](governance/document-register.json)、[变更记录](CHANGELOG.md) | 每批基线冻结内容哈希和Git提交 |

## 本批后台运营整理

[后台专项需求](requirements/REQ-OPS-002-operations-workspaces.md) → [设计](design/DES-OPS-002-workspaces.md) → [测试及部署](testing/operations-workspaces-20261121/TEST-REPORT.md)。日常操作见[业务运营说明](business/OPERATIONS-GUIDE.md)。业务资料与技术过程采用独立索引；[信息域边界](governance/information-domains.md)说明运行数据和混合材料如何处理。

## 当前有效产品决策

- 当前首页标题为“当前位置／中考预估／较上次变化”；唯一更新提示“持续录入模考成绩，让预估更准确。”；正常发挥默认显示，另外两情景折叠。
- 学校库位于基础数据内，学校资料独立发布；推荐与学校详情共用来源，精细匹配门槛不阻断代表学校展示。
- 后台正式HTTPS入口为`https://nextpath.top/ops/`。
- 历史测试文档中的0.2.0等版本、人数乘120%的回退和学校资料未接通说明是历史事实，已被后续版本替代，不作为当前规则。

文档冲突时：最新明确用户决策 → 本批已确认专项需求/决策 → 当前阶段需求 → 专项旧文档。发现冲突需记录更正，不能静默改写历史测试结论。
