"""Runtime-reported evidence is separate from authoritative environment events."""


def observe_runtime_event(trace, raw, meta, attempt_id, kind, session_id=None):
    event_type = raw.get('type')
    data = {'runtime_kind': kind, 'attempt_id': attempt_id,
            'observation_semantics': 'runtime_reported_at_adapter_receipt'}
    if event_type == 'observer/stream_ended':
        name = 'harness.stream_ended'
        data.update(raw.get('data', {}))
    elif kind == 'pi' and event_type in ('tool_execution_start', 'tool_execution_end'):
        name = 'tool.called' if event_type.endswith('start') else 'tool.returned'
        data.update(callId=raw.get('toolCallId'), name=raw.get('toolName'), input=raw.get('args'))
        if event_type == 'tool_execution_end':
            data['message'] = {**(raw.get('result') or {}), 'isError': raw.get('isError') is True}
    elif kind == 'pi' and event_type == 'message_end':
        message = raw.get('message') or {}
        if message.get('role') != 'assistant': return
        name = 'message.output'
        data.update(content=message.get('content'), usage=message.get('usage'), stop_reason=message.get('stopReason'),
                    provider=message.get('provider'), model=message.get('model'))
    elif kind == 'pi' and event_type in ('turn_start', 'turn_end'):
        name = 'agent.turn_started' if event_type == 'turn_start' else 'agent.turn_ended'
    else:
        # A custom process cannot manufacture environment-side success by naming an event.
        name = 'runtime.event'
        data['event'] = raw
    trace.emit(name, **meta, source=kind, session_id=session_id, data=data)
