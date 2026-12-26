# NextPath 开发与部署工作流

## 仓库和分支

`main` 是可部署分支，`integration` 是 Codex 与 Claude 合并、交叉检查和集成测试分支。日常修改分别在带有执行者前缀的任务分支上进行，例如 `codex/data-release-audit` 和 `claude/data-release-audit`。

两个执行者使用独立 worktree。一个 worktree 只对应一个分支，禁止在同一目录交替切换分支或同时运行两个开发任务。

```text
/Users/zhanglei/Documents/NextPath-workspace/NextPath        主仓库工作区
/Users/zhanglei/Documents/NextPath-workspace/NextPath-codex  Codex worktree
/Users/zhanglei/Documents/NextPath-workspace/NextPath-claude Claude worktree
```

推荐流程如下。

1. 从 `integration` 创建任务分支。
2. 在对应 worktree 中开发并提交小步变更。
3. 由另一位执行者审查 diff、输入输出契约、数据口径和测试覆盖。
4. 将两个任务分支合并到 `integration`。
5. 在 `integration` 运行后端、前端逻辑、迁移和冒烟测试。
6. 验收通过后合并到 `main`，记录部署提交号。

生产部署只从 `main` 的明确提交执行。线上代码目录 `/opt/nextpath-api` 当前不是 Git checkout，因此部署必须生成文件哈希清单，并在替换代码前备份线上代码、SQLite 数据库和上传文件。

## 本地数据隔离

每个 worktree 使用自己的测试数据库。不要让两个 worktree 共享 `backend/var/nextpath.db`，也不要把线上 `/var/lib/nextpath/nextpath.db` 复制进 Git 工作区。学生资料、报告样本、QA 截图和本地生成文件默认保留在工作区外或由 `.gitignore` 排除。

运行自动化回归时，`scripts/run_regression_gate.sh` 与 `backend/tests/conftest.py` 会将 `NEXTPATH_DATA_DIR`、`DATABASE_URL`、`UPLOAD_DIR` 与 `NEXT_PATH_ADMIN_DATA_DIR` 强制指向本次运行的独立临时目录，确保不读写线上数据库、共享 worktree 数据库或上传文件。

## 合并前检查

优先运行统一离线回归门禁脚本（与 `.github/workflows/ci.yml` 中的 CI 门禁一致）：

```bash
./scripts/run_regression_gate.sh
```

该脚本按顺序固化了以下全部离线检查，并在任一项失败时返回非零退出码阻断后续步骤：

```bash
cd backend
.venv/bin/python -m pytest --tb=short
node scripts/test_miniprogram_logic.js
node scripts/test_entry_result_flow.js
node scripts/test_guest_onboarding.js
node scripts/test_timeline_share.js
node scripts/test_school_navigation.js
node scripts/test_admin_initialization.js
cd ..
node --test miniprogram-tests/*.test.js
git diff --check && git diff --cached --check
```

公网线上验收脚本（例如 `backend/scripts/test_live_school_pages.js`）及依赖线上 `/var/lib/nextpath/nextpath.db` 的生产检查脚本不纳入离线门禁，详细边界见 [docs/testing/regression-gate.md](testing/regression-gate.md)。

涉及数据库结构时，先在临时数据库执行 Alembic 升级并验证回退策略，再安排线上迁移。代码回滚和 SQLite 数据回滚必须分别确认。
