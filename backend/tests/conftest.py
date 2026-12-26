"""Keep every regression run isolated from developer/production data."""
import os
import tempfile
from pathlib import Path

_test_directory = tempfile.TemporaryDirectory(prefix='nextpath-regression-')
_test_root = Path(_test_directory.name)
os.environ['NEXTPATH_DATA_DIR'] = str(_test_root / 'data')
os.environ['DATABASE_URL'] = f"sqlite+aiosqlite:///{_test_root / 'test.db'}"
os.environ['UPLOAD_DIR'] = str(_test_root / 'uploads')
os.environ['NEXT_PATH_ADMIN_DATA_DIR'] = str(_test_root / 'admin-data')
os.environ['ALLOW_DEMO_IDENTITY'] = 'true'
