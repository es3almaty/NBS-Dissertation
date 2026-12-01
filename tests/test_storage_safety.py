"""Synthetic, isolated storage-boundary regression tests."""
import asyncio
import json
import time

import pytest

from app.storage import JobStore

VALID = '0123456789abcdef0123456789abcdef'
INVALID = ['', '.', '..', '../outside', '../../outside', '/tmp/outside',
           r'..\outside', r'C:\outside', '%2e%2e', '%252e%252e',
           'a/b', 'a\\b', 'a' * 31, 'a' * 33, 'A' * 32, 'g' * 32,
           'a' * 32 + '\n', ' ' + 'a' * 32, 'a' * 32 + '\x00',
           '０' * 32, None, 42]


@pytest.mark.parametrize('job_id', INVALID)
@pytest.mark.parametrize('operation', ['job_dir', 'create', 'save_metadata',
                                       'load_metadata', 'delete', 'schedule_expiry'])
def test_invalid_ids_never_touch_storage(tmp_path, job_id, operation):
    store = JobStore(tmp_path / 'results', 900)
    good = store.create(VALID)
    store.save_metadata(VALID, {'marker': 'keep'})
    outside = tmp_path / 'outside'
    outside.mkdir()
    sentinel = outside / 'keep.txt'
    sentinel.write_text('untouched')
    before = (good / 'job.json').read_bytes()
    with pytest.raises(ValueError):
        if operation == 'save_metadata':
            store.save_metadata(job_id, {})
        else:
            getattr(store, operation)(job_id)
    assert sentinel.read_text() == 'untouched'
    assert (good / 'job.json').read_bytes() == before
    assert list(store.root.iterdir()) == [good]
    assert not store._expiry_tasks


@pytest.mark.parametrize('target', ['outside', 'inside'])
def test_symlink_job_directory_is_rejected(tmp_path, target):
    store = JobStore(tmp_path / 'results', 900)
    destination = tmp_path / 'outside' if target == 'outside' else store.root / ('b' * 32)
    destination.mkdir()
    marker = destination / 'keep.txt'
    marker.write_text('untouched')
    (store.root / VALID).symlink_to(destination, target_is_directory=True)
    for operation in ['job_dir', 'create', 'load_metadata', 'delete', 'schedule_expiry']:
        with pytest.raises(ValueError):
            getattr(store, operation)(VALID)
    with pytest.raises(ValueError):
        store.save_metadata(VALID, {})
    assert marker.read_text() == 'untouched'


def test_normal_lifecycle_and_expiry_boundary(tmp_path, monkeypatch):
    import app.storage as storage
    clock = [1000.0]
    monkeypatch.setattr(storage.time, 'time', lambda: clock[0])
    store = JobStore(tmp_path / 'results', 900)
    store.create(VALID)
    store.save_metadata(VALID, {'value': 'synthetic'})
    assert store.load_metadata(VALID)['expires_at'] == 1900.0
    clock[0] = 1899.999
    assert store.load_metadata(VALID)['value'] == 'synthetic'
    clock[0] = 1900.0
    assert store.load_metadata(VALID) is None
    assert not (store.root / VALID).exists()
    store.delete(VALID)  # Idempotent deletion of a valid, absent result.


def test_cleanup_preserves_live_results_and_external_symlinks(tmp_path):
    store = JobStore(tmp_path / 'results', 900)
    store.create(VALID)
    store.save_metadata(VALID, {})
    for i, content in enumerate([None, 'invalid json', json.dumps({'expires_at': 0})]):
        path = store.create(f'{i + 1:032x}')
        if content is not None:
            (path / 'job.json').write_text(content)
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'job.json').write_text('invalid json')
    (store.root / ('f' * 32)).symlink_to(outside, target_is_directory=True)
    store.cleanup_expired()
    assert store.load_metadata(VALID) is not None
    assert (outside / 'job.json').read_text() == 'invalid json'
    assert all(not (store.root / f'{i:032x}').exists() for i in range(1, 4))


def test_scheduled_expiry_and_shutdown(tmp_path):
    async def scenario():
        store = JobStore(tmp_path / 'results', 0)
        store.create(VALID)
        store.schedule_expiry(VALID)
        await store._expiry_tasks[VALID]
        assert not (store.root / VALID).exists()
        assert not store._expiry_tasks
        store.create(VALID)
        store.shutdown()
        assert not store.root.exists()
    asyncio.run(scenario())


def test_schedule_without_event_loop(tmp_path):
    store = JobStore(tmp_path / 'results', 900)
    store.create(VALID)
    store.schedule_expiry(VALID)
    assert not store._expiry_tasks
