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
