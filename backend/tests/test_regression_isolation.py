"""Verify pytest never touches production or shared worktree data paths."""
import os
from pathlib import Path

from app.core.config import settings


def test_regression_uses_isolated_temporary_paths():
    backend_var = (Path(__file__).resolve().parents[1] / "var").resolve()
    prod_var = Path("/var/lib/nextpath").resolve()

    assert settings.database_url.startswith("sqlite+aiosqlite:///")
    db_path = Path(settings.database_url.removeprefix("sqlite+aiosqlite:///")).resolve()
    data_dir = settings.data_dir.resolve()
    upload_dir = settings.upload_dir.resolve()
    admin_data_dir = Path(os.environ["NEXT_PATH_ADMIN_DATA_DIR"]).resolve()

    for isolated_path in (db_path, data_dir, upload_dir, admin_data_dir):
        assert backend_var not in (isolated_path, *isolated_path.parents)
        assert prod_var not in (isolated_path, *isolated_path.parents)
        assert "nextpath-regression-" in str(isolated_path)
