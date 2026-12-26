# NextPath 统一离线回归门禁与测试隔离说明

本文档说明仓库内统一离线回归门禁脚本、GitHub Actions CI 配置、测试数据库隔离机制，以及“离线门禁检查 vs 公网/生产依赖检查”的边界。

## 统一入口

在仓库根目录使用 `bash` 执行（直接调用可执行脚本或 `bash scripts/run_regression_gate.sh`）：

```bash
./scripts/run_regression_gate.sh
```

常用参数：

- `--python <path|cmd>`：显式指定运行 `pytest` 的 Python 解释器路径（支持相对路径、绝对路径或命令名，脚本会自动规范化为绝对路径；默认依次查找 `PYTHON_BIN`、`backend/.venv/bin/python`、`.venv/bin/python`、`python3`）。
- `--log-file <path>`：在终端输出的同时将完整日志写入指定文件（也可通过 `GATE_LOG_FILE` 指定）。

任一检查项失败时，脚本会立即输出失败详情与汇总表、阻断后续检查，并返回非零退出码。

## CI 配置

GitHub Actions 工作流位于 `.github/workflows/ci.yml`：

- 触发时机：每次 `push`、面向 `main`/`integration` 的 `pull_request` 以及手工 `workflow_dispatch`。
- 固定版本：`ubuntu-latest`、Python `3.12`、Node.js `22`。
- 执行流程：创建干净 `backend/.venv` -> 安装 `backend/requirements.txt`（含 `aiosqlite`、`pytest`、`pytest-asyncio`、`httpx`）-> 校验 `pytest --collect-only` -> 调用 `./scripts/run_regression_gate.sh` -> 上传完整日志产物（`offline-regression-gate-logs-*`）并写入 Job Summary。

## 测试数据库与本地数据隔离

离线回归门禁通过双重隔离保证**绝不读写线上数据库、共享 worktree 数据库、上传文件或真实用户数据**：

1. **门禁脚本层（`scripts/run_regression_gate.sh`）**：每次运行通过 `mktemp -d` 创建独立临时目录并在退出时自动清理，显式导出：
   - `NEXTPATH_DATA_DIR=<tmp>/data`
   - `DATABASE_URL=sqlite+aiosqlite:///<tmp>/gate.db`
   - `UPLOAD_DIR=<tmp>/uploads`
   - `NEXT_PATH_ADMIN_DATA_DIR=<tmp>/admin-data`
   - `ALLOW_DEMO_IDENTITY=true`
   同时清除可能从宿主环境继承的外部/生产凭证环境变量（如 `ALIYUN_OCR_*`、`DASHSCOPE_API_KEY`、`WECHAT_APP_*`、`DATA_ADMIN_KEY`、`NEXT_PATH_ADMIN_*`）。
2. **Pytest 会话层（`backend/tests/conftest.py`）**：即便开发者不经过门禁脚本而直接运行 `pytest`，`conftest.py` 也会强制为当前进程创建独立 `tempfile.TemporaryDirectory(prefix='nextpath-regression-')`，覆盖 `NEXTPATH_DATA_DIR`、`DATABASE_URL`、`UPLOAD_DIR`、`NEXT_PATH_ADMIN_DATA_DIR`，确保不会触碰 `/var/lib/nextpath` 或 `backend/var/nextpath.db`。
3. **自动化断言（`backend/tests/test_regression_isolation.py`）**：在每次 `pytest` 回归中显式断言上述路径均位于临时目录内，不指向仓库 `backend/var` 或生产 `/var/lib/nextpath`。

## 离线检查 vs 公网/生产检查清单

### 1. 离线门禁检查（纳入 `scripts/run_regression_gate.sh` 与每次提交 CI）

| 序号 | 检查项 | 命令 | 说明 |
| --- | --- | --- | --- |
| 1 | 后端 pytest | `cd backend && .venv/bin/python -m pytest --tb=short` | 全量后端单元测试、API、Alembic 迁移与数据隔离回归 |
| 2 | 小程序页面核心逻辑 | `node backend/scripts/test_miniprogram_logic.js` | 模拟微信运行时的页面逻辑、重试与删分回归 |
| 3 | 成绩录入与结果流 | `node backend/scripts/test_entry_result_flow.js` | OCR 填表、体育分、自动合分与保存流回归 |
| 4 | 游客引导与分享 | `node backend/scripts/test_guest_onboarding.js` | 游客态首页、公开/私有接口边界与登录引导回归 |
| 5 | 朋友圈单页预览与分享 | `node backend/scripts/test_timeline_share.js` | 12 个页面在场景值 1154 与完整小程序下的分享流回归 |
| 6 | 学校列表与详情导航 | `node backend/scripts/test_school_navigation.js` | 区域解码、筛选、并发请求竞态与历史分线回归 |
| 7 | 管理后台前端引导 | `node backend/scripts/test_admin_initialization.js` | 在离线 VM 沙箱执行管理台静态脚本，防止 TDZ 启动报错 |
| 8 | 小程序 Node 单元测试 | `node --test miniprogram-tests/*.test.js` | 渠道码、首页示例卡与分享模块单元测试 |
| 9 | Git 格式与空白检查 | `git diff --check && git diff --cached --check` | 检查未暂存与已暂存改动中的尾随空白和冲突标记 |

### 2. 公网 / 生产依赖检查（排除在离线门禁与每次提交 CI 之外）

以下脚本依赖公网线上 API、线上数据库 `/var/lib/nextpath/nextpath.db` 或本机运行中的生产服务，**不得混入离线门禁**，应仅在发布后验收或专项巡检（如 P0-2）中显式执行：

| 脚本 | 依赖与边界说明 |
| --- | --- |
| `backend/scripts/test_live_school_pages.js` | 属于 **P0-2** 范畴；通过公网 HTTPS 请求 `https://nextpath.top/api/v1` 进行线上查校链路验收，离线/未部署改动环境不可执行。 |
| `backend/scripts/check_live_school_discovery.py` | 读取线上 `/var/lib/nextpath/nextpath.db` 并请求本机服务，属于生产只读验收脚本。 |
| `backend/scripts/check_live_school_scope.py` | 读取线上 `/var/lib/nextpath/nextpath.db` 并请求 `http://127.0.0.1:8000/api/v1/dashboard`，属于生产只读验收脚本。 |
| `backend/scripts/check_two_group_readonly.py` | 读取线上 `/var/lib/nextpath/nextpath.db` 并请求本机 API，属于生产只读冒烟脚本。 |
| `backend/scripts/check_two_group_rollout.py` | 直接连接配置数据库并对既有家庭生成新分析记录与报告快照，属于显式发布评估脚本，严禁在离线回归中执行。 |

## P0-2 学校页面真实网络回归（手动 / 定时巡检）

`backend/scripts/test_live_school_pages.js` 直接驱动小程序真实页面与 `miniprogram/utils/*` 模块（含 `withShare`、`navigation`、`recommendations`、`request`、`school-detail-view`）请求线上公开查校 API，**刻意排除在 `./scripts/run_regression_gate.sh` 离线必选门禁之外**，适用于发布后验收或独立定时巡检。

### 运行命令

```bash
# 默认指向 miniprogram/utils/config.js 中的生产 API 基址（https://nextpath.top/api/v1）
node backend/scripts/test_live_school_pages.js

# 指定目标 API 基址、超时时间与并发度（例如用于预发环境或定时巡检）
node backend/scripts/test_live_school_pages.js \
  --api-base https://nextpath.top/api/v1 \
  --timeout-ms 15000 \
  --concurrency 6
```

常用参数与环境变量：

- `--api-base <url>`（环境变量 `NEXT_PATH_LIVE_API_BASE` / `LIVE_API_BASE_URL`）：覆盖目标 API 基址，默认读取 `miniprogram/utils/config.js` 的 `API_BASE_URL`。
- `--timeout-ms <ms>`（环境变量 `LIVE_REQUEST_TIMEOUT_MS`）：单次 HTTP(S) 请求超时时间，默认 `15000`。
- `--concurrency <n>`（环境变量 `LIVE_PROFILE_CONCURRENCY`）：全部学校资料巡检时的并发批大小，默认 `6`。
- `--year <year>` / `--region <name>` / `--target-school <name>` / `--search-query <text>` / `--expected-school <name>`：覆盖回归默认年份、区域、目标校及搜索样例。
- `--fail-fast`：首个场景失败后立即中止后续场景并输出失败摘要。

### 覆盖场景与诊断语义

脚本依次执行并断言五类场景：

1. **学校列表 → 学校详情（含已有情景）**：覆盖 `current`、`projection`、`strong`、`variable` 四组排名区间导航、URL 参数编码/解码还原及详情页基础 `facts`（学校基本信息、层次/批次、录取参考）校验。
2. **目标学校详情**：从首页 `openTarget()` 导航进入目标校详情页，核对编码参数与基础 `facts` 结构。
3. **全部学校资料浏览**：校验 `band=all` 全量列表、`/data/consumer/school-directory` 目录字段与过滤项，并批量巡检全部学校详情资料。
4. **校名搜索与 URL 参数编码**：验证中文校名搜索命中预期学校，并验证含中文及特殊字符（`&`、`+`、`%`、`#`、括号）的导航与请求参数编码还原。
5. **空结果搜索**：验证不存在校名返回 HTTP 200、页面 `failed=false`、空数组及正常提示文案，不被误判为接口崩溃。

运行结束时在标准输出打印结构化 JSON 摘要（含当前 `git_commit`、`api_base`、`requests_total`、`school_samples`、各场景 `passed/failed` 状态与 `failure` 详情）。遇到网络超时、连接错误、HTTP 5xx、非预期状态码或 JSON 解析失败时，将在 `stderr` 输出清晰错误分类、目标 URL 与状态信息，并以非零退出码退出。
