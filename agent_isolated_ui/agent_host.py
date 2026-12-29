"""Reenter the same project Agent after a relay interruption."""
import asyncio
import http.client
import json
import time
from contextlib import closing

import httpx
from openai import APIConnectionError, APIError, APIStatusError


MAX_CONSECUTIVE_REENTRIES = 10
MAX_BACKOFF_SECONDS = 60
PERMANENT_RELAY_ERRORS = {'insufficient_quota', 'billing_hard_limit_reached', 'billing_not_active', 'invalid_api_key'}
TEMPORARY_RELAY_ERRORS = {'server_error', 'service_unavailable', 'temporarily_unavailable', 'overloaded',
                          'overloaded_error', 'rate_limit_exceeded', 'timeout'}


class RecoveryBlocked(ValueError):
    """The same run is preserved after the consecutive outage limit."""


def _exception_chain(exc):
    seen=set()
    while exc is not None and id(exc) not in seen:
        yield exc
        seen.add(id(exc))
        exc=exc.__cause__ or exc.__context__


def transport_failure(exc):
    for exc in _exception_chain(exc):
        if isinstance(exc, (APIConnectionError, httpx.TransportError, ConnectionError, TimeoutError,
                            http.client.IncompleteRead, asyncio.IncompleteReadError)):
            return type(exc).__name__
        if isinstance(exc, (APIStatusError, httpx.HTTPStatusError)):
            status = exc.response.status_code
            if status == 429:
                if isinstance(exc, APIStatusError):
                    code = exc.code or exc.type
                else:
                    try:
                        body = exc.response.json()
                        error = body.get('error', {}) if isinstance(body, dict) else {}
                        code = (error.get('code') or error.get('type')) if isinstance(error, dict) else None
                    except (ValueError, httpx.ResponseNotRead):
                        code = None
                if isinstance(code, str) and code in PERMANENT_RELAY_ERRORS:
                    return None
            if status in (408, 429) or 500 <= status <= 599:
                return f'{type(exc).__name__} {status}'
        elif isinstance(exc, APIError):
            code = exc.code or exc.type
            if isinstance(code, str) and code in PERMANENT_RELAY_ERRORS:
                return None
            if ((isinstance(code, str) and code in TEMPORARY_RELAY_ERRORS)
                    or 'model service is temporarily unavailable' in exc.message.casefold()):
                return 'TemporaryRelayStreamError'
        if isinstance(exc, ValueError) and str(exc) in (
                'No generations found in stream.', 'No generation chunks were returned'):
            return 'IncompleteStream'
    return None


def _target(step):
    return step.get('episode_id'), step.get('stage'), step.get('segment_id', '')


def _journal(connect, pid, rid):
    completed = set()
    pending = None
    legacy_decision = False
    with closing(connect()) as conn:
        table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='director_events'").fetchone()
        if table is None:
            return completed, pending
        events = conn.execute("""SELECT kind,body FROM director_events WHERE project_id=? AND run_id=?
            AND kind IN ('start','resume','decision','outcome','step_started','step_finished','step_readback')
            ORDER BY id""", (pid, rid))
        for kind, body in events:
            event = json.loads(body)
            if kind == 'step_started':
                if not pending or _target(event) == _target(pending):
                    pending = event
                legacy_decision = False
            elif kind == 'decision' and event.get('tool') == 'perform_step' and not event.get('explicit_step_journal'):
                if not pending or _target(event['args']) == _target(pending):
                    pending = {**event['args'], 'observed_version': event.get('observed_version')}
                    legacy_decision = True
            elif kind in ('start', 'resume', 'decision'):
                legacy_decision = False
            elif kind == 'outcome' and event.get('tool') == 'perform_step' and legacy_decision:
                pending = None
                legacy_decision = False
            elif kind == 'step_finished' and pending and _target(event) == _target(pending):
                pending = None
            elif kind == 'step_readback' and event.get('ok'):
                target = _target(event)
                completed.add(target)
                if pending and target == _target(pending):
                    pending = None
    return completed, pending


def _record(connect, pid, rid, kind, evidence):
    with closing(connect()) as conn, conn:
        conn.execute("INSERT INTO director_events(project_id,run_id,kind,body) VALUES(?,?,?,?)",
                     (pid, rid, kind, json.dumps(evidence, ensure_ascii=False)))


def _reentry(rid, pending, reason, attempt, consecutive, prior_response):
    evidence = {'previous_run_id': rid, 'transport_exception': reason, 'prior_response': prior_response,
                'connection_attempt': attempt, 'consecutive_reentries': consecutive}
    if pending:
        evidence.update(zip(('episode_id', 'stage', 'segment_id'), _target(pending)))
        evidence['pending_step'] = pending
    return evidence


def drive(pid,rid,notify,model_factory=None,on_disconnect=None,after_step=None,*,library_mapping_enabled=False,restarting=False):
    if __package__:
        from . import director, server
    else:
        import director
        import server

    completed, pending = _journal(server.connect, pid, rid)
    recovery = _reentry(rid, pending, 'PreviousEntryInterrupted', 1, 0, 'unknown') if pending or restarting else None
    consecutive = 0
    total = 0
    while True:
        try:
            return director.run(pid,rid,notify,recovery_event=recovery,model_factory=model_factory,after_step=after_step,
                                library_mapping_enabled=library_mapping_enabled)
        except Exception as exc:
            reason=transport_failure(exc)
            if not reason:
                raise
            readbacks, pending = _journal(server.connect, pid, rid)
            if readbacks - completed:
                consecutive = 0
                completed.update(readbacks)
            before_send = any(isinstance(cause, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))
                              for cause in _exception_chain(exc))
            prior_pending = (recovery or {}).get('pending_step')
            still_unknown = (pending and prior_pending and _target(pending) == _target(prior_pending)
                             and recovery['prior_response'] == 'unknown')
            prior_response = 'not_sent' if before_send and not still_unknown else 'unknown'
            if consecutive >= MAX_CONSECUTIVE_REENTRIES:
                blocked = _reentry(rid, pending, reason, total + 1, consecutive, prior_response)
                _record(server.connect, pid, rid, 'runtime_blocked', blocked)
                raise RecoveryBlocked(f'连接中断（{reason}）。连续 {consecutive} 次恢复已达上限，已保留当前运行。') from exc
            consecutive += 1
            total += 1
            recovery = _reentry(rid, pending, reason, total + 1, consecutive, prior_response)
            if on_disconnect:
                evidence = {**recovery, 'pending_step': dict(pending)} if pending else recovery.copy()
                relay = on_disconnect(evidence)
                if relay:
                    recovery = {**relay, **recovery}
                    if not pending:
                        recovery.pop('pending_step', None)
            _record(server.connect, pid, rid, 'runtime_recovery', recovery)
            delay = min(2**(consecutive-1), MAX_BACKOFF_SECONDS)
            notify(f'连接中断（{reason}）。{delay} 秒后重新连接同一项目 Agent，由 Agent 对照工作台回执决定如何恢复。')
            time.sleep(delay)
