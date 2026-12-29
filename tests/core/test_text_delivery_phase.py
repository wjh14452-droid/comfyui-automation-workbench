"""Only a failure on the initial HTTPS connection proves no text was submitted."""
import http.client
import ssl
import unittest
import urllib.error
from contextlib import ExitStack
from unittest.mock import patch, Mock
from backend import continuous_text, transient_retry
from backend.provider import RealProvider, ProviderFailure


class TextDeliveryPhase(unittest.TestCase):
    def collect(self, setup):
        api = RealProvider(lambda _:dict(endpoint='https://offline.invalid/v1',key='not-a-key',model='test'))
        events = []
        with ExitStack() as ctx:
            ctx.enter_context(patch('urllib.request.getproxies',return_value={}))
            setup(ctx)
            with self.assertRaises(ProviderFailure) as result:
                api.dispatch(dict(system='offline',payload={}),lambda k,v:events.append(k))
        self.assertEqual(events.count('dispatch_started'),1)
        failure=result.exception
        return failure, failure.artifacts['diagnostic']

    def test_handshake_eof_before_post(self):
        sock=Mock()
        def setup(ctx):
            ctx.enter_context(patch('socket.create_connection', return_value=sock))
            ctx.enter_context(patch.object(ssl.SSLContext,'wrap_socket',side_effect=ssl.SSLEOFError(8,'EOF')))
        err,diag=self.collect(setup)
        sock.sendall.assert_not_called()
        self.assertEqual(diag['phase'],'tls_handshake')
        self.assertTrue(diag['dispatch_started'])
        self.assertFalse(err.unknown or diag['request_sent'])
        self.assertFalse(transient_retry.interrupted_response(diag))
        self.assertIn('尚未发出',str(err))
        self.assertEqual(continuous_text._category(dict(status='FAILED',artifacts=err.artifacts)),'transport')

    def test_eof_during_post_and_header_loss_stay_unknown(self):
        for cause in (ssl.SSLEOFError(8,'EOF'),http.client.RemoteDisconnected('no headers')):
            def setup(ctx):
                sock=Mock()
                sock.sendall.side_effect=cause
                ctx.enter_context(patch('socket.create_connection',return_value=sock))
                ctx.enter_context(patch.object(ssl.SSLContext,'wrap_socket',return_value=sock))
            err,diag=self.collect(setup)
            self.assertTrue(err.unknown and diag['request_sent'])
            self.assertEqual(diag['phase'],'connect_or_wait_headers')
            self.assertTrue(transient_retry.interrupted_response(diag))

    def test_message_alone_never_proves_handshake(self):
        def setup(ctx):
            opener=ctx.enter_context(patch('urllib.request.build_opener')).return_value
            opener.open.side_effect=urllib.error.URLError(ssl.SSLEOFError(8,'in do_handshake'))
        err,diag=self.collect(setup)
        self.assertTrue(err.unknown and diag['request_sent'])
