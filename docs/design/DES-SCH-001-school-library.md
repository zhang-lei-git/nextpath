# DES-SCH-001 学校库融合设计

版本1.0.0；日期2026-11-21；状态effective；对应REQ-SCH-001。

基础数据新增学校库视图，复用DataFact/证据/审核/发布；区域与政策仍在原版本视图。无需另建数据服务。学校标识为地区、代码（缺时标准名称）、校区的UUID5；身份字段不可通过描述修订静默改写。

后端SchoolLibraryService聚合当前有效生产学校事实与年度招生事实；待审核材料独立列出，不进入消费。published_school_facts按每年度/用途最新有效发布取数，再按字段及校区选择，支持撤回旧值和恢复版本，避免已被移除事实从历史发布中复活。

结构化修订：basic/classes/outcomes/conditions白名单字段；比例0—1，人数整数，升学必须有毕业届别与统计对象，关联证据及修订原因。修订带supersedes_fact_id。审核通过后预览差异，发布携带当前完整学校版本，替换对应事实；陈旧源事实返回409，重复发布幂等。

后台school-library.js提供列表筛选、档案、原始证据、普通字段修订、候选整理与发布预览，权限复用collector/reviewer/publisher，admin兼任。资料来源复核仍由运营完成，导入的sourceUrl不代表已经浏览核实。

小程序沿用学校详情API，新增字段标签及比例格式；不显示待审核候选。原始历史录取分数继续标注当年口径。后续可将通用字段列表改为更强的栏目视觉，不影响数据契约。

实现：services/school_library_service.py、repositories/data_repository.py、routes/data.py、domain/schemas.py、后台school-library.js、scripts/import_school_enrichment.py。测试见本批TEST-REPORT。
