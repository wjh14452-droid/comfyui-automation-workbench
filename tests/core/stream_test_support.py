import json
class Response:
    status = 200
    headers = {'Content-Type': 'text/event-stream', 'x-request-id': 'offline-request'}

    def __init__(self, lines, error=None):
        self.lines = lines
        self.error = error

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def __iter__(self):
        yield from self.lines
        if self.error:
            raise self.error


class Opener:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = 0

    def open(self, request, timeout):
        self.calls += 1
        if self.error:
            raise self.error
        return self.response


def sse(obj):
    return ('data: ' + json.dumps(obj, ensure_ascii=False) + '\n').encode('utf-8')


