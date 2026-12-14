"""Token counts from recorded responses, independent of task success."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path


TOKEN_FIELDS = ('input', 'output', 'cache_read', 'cache_write')


def _dict(value):
    return value if isinstance(value, dict) else {}


def _name(value):
    return value if isinstance(value, str) and 0 < len(value) <= 256 else 'unknown'


def _tokens(u):
    """Return disjoint token buckets. OpenAI prompt usage already includes cache hits."""
    inclusive = 'prompt_tokens' in u or 'input_tokens_details' in u
    details = _dict(u.get('prompt_tokens_details') or u.get('input_tokens_details'))
    inp = u.get('inputTokens', u.get('input', u.get('input_tokens', u.get('prompt_tokens'))))
    out = u.get('outputTokens', u.get('output', u.get('output_tokens', u.get('completion_tokens'))))
    read = u.get('cacheReadTokens', u.get('cacheRead', u.get('cache_read_input_tokens',
            details.get('cached_tokens', u.get('prompt_cache_hit_tokens', 0)))))
    write = u.get('cacheWriteTokens', u.get('cacheWrite', u.get('cache_creation_input_tokens',
             details.get('cache_write_tokens', 0))))
    if any(type(n) is not int or n < 0 for n in (inp, out, read, write)):
        return None
    if inclusive:
        inp -= read + write
    total = inp + out + read + write
    declared = u.get('totalTokens', u.get('total_tokens', total))
    # Pi/dsh may emit an all-zero placeholder when the provider omitted usage.
    if inp < 0 or not total or type(declared) is not int or declared != total:
        return None
    return (inp, out, read, write)


def _records(events):
    """One row per response. No turn/session rollups, result echoes or stream deltas."""
    seen = set()
    starts, observed, results, detailed = {}, set(), {}, set()
    for event in events:
        data = _dict(event.get('data'))
        kind = event.get('type')
        attempt = (event.get('run_id'), event.get('agent_id'), event.get('invocation_id'),
                   event.get('attempt_id') or data.get('attempt_id'))
        if kind == 'harness.started':
            starts[attempt] = event
        if kind == 'harness.ended' and data.get('reason') == 'cancelled_before_start':
            starts.pop(attempt, None)  # The process was never launched.
        if kind == 'runtime.event' and event.get('source') == 'command':
            data = _dict(data.get('event'))
            if data.get('type') == 'result':
                results[attempt] = (event, data)
                continue
            if data.get('type') != 'usage':
                continue
            detailed.add(attempt)
        elif kind != 'message.output':
            continue
        identity = (event.get('run_id'), event.get('event_id'))
        if event.get('source') == 'dsh' and event.get('source_seq') is not None:
            identity = (*attempt, 'dsh', event['source_seq'])
        if identity in seen:
            continue
        if identity[-1] is not None:
            seen.add(identity)
        observed.add(attempt)
        yield event, data
    for attempt, result in results.items():
        if attempt not in detailed:
            observed.add(attempt)
            yield result
    for attempt in starts.keys() - observed:
        yield starts[attempt], None


class _Totals:
    def __init__(self):
        self.records = self.missing_attempts = self.metered = 0
        self.tokens = [0] * len(TOKEN_FIELDS)

    def add(self, missing, tokens):
        if missing:
            self.missing_attempts += 1
            return
        self.records += 1
        if tokens:
            self.metered += 1
            for i, value in enumerate(tokens):
                self.tokens[i] += value

    def snapshot(self):
        return dict(records=self.records, metered=self.metered,
                    missing_attempts=self.missing_attempts,
                    **{key + '_tokens': value if self.metered else None
                       for key, value in zip(TOKEN_FIELDS, self.tokens)},
                    total_tokens=sum(self.tokens) if self.metered else None)


def summarize(events, *, partial=False):
    totals = _Totals()
    groups = {kind: defaultdict(_Totals) for kind in ('agent', 'model', 'task')}
    for event, data in _records(events):
        missing = data is None
        data = data or {}
        message = _dict(data.get('message'))
        origin = _dict(message.get('source'))
        u = _dict(data.get('usage') or message.get('usage'))
        provider = _name(data.get('provider') or origin.get('provider') or u.get('provider'))
        model = _name(data.get('model') or origin.get('model') or u.get('model'))
        if event.get('source') == 'dsh' and provider == 'unknown':
            provider = 'deepseek-official'
        tokens = _tokens(u)
        for group in (totals, groups['agent'][_name(event.get('agent_id'))],
                      groups['model'][f'{provider}/{model}'],
                      groups['task'][_name(event.get('platform_task_id'))]):
            group.add(missing, tokens)
    partial = partial or not totals.records or bool(totals.missing_attempts) or totals.metered < totals.records
    return {'partial': partial, **totals.snapshot(),
            **{'by_' + k: {name: group.snapshot() for name, group in sorted(rows.items())}
               for k, rows in groups.items()}}


def save_usage(directory, events, *, partial=False):
    """Persist token counts for the web UI, CLI and batch summaries."""
    from trulab.observability.export import atomic_json
    directory = Path(directory)
    partial = partial or any(e.get('type') == 'harness.stream_ended'
                             and not _dict(e.get('data')).get('complete') for e in events)
    usage = {'run_id': directory.name, **summarize(events, partial=partial)}
    atomic_json(directory / 'usage.json', usage)
    return usage
