"""Display-only school information from the legacy volunteer directory."""
import json
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def legacy_school_details():
    path = Path(__file__).with_name('reference') / 'legacy-school-details.json'
    return json.loads(path.read_text(encoding='utf-8'))


def legacy_school(name, code=None, campus=None):
    matches = [row for row in legacy_school_details()
               if row['name'] == name and (not code or row['code'] == code)
               and (not campus or (row.get('campus') or '本部') == campus)]
    return matches[0] if len(matches) == 1 else None


def school_districts(values):
    from app.services.commuter_zone import XIAN_COMMUTER_ZONES
    priority = list(XIAN_COMMUTER_ZONES)
    return sorted(set(filter(None, values)),
                  key=lambda name: (priority.index(name) if name in priority else len(priority), name))
