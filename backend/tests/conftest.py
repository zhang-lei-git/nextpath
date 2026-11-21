"""Keep every regression run isolated from developer/production data."""
import os
import tempfile
from pathlib import Path

_test_directory = tempfile.TemporaryDirectory(prefix='nextpath-regression-')
os.environ['DATABASE_URL'] = f"sqlite+aiosqlite:///{Path(_test_directory.name) / 'test.db'}"
os.environ['UPLOAD_DIR'] = str(Path(_test_directory.name) / 'uploads')
os.environ['ALLOW_DEMO_IDENTITY'] = 'true'
