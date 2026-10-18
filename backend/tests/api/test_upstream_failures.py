import json

from changhoon_review import crew, full_pipeline
from atech_review import integrated_run


def test_failed_evidence_is_not_reported_as_normal_pending(tmp_path, monkeypatch):
    def prepared(*, run_dir, **kwargs):
        run_dir.mkdir()
        (run_dir / 'handoffs').mkdir()
        (run_dir / 'handoffs' / 'SCR-SYNTHETIC.json').write_text('{}')
        for name, content in {
            '02_screening_result.json': {'cases': [{'case_id': 'SCR-SYNTHETIC'}]},
            '03_evidence_results.json': [{'case_id': 'SCR-SYNTHETIC', 'processing_status': 'Failed',
                                         'failure_reason': 'invalid document reference'}],
            '04_calculation_results.json': [{'case_id': 'SCR-SYNTHETIC', 'processing_status': 'Skipped'}],
        }.items():
            (run_dir / name).write_text(json.dumps(content), encoding='utf-8')

    calls = []

    def no_review(*args, **kwargs):
        calls.append(args)
        raise AssertionError('A failed extraction must not reach Accounting or Control')

    monkeypatch.setattr(integrated_run, 'run_integrated', prepared)
    monkeypatch.setattr(crew, 'run_review_package', no_review)
    monkeypatch.setattr(full_pipeline, '_JOBS', {'validation-test': {}})
    full_pipeline._run_full_pipeline('validation-test', full_pipeline.FullRunRequest(),
                                     output_dir=tmp_path / 'result')
    result = full_pipeline.get_full_run('validation-test')
    assert result['status'] == 'CompletedWithFailures'
    assert len(result['results']) == 1
    assert calls == []
    assert result['results'][0]['error'] == 'ValueError'
    assert 'upstream processing failed' in result['results'][0]['error_detail']
    assert result['results'][0]['status'] == 'Failed'
    assert result['results'][0]['risk'] is None
    assert result['results'][0]['control'] == 'NotRun'
    files = list((tmp_path / 'result' / 'agent_reviews').glob('*.json'))
    assert [p.name for p in files] == ['SCR-SYNTHETIC.error.json']
