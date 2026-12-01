from __future__ import annotations
import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest

@pytest.fixture(autouse=True)
def isolated_web_store(tmp_path, monkeypatch):
    import app.main as web
    from app.storage import JobStore
    monkeypatch.setattr(web.store, 'root', tmp_path / 'web-results')
    web.store.root.mkdir()
    yield
    web.store.shutdown()
