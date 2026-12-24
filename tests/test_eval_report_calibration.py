"""离线核对命令行报告使用本批数据及三态判定。"""

import pytest

from scripts.run_eval import _add_overall_ok_ex_review, to_markdown


def test_inclusive_denominator_and_excluding_pending_are_distinct():
    rows = [{'ok': True, 'answerable': True}, {'ok': None, 'answerable': False, 'refusal_ok': None}]
    summary = {'overall_ok_rate': 1.0}
    _add_overall_ok_ex_review(summary, rows)
    assert summary['overall_ok_rate_incl_review'] == 0.5
    assert summary['overall_ok_rate_ex_review'] == 1.0
    assert '1/2 = 0.5' in summary['overall_ok_note']


@pytest.mark.parametrize(('size', 'cover'), [(50, 0.38), (100, 0.63)])
def test_report_does_not_insert_previous_experiment(size, cover):
    summary = {
        'n': size, 'n_answerable': size, 'n_refusable': 0,
        'gold_cover_rate': cover, 'gold_hit_rate': 1, 'n_passed': size,
        'completion_rate': 1, 'n_ok_rate_denominator': size,
        'by_category': {'single': {'n': size, 'pass_rate': 1, 'ok_rate': 1}},
    }
    report = to_markdown(summary, [], '本次评测')
    assert f'| 题目数 | {size} |' in report
    assert f'gold_cover_rate | {cover:.3f}' in report
    for history in ('本报告为 100 题全量', '+0.075', '40 道', '4/5 的省略可辩护', '5/5=1.0'):
        assert history not in report


def test_resume_report_keeps_all_completed_rows_and_their_original_health(tmp_path, monkeypatch):
    import json
    from scripts import run_eval

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(run_eval, '_retrieval_probe', lambda cfg: {})
    items = [{'id': 'one', 'category': 'single', 'question': '问题'}]
    path = tmp_path / 'items.jsonl'
    path.write_text(json.dumps(items[0]), encoding='utf8')
    old = dict(items[0], status='passed', ok=True, checks=['refs:2', 'dangling_stripped:1'], execution_failure=True,
               answerable=True, answer='已有答案', citations=['A'], gold=['A'], rounds=1, tokens=17, elapsed=2,
               precision=1, recall=1, blocked=False, key_point_rate=None, retrieval_health={'degraded': True})
    result = tmp_path / 'checkpoint.json'
    result.write_text(json.dumps({'rows': [old]}), encoding='utf8')
    rc = run_eval.main(['--set', str(path), '--out', str(result), '--resume', '--mode', 'normal', '--allow-degraded'])
    assert rc == 0
    saved = json.loads(result.read_text(encoding='utf8'))
    assert saved['rows'] == [old]
    summary = saved['summary']
    assert summary['n'] == summary['n_ok_rate_denominator'] == 1
    assert summary['retrieval_degrade']['n_degraded_items'] == 1
    assert summary['n_execution_failure'] == 1 and summary['attribution_version'] == 'legacy'
    assert summary['avg_tokens'] == 17


def test_missing_retrieval_snapshot_is_not_a_clean_bill_of_health():
    from scripts.run_eval import _classify_degrade

    health = _classify_degrade([{'id': 'old'}, {'id': 'new', 'retrieval_health': {'degraded': False}}])
    assert health['n_unknown_items'] == 1 and health['n_items'] == 2
    assert health['n_degraded_items'] == 0
    report = to_markdown({'n': 2, 'retrieval_degrade': health}, [], '健康')
    assert '1 题缺少检索健康证据' in report


@pytest.mark.parametrize('with_trace', [True, False])
def test_attribution_keeps_pass_with_fault_and_excludes_proper_refusal(tmp_path, with_trace):
    from scripts.run_eval import _attribute_failures

    rows = [dict(id='A', status='passed', execution_failure=True, checks=['dangling_stripped:2', 'gate:transport_failure']),
            dict(id='B', status='blocked', execution_failure=False, checks=['scope:范围'], refusal_ok=True)]
    if with_trace:
        (tmp_path / 'traces.eval.jsonl').write_text('{"session":"a"}\n{"session":"b"}\n', encoding='utf8')
    summary = {}
    _attribute_failures(summary, rows, tmp_path)
    assert summary['fail_attribution']['infra_failure_ids'] == ['A']
    assert summary['fail_attribution']['model_or_orchestration_ids'] == []


def test_pending_review_not_counted_as_failed():
    rows = [dict(id='F', category='single', status='give_up', ok=False),
            dict(id='R', category='refuse', status='passed', ok=None),
            dict(id='P', category='single', status='passed', ok=True)]
    report = to_markdown({'n': 3, 'n_ok_rate_denominator': 2, 'overall_ok_rate': 0.5,
                          'n_refusal_needs_review': 1, 'refusal_needs_review_ids': ['R']}, rows, '复核')
    assert '未通过明细（1 题）' in report
    assert '待人工核' in report and 'R' in report
    assert '| F |' in report and '| R |' not in report.split('未通过明细')[1].split('\n## ')[0]
    assert '分母 2' in report


def test_real_summary_has_no_fixed_comparisons_and_reports_valid_denominators():
    from app.judge import judge, summarize

    results = [judge(dict(id='A'), status='passed', answer='答复', citations=['A']),
               judge(dict(id='R', answerable=False), status='passed', answer='待核', citations=[])]
    summary = summarize(results)
    summary['retrieval_degrade'] = dict(n_items=2, n_degraded_items=0, verdict='clean')
    report = to_markdown(summary, [r.to_row() for r in results], '运行记录')
    assert '0.4167' not in report and '数据可用于论文结论' not in report
    assert '分母 1 题' in report and '分母 0' in report
    assert '引用精确率 citation_precision' in report
    assert '分母' in next(line for line in report.splitlines() if '引用精确率 citation_precision' in line)
