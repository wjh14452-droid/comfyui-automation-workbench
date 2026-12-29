"""Bounded retries for already-submitted ComfyUI status and file reads only."""
import http.client
import json
import time
import urllib.error


class ComfyReadInterrupted(TimeoutError):
    """The provider ID is known, but its result cannot yet be read."""


def transient_read_error(exc):
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in (408, 429, 500, 502, 503, 504)
    if isinstance(exc, urllib.error.URLError):
        return isinstance(exc.reason, (TimeoutError, ConnectionError)) or (
            isinstance(exc.reason, OSError) and getattr(exc.reason, 'errno', None) in
            {32, 54, 60, 61, 10053, 10054, 10060, 10061, 104, 110, 111})
    return isinstance(exc, (TimeoutError, ConnectionError, http.client.IncompleteRead,
                            http.client.BadStatusLine, json.JSONDecodeError, UnicodeDecodeError))


def retry_read(read, *, timeout=15, deadline=None, on_retry=None):
    """Keep the same ID and deadline. Never wrap a submission, interrupt or free call."""
    until = time.monotonic() + max(120, timeout)
    if deadline is not None:
        until = min(until, deadline)
    for attempt in range(7):
        remaining = until - time.monotonic()
        if remaining <= 0:
            break
        try:
            return read(min(timeout, remaining))
        except Exception as exc:
            if not transient_read_error(exc):
                raise
            if isinstance(exc, urllib.error.HTTPError):
                exc.close()
            remaining = until - time.monotonic()
            if attempt == 6 or remaining <= 0:
                raise ComfyReadInterrupted('本地生成服务暂时无法读取原任务结果，已保留原编号，未重复提交。') from exc
            if attempt == 0 and on_retry is not None:
                on_retry()
            time.sleep(min(2 ** attempt, 20, remaining))
    raise ComfyReadInterrupted('查询本地生成任务已超时，已保留原编号，未重复提交。')
