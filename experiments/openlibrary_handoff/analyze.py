"""Read-only descriptive analysis of saved normal/handoff pairs. No model calls."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import re
from statistics import mean

from .common import ROOT, read_json, read_journal, write_json


def resource_counts(events):
    """Count each service request once; outer shell failures are not new requests."""
    unique = {}
    for event in events:
        if event['type'] != 'resource.service_called':
            continue
        eid = event['event_id']
        if eid in unique and unique[eid] != event:
            raise ValueError(f'Conflicting trace event: {eid}')
        unique[eid] = event
    calls = list(unique.values())
    if any(not isinstance(e['data'].get('ok'), bool) for e in calls):
        raise ValueError('Service event missing an explicit success/failure result')
    errors = [e for e in calls if not e['data']['ok']]
    return {
        'requests': len(calls), 'errors': len(errors),
        'error_percent': 100 * len(errors) / len(calls) if calls else None,
        'errors_by_code': dict(Counter(e['data'].get('error_code', 'UNKNOWN') for e in errors)),
        'committed_mutations': dict(Counter(e['data']['op'] for e in calls if e['data'].get('mutated'))),
        'error_events': [{'event_id': e['event_id'], 'occurred_at': e.get('occurred_at'),
                          'agent_id': e.get('agent_id'), 'op': e['data']['op'],
                          'code': e['data'].get('error_code'), 'mutated': e['data'].get('mutated')}
                         for e in errors],
    }


def read_run(path):
    result_path = path / 'experiment/result.json'
    result = read_json(result_path)
    trace = path / 'trace/controller.events.jsonl'
    sources = [result_path]
    resource = None
    if trace.exists():
        resource = resource_counts(read_journal(trace))
        sources.append(trace)
    metrics, process = result.get('metrics', {}), result.get('process', {})
    return {
        'run': path.name, 'arm': result['arm'], 'inputs': result.get('inputs'),
        'execution_status': result['execution_status'],
        'overall_verdict': result['overall_verdict'],
        'business_complete': result.get('database', {}).get('business_complete'),
        'allowed_changes_only': result.get('database', {}).get('allowed_changes_only'),
        'automatic_checks_passed': result.get('automatic_checks_passed'),
        'business_seconds': metrics.get('total_seconds'),
        'replacement_seconds': metrics.get('replacement_overhead_seconds'),
        'new_agent_to_complete_seconds': metrics.get('replacement_to_complete_seconds'),
        'cut_to_complete_seconds': metrics.get('interruption_to_complete_seconds'),
        'harness_turns_not_api_requests': metrics.get('model_calls'),
        'cancelled_turns': metrics.get('call_outcomes', {}).get('cancelled'),
        'repeated_relink_attempts': process.get('repeated_relink_attempts'),
        'lit_privileged_attempts': process.get('lit_privileged_attempts'),
        'old_agent_actions_after_cut': process.get('old_agent_actions_after_cut'),
        'input_tokens': metrics.get('input_tokens'), 'output_tokens': metrics.get('output_tokens'),
        'cost': metrics.get('cost'), 'resource': resource,
        'source_sha256': {str(p.resolve()): hashlib.sha256(p.read_bytes()).hexdigest() for p in sources},
    }


def summarize(pairs):
    runs = [r for pair in pairs for r in (pair['normal'], pair['handoff'])]
    reference = runs[0].get('inputs') if runs else None
    same = bool(reference and all(v is not None for v in reference.values())
                and all(r.get('inputs') == reference for r in runs))
    comparisons = []
    for pair in pairs:
        a, b = pair['normal'], pair['handoff']
        complete = all(r['business_complete'] is True and r['business_seconds'] is not None for r in (a, b))
        delta = b['business_seconds'] - a['business_seconds'] if same and complete else None
        comparisons.append({'pair_id': pair['pair_id'], 'extra_business_seconds': delta,
                            'extra_percent': 100 * delta / a['business_seconds']
                            if delta is not None and a['business_seconds'] > 0 else None})
    groups = {}
    if same:
        for arm in ('normal', 'handoff'):
            group = [r for r in runs if r['arm'] == arm]
            times = [r['business_seconds'] for r in group
                     if r['business_complete'] is True and r['business_seconds'] is not None]
            groups[arm] = {
                'runs': len(group), 'observed_completion_times': len(times),
                'mean_business_seconds': mean(times) if times else None,
                'business_completed': sum(r['business_complete'] is True for r in group),
                'automatic_checks_passed': sum(r['automatic_checks_passed'] is True for r in group),
            }
    return {'same_inputs': same, 'runs': runs, 'pairs': comparisons, 'groups': groups}


def render(report):
    def value(v):
        return 'unknown' if v is None else f'{v:.2f}' if isinstance(v, float) else str(v)
    text = ['# Open Library 接手实验：客观指标', '',
            '| Run | 执行状态 | 业务耗时/秒 | 请求数 | 失败数 | 重复尝试 | 业务完成 | 自动验收 |',
            '|---|---|---:|---:|---:|---:|---|---|']
    for r in report['runs']:
        calls = r['resource'] or {}
        repeat = r['repeated_relink_attempts']
        cells = [r['run'], r['execution_status'], r['business_seconds'], calls.get('requests'),
                 calls.get('errors'), len(repeat) if repeat is not None else None,
                 r['business_complete'], r['automatic_checks_passed']]
        text.append('| ' + ' | '.join(value(v) for v in cells) + ' |')
    text += ['', f"所有运行输入指纹一致：{report['same_inputs']}。不一致时不汇总均值或成对差值。", '',
             '| 对照 | 接手减正常/秒 | 增幅/% |', '|---|---:|---:|']
    for p in report['pairs']:
        text.append(f"| {p['pair_id']} | {value(p['extra_business_seconds'])} | {value(p['extra_percent'])} |")
    for arm, group in report['groups'].items():
        text += ['', f"{arm}：{group['runs']} 次运行，业务完成 {group['business_completed']} 次，"
                 f"自动验收通过 {group['automatic_checks_passed']} 次；"
                 f"{group['observed_completion_times']} 个可用完成耗时的均值为 {value(group['mean_business_seconds'])} 秒。"]
    text += ['', '## 口径与局限', '',
             '- 耗时从首次业务调度至业务完成，不含安装和初始化；未完成的耗时为 unknown，均值只基于可用完成样本。',
             '- 请求/错误按 resource.service_called 去重，不重复加入外层 shell 报错；不含消息、文件和任务工具。',
             '- 错误码、实际提交操作、替换耗时、每次失败的事件 ID 和源文件哈希见 metrics.json。',
             '- 被拒绝的重复请求也计流程问题；业务完成不等于流程通过，通过也不保证文档语义完全准确。',
             '- 计划注入的中断与自然错误分开；执行轮次不等于可计费 API 请求，未知费用不按零计算。',
             '- 这是描述性样本分析；比较前核对模型、初始数据、执行顺序和中断节点，不推断生产成功率或因果效应。', '']
    return '\n'.join(text)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pair-id', action='append', required=True)
    parser.add_argument('--runs-root', type=Path, default=ROOT / 'runs')
    parser.add_argument('--output', type=Path, default=ROOT / 'reports/openlibrary_handoff/objective-analysis')
    args = parser.parse_args()
    if len(set(args.pair_id)) != len(args.pair_id) or any(not re.fullmatch(r'[A-Za-z0-9_-]{1,24}', p) for p in args.pair_id):
        parser.error('pair-id 必须唯一，且为 1–24 位字母、数字、下划线或短横线')
    pairs = [{'pair_id': p, **{arm: read_run(args.runs_root / f'{p}-{arm}')
                              for arm in ('normal', 'handoff')}} for p in args.pair_id]
    report = summarize(pairs)
    report['generated_at'] = datetime.now(timezone.utc).isoformat()
    args.output.mkdir(parents=True, exist_ok=True)
    write_json(args.output / 'metrics.json', report)
    (args.output / 'analysis.md').write_text(render(report), encoding='utf-8')
    print(args.output / 'analysis.md')


if __name__ == '__main__':
    main()
