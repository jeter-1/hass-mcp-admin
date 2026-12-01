"""Disposable loopback transport tests; no external service or production data."""
import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from aiohttp import web

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'hass_mcp_engineering_beta'))
from ha_mcp_engineering.clients.audit_baseline import BaselineReadClient
from ha_mcp_engineering.clients import audit_baseline as client_module
from ha_mcp_engineering.audit_baseline import capture_contracts as c
from ha_mcp_engineering.audit_baseline.capture_provider import Projector
from support.inventory_rows import device_row, envelope, registry_row, state_row
from ha_mcp_engineering.request_context import begin_request,end_request

class _DeadlineRecorder:
    """Client-module ``asyncio`` stand-in that captures per-attempt deadlines."""
    def __init__(self):
        self.timeouts=[]
    def __getattr__(self, name):
        return getattr(asyncio, name)
    def timeout(self, delay):
        context=asyncio.timeout(delay);self.timeouts.append((delay,context))
        return context

class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests=[];self.commands=[];self.auth_version='2026.9.4';self.frame=None
        self.body=b'{"id":"1","action":[]}';self.status=200;self.headers={};self.drop=False;self.hold=False
        self.authority=True
        self.held=asyncio.Event();self.release=asyncio.Event()
        async def handler(request):
            self.requests.append((request.method,request.path))
            if self.drop:
                request.transport.close();return web.Response()
            if request.path=='/api/websocket':
                ws=web.WebSocketResponse();await ws.prepare(request)
                await ws.send_json({'type':'auth_required','ha_version':self.auth_version})
                auth=await ws.receive_json()
                if auth!={'type':'auth','access_token':'SYNTHETIC_BASELINE_TOKEN'}:
                    raise AssertionError('unexpected authentication')
                await ws.send_json({'type':'auth_ok','ha_version':self.auth_version})
                async for message in ws:
                    if message.type!=web.WSMsgType.TEXT: break
                    command=json.loads(message.data);self.commands.append(command)
                    await ws.send_str(self.frame or json.dumps({'id':command['id'],'type':'result','success':True,'result':{'is_admin':True}}))
                return ws
            self.assertEqual(request.headers.get('Authorization'),'Bearer SYNTHETIC_BASELINE_TOKEN')
            if self.hold:
                self.held.set();await self.release.wait()
            return web.Response(body=self.body,status=self.status,headers=self.headers)
        app=web.Application();app.router.add_get('/{path:.*}',handler)
        self.runner=web.AppRunner(app,access_log=None);await self.runner.setup()
        site=web.TCPSite(self.runner,'127.0.0.1',0);await site.start()
        port=site._server.sockets[0].getsockname()[1]
        self.client=BaselineReadClient(SimpleNamespace(api_url=f'http://127.0.0.1:{port}/api',websocket_url=f'ws://127.0.0.1:{port}/api/websocket',ha_token='SYNTHETIC_BASELINE_TOKEN'))
        self.telemetry,self.token=begin_request()
    async def asyncTearDown(self):
        self.release.set()
        end_request(self.token);await self.runner.cleanup()
    def authorize(self):
        if not self.authority: raise c.CaptureError('authority_unavailable')

    async def test_fixed_commands_rest_exact_bytes_and_one_connection(self):
        async with self.client.capture('2026.9.4',self.authorize) as peer:
            for kind in c.COMMANDS: await peer.read(kind)
            config=await peer.configuration('1')
            self.body=b'[]';self.assertEqual(await peer.read('states'),[])
            self.assertEqual(config,{'id':'1','action':[]})
            self.assertEqual(peer.requests,7)
        self.assertEqual(self.commands,[{'id':i,**command} for i,command in enumerate(c.COMMANDS.values(),1)])
        self.assertEqual(self.requests,[('GET','/api/websocket'),('GET','/api/config/automation/config/1'),('GET','/api/states')])
        self.assertEqual(self.telemetry.retry_count,0)
        self.assertEqual(self.telemetry.ha_active_requests,0)

    async def test_full_inventory_rows_read_and_project(self):
        # HAMCP-307: 10,000 full Core-shaped rows per inventory read, through
        # the real client paths; bounded() refused the full documents.
        size=10_000
        rows={'devices':[device_row(i,core=i==5) for i in range(size)],
              'registry':[registry_row(i,'automation' if i%3 else 'sensor') for i in range(size)],
              'states':[state_row(i,'automation' if i%3 else 'sensor') for i in range(size)]}
        decoded={}
        async with self.client.capture('2026.9.4',self.authorize) as peer:
            for identifier,kind in enumerate(('devices','registry'),1):
                self.frame=json.dumps(envelope(rows[kind],identifier))
                decoded[kind]=await peer.read(kind)
            self.body=json.dumps(rows['states']).encode()
            decoded['states']=await peer.read('states')
        self.assertEqual(set(decoded['devices'][0]),{'id','identifiers','config_entry_id','parent_device_id'})
        for kind,value in decoded.items():
            with self.subTest(kind=kind):
                projected=Projector().project(kind,value)
                with patch.object(c,'MAX_NODES',10**9):
                    self.assertEqual(projected,Projector().project(kind,rows[kind]))
                if kind!='devices':
                    self.assertEqual(len(projected['records']),len([i for i in range(size) if i%3]))

    async def test_redirect_disconnect_and_timeout_never_retry(self):
        for kind, path in (('states', '/api/states'), ('configuration', '/api/config/automation/config/1')):
            for case, reason in (('redirect', 'source_unavailable'),
                                 ('disconnect', 'source_unavailable'), ('timeout', 'timeout')):
                with self.subTest(kind=kind, case=case):
                    self.status=200;self.headers={};self.drop=self.hold=False
                    self.held=asyncio.Event();self.release=asyncio.Event()
                    async with self.client.capture('2026.9.4',self.authorize) as peer:
                        before=len(self.requests)
                        if case=='redirect': self.status=302;self.headers={'Location':'/forbidden'}
                        if case=='disconnect': self.drop=True
                        if case=='timeout': self.hold=True
                        # The real READ_SECONDS stays in force for every case,
                        # so a redirect or disconnect cannot become a timeout
                        # under host load. The timeout case holds the request
                        # at the peer and expires the client's own captured
                        # asyncio.timeout only once the peer has received it
                        # (HAMCP-208/219).
                        recorder = _DeadlineRecorder()
                        with patch.object(client_module, 'asyncio', recorder):
                            read = asyncio.create_task(
                                peer.read('states') if kind == 'states'
                                else peer.configuration('1'))
                            try:
                                if case == 'timeout':
                                    async with asyncio.timeout(10):
                                        await self.held.wait()
                                    self.assertEqual(len(recorder.timeouts), 1)
                                    self.assertFalse(read.done())
                                    recorder.timeouts[0][1].reschedule(
                                        asyncio.get_running_loop().time())
                                # Hang guard only; the read's own outcome is
                                # asserted below.
                                done, _ = await asyncio.wait([read], timeout=10)
                                self.assertIn(read, done)
                                with self.assertRaises(c.CaptureError) as found:
                                    read.result()
                            finally:
                                self.release.set()
                                if not read.done():
                                    read.cancel()
                                await asyncio.gather(read, return_exceptions=True)
                        self.assertEqual([delay for delay, _ in recorder.timeouts],
                                         [min(c.READ_SECONDS, peer.remaining())])
                        self.assertEqual(recorder.timeouts[0][0], c.READ_SECONDS)
                        self.assertEqual(self.held.is_set(), case == 'timeout')
                        self.assertEqual(found.exception.reason, reason)
                        self.assertIs(found.exception.retryable, True)
                        self.assertEqual(self.requests[before:], [('GET', path)])
                        self.assertEqual(peer.requests, 2)
                        self.assertEqual(self.commands, [])
                        self.assertEqual(self.telemetry.retry_count, 0)
                        self.assertEqual(self.telemetry.ha_active_requests, 0)
                    self.assertTrue(peer.session.closed)
                    self.assertTrue(peer.websocket.closed)
                    self.drop=self.hold=False
        self.assertNotIn(('GET','/forbidden'),self.requests)

    async def test_rest_status_attribution_access_refusal_and_public_privacy(self):
        from ha_mcp_engineering.tool_framework import run_structured
        for kind, path, unavailable, retryable in (
            ('states', '/api/states', 'source_unavailable', True),
            ('configuration', '/api/config/automation/config/1', 'configuration_unavailable', False),
        ):
            for status in (404, 429, 500, 503, 401, 403):
                with self.subTest(kind=kind, status=status):
                    self.status = status
                    self.body = b'SYNTHETIC_PRIVATE_RESPONSE'
                    self.headers = {'X-Synthetic-Private': 'SYNTHETIC_PRIVATE_HEADER'}
                    before = len(self.requests)
                    async with self.client.capture('2026.9.4', self.authorize) as peer:
                        async def action():
                            if kind == 'states':
                                return await peer.read('states')
                            return await peer.configuration('1')
                        raw = await run_structured('synthetic_baseline_read', '', action)
                        response = json.loads(raw)
                        denied = status in (401, 403)
                        self.assertFalse(response['success'])
                        self.assertEqual(response['error'], 'CaptureError')
                        self.assertEqual(response['error_code'], 'analysis_unavailable')
                        self.assertEqual(response['message'], 'Analysis evidence is unavailable.')
                        self.assertEqual(response['details'], {
                            'reason': 'access_denied' if denied else unavailable,
                        })
                        self.assertIs(response['retryable'], False if denied else retryable)
                        self.assertEqual(response['timing']['retry_count'], 0)
                        self.assertEqual(response['timing']['upstream_request_count'], 0)
                        self.assertEqual(peer.requests, 2)
                        self.assertEqual(self.requests[before:], [
                            ('GET', '/api/websocket'), ('GET', path),
                        ])
                        self.assertEqual(self.commands, [])
                        self.assertEqual(self.telemetry.ha_active_requests, 0)
                        for private in ('SYNTHETIC_PRIVATE_RESPONSE', 'SYNTHETIC_PRIVATE_HEADER',
                                        'SYNTHETIC_BASELINE_TOKEN', path):
                            self.assertNotIn(private, raw)
                    self.assertTrue(peer.session.closed)
                    self.assertTrue(peer.websocket.closed)

    async def test_unsupported_selector_and_unsafe_path_zero_dispatch(self):
        async with self.client.capture('2026.9.4',self.authorize) as peer:
            before=len(self.requests)
            for value in ('..','.','x/y','x?z',True):
                with self.assertRaises(c.CaptureError): await peer.configuration(value)
            with self.assertRaises(c.CaptureError): await peer.read('service_call')
            self.assertEqual(len(self.requests),before)
            self.assertEqual(self.commands,[])

    async def test_malformed_result_envelopes_and_secret_errors(self):
        for frame in ('{"id":1,"id":1}', '{"type":"result","id":1,"success":true,"result":NaN}',
                      '{"type":"event","id":1}', '{"type":"result","id":1,"success":false,"error":{"message":"SYNTHETIC_PRIVATE"}}'):
            with self.subTest(frame=frame):
                self.frame=frame
                async with self.client.capture('2026.9.4',self.authorize) as peer:
                    with self.assertRaises(c.CaptureError) as found: await peer.read('principal')
                    self.assertNotIn('SYNTHETIC_PRIVATE',str(found.exception))

    async def test_wrong_auth_version_and_revoked_authority_prevent_reads(self):
        self.auth_version='2026.9.99'
        with self.assertRaises(c.CaptureError):
            async with self.client.capture('2026.9.4',self.authorize): pass
        self.assertEqual(self.commands,[])
        self.auth_version='2026.9.4'
        async with self.client.capture('2026.9.4',self.authorize) as peer:
            self.authority=False
            before=len(self.requests)
            with self.assertRaises(c.CaptureError): await peer.configuration('1')
            self.assertEqual(len(self.requests),before)

    async def test_rest_limit_compression_and_nonfinite_are_not_retryable(self):
        for kind in ('states', 'configuration'):
            for body, headers, reason in (
                (b'x'*300, {}, 'response_limit'),
                (b'{"id":"1","a":NaN}', {}, 'malformed_response'),
                (b'{}', {'Content-Encoding': 'gzip'}, 'malformed_response'),
            ):
                with self.subTest(kind=kind, reason=reason, headers=headers):
                    self.body,self.headers=body,headers
                    async with self.client.capture('2026.9.4',self.authorize) as peer:
                        with patch.object(c,'CONFIG_BYTES',256), patch.object(c,'FRAME_BYTES',256):
                            with self.assertRaises(c.CaptureError) as found:
                                if kind == 'states':
                                    await peer.read('states')
                                else:
                                    await peer.configuration('1')
                        self.assertEqual(found.exception.reason, reason)
                        self.assertIs(found.exception.retryable, False)
                        self.assertEqual(peer.requests,2)
                        self.assertEqual(self.telemetry.retry_count, 0)

    async def test_exhausted_budget_prevents_later_application_dispatch(self):
        async with self.client.capture('2026.9.4',self.authorize) as peer:
            with patch.object(c,'TOTAL_BYTES',peer.consumed+5):
                with self.assertRaises(c.CaptureError):await peer.configuration('1')
                count=len(self.requests)
                for _ in range(3):
                    with self.assertRaises(c.CaptureError):await peer.configuration('1')
                self.assertEqual(len(self.requests),count)

    async def test_unexpected_control_frame_fails_closed(self):
        # A completed authentication read is required before any application read;
        # the ordinary version mismatch path above proves zero command dispatch.
        async with self.client.capture('2026.9.4',self.authorize) as peer:
            self.frame='{"type":"ping"}'
            with self.assertRaises(c.CaptureError):await peer.read('principal')
            self.assertEqual(len(self.commands),1)
