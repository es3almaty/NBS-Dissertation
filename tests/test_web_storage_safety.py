"""HTTP boundary and synthetic end-to-end checks; no student records."""
import io
from pathlib import Path
from urllib.parse import quote

import pytest
from docx import Document
from fastapi.testclient import TestClient

import app.main as web
from app.i18n import get_text
from dissertation_formatter.integrity_guard import verify_content_integrity
from tests.fixtures import build_base

VALID = '0123456789abcdef0123456789abcdef'

@pytest.mark.parametrize('identifier', [
    '%2e', '%2e%2e', '%2e%2e%2foutside', '%252e%252e',
    '%2Ftmp%2Foutside', '..%5Coutside', 'C%3A%5Coutside',
    'a' * 31, 'a' * 33, 'A' * 32, 'g' * 32,
    'a' * 32 + '%0A', 'a' * 32 + '%00', '%20' + 'a' * 32,
    quote('０' * 32), 'bad-id', '',
])
@pytest.mark.parametrize('route', ['result', 'download', 'delete'])
def test_malformed_http_ids_leave_all_files_untouched(tmp_path, identifier, route):
    with TestClient(web.app) as client:
        good = web.store.create(VALID)
        web.store.save_metadata(VALID, {'marker': 'keep'})
        before = (good / 'job.json').read_bytes()
        outside = tmp_path / 'outside'
        outside.mkdir()
        (outside / 'keep.txt').write_text('untouched')
        # An invalid request must not even trigger expiry cleanup.
        old = web.store.create('b' * 32)
        url = f'/{route}/{identifier}' + ('/report' if route == 'download' else '')
        response = (client.post(url, follow_redirects=False) if route == 'delete'
                    else client.get(url, follow_redirects=False))
        assert response.status_code == 404
        assert response.headers['cache-control'] == 'no-store, max-age=0'
        assert (good / 'job.json').read_bytes() == before
        assert old.is_dir()
        assert (outside / 'keep.txt').read_text() == 'untouched'


@pytest.mark.parametrize('language', ['en', 'ru', 'kk'])
@pytest.mark.parametrize('status,options', [
    ('READY', {}),
    ('CONDITIONAL', {'contents': False, 'summary': False}),
    ('RESUBMIT', {'contents': False, 'summary': False, 'annotations': False}),
])
def test_synthetic_workflow(tmp_path, monkeypatch, language, status, options):
    source = build_base(tmp_path / 'synthetic.docx', **options)
    original = source.read_bytes()
    workdirs = []
    real_mkdtemp = web.tempfile.mkdtemp
    def tracked_mkdtemp(*args, **kwargs):
        if kwargs.get('prefix') == 'narxoz-upload-':
            kwargs['dir'] = tmp_path
            result = real_mkdtemp(*args, **kwargs)
            workdirs.append(Path(result))
            return result
        return real_mkdtemp(*args, **kwargs)
    monkeypatch.setattr(web.tempfile, 'mkdtemp', tracked_mkdtemp)
    with TestClient(web.app) as client:
        assert get_text(language)['title'] in client.get(f'/?lang={language}').text
        response = client.post('/process', data={'language': language}, files={
            'dissertation': ('synthetic.docx', original,
                            'application/vnd.openxmlformats-officedocument.wordprocessingml.document')
        }, follow_redirects=False)
        assert response.status_code == 303
        job_id = response.headers['location'].split('/result/')[1].split('?')[0]
        meta = web.store.load_metadata(job_id)
        assert meta['status'] == status
        assert meta['language'] == language
        assert meta['expires_at'] - meta['created_at'] == pytest.approx(web.store.ttl_seconds, abs=0.1)
        page = client.get(response.headers['location'])
        assert page.status_code == 200
        key = {'READY': 'result_ready', 'CONDITIONAL': 'result_conditional',
               'RESUBMIT': 'result_resubmit'}[status]
        assert get_text(language)[key] in page.text
        report = client.get(f'/download/{job_id}/report')
        assert report.status_code == 200
        assert Document(io.BytesIO(report.content)).paragraphs
        formatted = client.get(f'/download/{job_id}/formatted')
        if status == 'RESUBMIT':
            assert formatted.status_code == 404
        else:
            assert formatted.status_code == 200
            output = tmp_path / 'downloaded.docx'
            output.write_bytes(formatted.content)
            assert verify_content_integrity(source, output).passed
        assert source.read_bytes() == original
        assert workdirs and all(not path.exists() for path in workdirs)
        files = {p.name for p in web.store.job_dir(job_id).iterdir()}
        assert files == {'job.json'} | {r['path'] for r in meta['files'].values()}
        assert client.post(f'/delete/{job_id}', data={'language': language},
                           follow_redirects=False).status_code == 303
        assert not web.store.job_dir(job_id).exists()
        assert client.get(f'/result/{job_id}?lang={language}').status_code == 410
        assert client.get(f'/download/{job_id}/report').status_code == 404
    assert not web.store.root.exists()


def test_integrity_failure_releases_no_results(tmp_path, monkeypatch):
    from dissertation_formatter.integrity_guard import ContentIntegrityError
    def reject(*args, **kwargs):
        raise ContentIntegrityError('synthetic integrity failure')
    monkeypatch.setattr(web, 'audit_document', reject)
    source = build_base(tmp_path / 'synthetic.docx')
    with TestClient(web.app) as client:
        response = client.post('/process', data={'language': 'en'}, files={
            'dissertation': ('synthetic.docx', source.read_bytes())})
        assert response.status_code == 500
        assert get_text('en')['integrity_error'] in response.text
        assert not list(web.store.root.iterdir())
