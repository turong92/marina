"""고정 미디어 도구의 경계. 실제 금고·네트워크·생성기는 호출하지 않는다."""
import http.client
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

import marina_local_model as mlm
import marina_media_pipeline as mp
import marina_room_mcp as mcp
import marina_room_store as mst
import marina_room_tools as mrt
import marina_session as ms


class Response(io.BytesIO):
    def __init__(self, data=b'{}', code=200, headers=None):
        super().__init__(data)
        self.code = code
        self.headers = headers or {}


class MediaPipelineChecks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.box = self.root / 'sandbox'
        self.box.mkdir()
        self.rec = {'project': 'homeserver', 'task': 'gemma', 'rcName': 'homeserver/gemma',
                    'stateDir': str(self.root / 'discord-homeserver-gemma'),
                    'channelId': '1585266665720119438', 'model': 'gemma'}
        self.config = {'localMediaPipelineRooms': {self.rec['channelId']: {'enabled': True, 'rcName': self.rec['rcName']}}}
        self.addCleanup(self.tmp.cleanup)

    def request(self, args, response=None):
        opener = unittest.mock.Mock()
        def open_request(request, **kwargs):
            if hasattr(request.data, 'read'):
                length = request.get_header('Content-length')
                chunks = []
                while True:
                    part = request.data.read(4096)
                    if not part:
                        break
                    chunks.append(part)
                request.data = b''.join(chunks)
                request.add_header('Content-Length', length)
            return response or Response()
        opener.open.side_effect = open_request
        with patch.object(mp.urllib.request, 'build_opener', return_value=opener):
            value = mp.request(args, self.box, 'mp_TEST_SECRET')
        return value, opener.open.call_args.args[0]

    def test_room_gate_and_actual_state(self):
        with patch.object(mst, 'load_config', return_value=self.config):
            self.assertTrue(mp.enabled(self.rec))
            self.assertIn('media_pipeline', [t['name'] for t in mcp.chat_tools_for(self.rec)])
            for changes in ({'channelId': 'other'}, {'model': 'opus'}, {'kind': 'codex'}, {'rcName': 'x'}, {'task': 'x'}):
                rec = dict(self.rec, **changes)
                self.assertFalse(mp.enabled(rec))
                if rec.get('model') == 'gemma' and not rec.get('kind'):
                    self.assertNotIn('media_pipeline', [t['name'] for t in mcp.chat_tools_for(rec)])
            with patch.object(ms, 'load_sessions', return_value=[self.rec]), patch.object(mp.subprocess, 'run') as run:
                with patch.dict(os.environ, {'DISCORD_STATE_DIR': 'wrong'}):
                    with self.assertRaises(mst.SessionError):
                        mrt.chat_tool('media_pipeline', {'action': 'usage', 'chat_id': self.rec['channelId']})
                run.assert_not_called()
            with patch.object(ms, 'load_sessions', return_value=[dict(self.rec, model='opus')]), patch.dict(os.environ, {'DISCORD_STATE_DIR': self.rec['stateDir']}):
                with self.assertRaises(mst.SessionError):
                    mrt.chat_tool('media_pipeline', {'action': 'usage'})
        for config in ({}, {'localMediaPipelineRooms': []}, {'localMediaPipelineRooms': {self.rec['channelId']: True}}):
            with patch.object(mst, 'load_config', return_value=config):
                self.assertFalse(mp.enabled(self.rec))

    def test_enabled_launch_preserves_file_guard(self):
        sd = Path(self.rec['stateDir'])
        sd.mkdir()
        with patch.object(mst, 'load_config', return_value=self.config), patch.object(mlm, 'files_dir', return_value=self.box):
            mlm._write_settings(self.rec, sd)
            settings = json.loads((sd / 'local-settings.json').read_text())
            allow = settings['permissions']['allow']
            self.assertEqual(allow, mlm._ALLOW + ['mcp__marina__media_pipeline'])
            self.assertNotIn('Bash', allow)
            self.assertNotIn('WebFetch', allow)
            guards = [h['command'] for g in settings['hooks']['PreToolUse'] for h in g['hooks'] if 'hook-chat-guard' in h['command']]
            self.assertEqual(len(guards), 1)
            self.assertIn('--only', guards[0])
            rules = mlm._rules(self.rec, self.box)
            self.assertIn(self.rec['channelId'], rules)
            self.assertIn('도구를 부르지 않았으면', rules)
        with patch.object(mst, 'load_config', return_value={}):
            mlm._write_settings(self.rec, sd)
            self.assertEqual(json.loads((sd / 'local-settings.json').read_text())['permissions']['allow'], mlm._ALLOW)

    def test_client_redacts_unexpected_exceptions_and_errors(self):
        message = json.dumps({'root': str(self.box), 'args': {'action': 'usage'}})
        for error in (mp.PipelineError('bad mp_TEST_SECRET'), RuntimeError('bad mp_TEST_SECRET')):
            out = io.StringIO()
            with patch.dict(os.environ, {'MPIPE_TOKEN': 'mp_TEST_SECRET'}), patch.object(mp.sys, 'stdin', io.StringIO(message)), \
                    patch.object(mp.sys, 'stdout', out), patch.object(mp, 'request', side_effect=error):
                mp._client()
            self.assertNotIn('mp_TEST_SECRET', out.getvalue())
            self.assertFalse(json.loads(out.getvalue())['ok'])

    def test_fixed_routing_and_generation_defaults(self):
        for action, path in (('usage', '/api/usage'), ('models', '/api/base-models?audience=all'), ('training_status', '/api/trainings/abc'),
                             ('batch_wait', '/api/batches/abc/wait?timeout=25')):
            value, request = self.request({'action': action, 'id': 'abc'})
            self.assertTrue(value['ok'])
            self.assertEqual(request.full_url, mp.BASE + path)
            self.assertEqual(request.method, 'GET')
            self.assertEqual(request.get_header('User-agent'), 'Marina-Gemma-Media/1.0')
        for action, method, path, payload in (
            ('character_create', 'POST', '/api/characters', {'name': '캐릭터', 'body': {'ref_id': 'ref'}}),
            ('character_update', 'PUT', '/api/characters/abc', {'name': '캐릭터', 'body': {'ref_id': 'ref', 'loras': []}}),
            ('training_photo_remove', 'DELETE', '/api/trainings/abc/photos/2', {}),
            ('generation_preview', 'POST', '/api/productions/preview', {'recipe_id': 'recipe', 'picks': {}, 'count': 1}),
            ('generation_start', 'POST', '/api/productions', {'recipe_id': 'recipe', 'picks': {}}),
            ('training_create', 'POST', '/api/trainings', {'base': 'zimage', 'trigger': 'portrait'}),
            ('training_update', 'PATCH', '/api/trainings/abc', {'steps': 500}),
            ('training_caption', 'PATCH', '/api/trainings/abc/photos/2', {'caption': 'portrait'}),
            ('training_photo_add', 'POST', '/api/trainings/abc/photos', {'item_id': 'item'}),
            ('training_start', 'POST', '/api/trainings/abc/start', {}),
            ('character_train', 'POST', '/api/characters/abc/train', {'items': []})):
            args = {'action': action, 'id': 'abc', 'number': 2, 'payload': payload, 'request_key': 'same-request-1'}
            value, request = self.request(args, Response(b'', 204))
            self.assertEqual(request.full_url, mp.BASE + path)
            self.assertEqual(request.method, method)
            self.assertEqual(request.get_header('Idempotency-key'), 'same-request-1')
            sent = json.loads(request.data)
            self.assertEqual(sent.get('audience'), 'all' if action.startswith('generation_') else None)
            self.assertTrue(value['ok'])
            self.assertIsNone(value['data'])

    def test_unsafe_routing_rejected(self):
        for args in ({'action': 'cancel'}, {'action': 'usage', 'url': 'https://evil'}, {'action': 'ref_upload', 'upload_fd': 3}, {'action': 'usage', 'headers': {}},
                     {'action': 'usage', 'payload': {'token': 'x'}}, {'action': 'poses', 'audience': '../admin'}, {'action': 'run', 'id': '../admin'},
                     {'action': 'training_start', 'id': 'a'}, {'action': 'training_start', 'id': 'a', 'request_key': 'short'},
                     {'action': 'training_caption', 'id': 'a', 'number': True, 'request_key': 'request-1'},
                     {'action': 'generation_preview', 'request_key': 'request-1', 'payload': {'dry': True}},
                     {'action': 'generation_start', 'request_key': 'request-1', 'payload': {'audience': None}},
                     {'action': 'generation_preview', 'request_key': 'request-1', 'payload': {'audience': 'other'}},
                     {'action': 'download', 'asset': 'https://evil/files/refs/a.png'},
                     {'action': 'download', 'asset': '/files/refs/../db.sqlite'},
                     {'action': 'download', 'asset': '/files/refs/a.png?token=x'}):
            with self.subTest(args=args), self.assertRaises(mp.PipelineError):
                mp.route(args)

    def test_upload_and_same_key_retry(self):
        (self.box / 'ref.png').write_bytes(b'example-image')
        for action, path in (('ref_upload', '/api/refs'), ('training_photo_upload', '/api/trainings/abc/photos')):
            args = {'action': action, 'id': 'abc', 'path': 'ref.png', 'request_key': 'upload-key-1'}
            _, first = self.request(args)
            _, retry = self.request(args)
            self.assertEqual(first.full_url, mp.BASE + path)
            self.assertEqual(first.get_header('Idempotency-key'), retry.get_header('Idempotency-key'))
            self.assertIn(b'example-image', first.data)
            self.assertIn('multipart/form-data', first.get_header('Content-type'))
            self.assertNotIn('mp_TEST_SECRET', first.full_url)
            self.assertNotIn(b'mp_TEST_SECRET', first.data)

    def test_sandbox_symlinks_escape_and_no_overwrite(self):
        outside = self.root / 'outside'
        outside.write_text('private')
        (self.box / 'link').symlink_to(outside)
        (self.box / 'dirlink').symlink_to(self.root, target_is_directory=True)
        for name in ('../outside', str(outside), 'link', 'dirlink/outside', '.mcp.json'):
            for write in (False, True):
                with self.subTest(name=name, write=write), self.assertRaises(mp.PipelineError):
                    with mp._file(self.box, name, write):
                        pass
        rootlink = self.root / 'boxlink'
        rootlink.symlink_to(self.box, target_is_directory=True)
        with self.assertRaises(mp.PipelineError):
            with mp._file(rootlink, 'result.png', True):
                pass
        args = {'action': 'download', 'asset': '/files/runs/abc/a.png', 'path': 'result.png'}
        value, request = self.request(args, Response(b'image'))
        self.assertEqual(value['path'], str(self.box / 'result.png'))
        self.assertEqual((self.box / 'result.png').read_bytes(), b'image')
        with self.assertRaises(mp.PipelineError):
            self.request(args, Response(b'overwrite'))
        self.assertEqual((self.box / 'result.png').read_bytes(), b'image')
        self.assertEqual(outside.read_text(), 'private')

    def test_bounded_upload_download_and_json(self):
        (self.box / 'ref.png').write_bytes(b'12345')
        with patch.dict(mp.UPLOADS, {'ref_upload': 4}), self.assertRaises(mp.PipelineError):
            self.request({'action': 'ref_upload', 'path': 'ref.png', 'request_key': 'upload-key-1'})
        with patch.object(mp, 'MAX_DOWNLOAD', 4), self.assertRaises(mp.PipelineError):
            self.request({'action': 'download', 'asset': '/files/refs/a.png', 'path': 'result.png'}, Response(b'12345'))
        self.assertFalse((self.box / 'result.png').exists())
        truncated, _ = self.request({'action': 'download', 'asset': '/files/refs/a.png', 'path': 'truncated.png'}, Response(b'part', headers={'Content-Length': '12'}))
        self.assertFalse(truncated['ok'])
        self.assertEqual(truncated['code'], 'CONNECTION_FAILED')
        self.assertFalse((self.box / 'truncated.png').exists())
        with patch.object(mp, 'MAX_JSON', 4), self.assertRaises(mp.PipelineError):
            self.request({'action': 'usage'}, Response(b'{"large":true}'))

    def test_http_errors_redaction_and_redirects(self):
        for content in (b'<html>gateway</html>', b'', b'{broken'):
            value, _ = self.request({'action': 'usage'}, Response(content))
            self.assertFalse(value['ok'])
            self.assertEqual(value['data']['code'], 'INVALID_RESPONSE')
        content = b'{"code":"ACTIVE_RUN_LIMIT","error":"Bearer mp_TEST_SECRET","retryable":true}'
        err = urllib.error.HTTPError(mp.BASE + '/api/usage', 422, 'error', {'Retry-After': '15'}, io.BytesIO(content))
        opener = unittest.mock.Mock()
        opener.open.side_effect = err
        with patch.object(mp.urllib.request, 'build_opener', return_value=opener):
            value = mp.request({'action': 'usage'}, self.box, 'mp_TEST_SECRET')
        self.assertFalse(value['ok'])
        self.assertEqual(value['http_status'], 422)
        self.assertEqual(value['retry_after_seconds'], 15)
        self.assertTrue(value['data']['retryable'])
        self.assertNotIn('mp_TEST_SECRET', json.dumps(value))
        _, adult = self.request({'action': 'loras', 'audience': 'adult'})
        self.assertEqual(adult.full_url, mp.BASE + '/api/loras?audience=adult')
        self.assertIsNone(mp._NoRedirect().redirect_request(None, None, 302, '', {}, 'https://evil'))
        with patch.object(mp.urllib.request, 'build_opener') as build:
            build.return_value.open.side_effect = OSError('mp_TEST_SECRET')
            value = mp.request({'action': 'training_start', 'id': 'abc', 'request_key': 'same-key-1'}, self.box, 'mp_TEST_SECRET')
        self.assertTrue(value['retryable'])
        self.assertEqual(value['request_key'], 'same-key-1')
        handlers = build.call_args.args
        self.assertTrue(any(isinstance(h, mp.urllib.request.ProxyHandler) and h.proxies == {} for h in handlers))
        self.assertTrue(any(isinstance(h, mp._NoRedirect) for h in handlers))
        self.assertNotIn('mp_TEST_SECRET', json.dumps(value))
        with self.assertRaises(mp.PipelineError):
            self.request({'action': 'download', 'asset': '/files/refs/a.png', 'path': 'leak.png'}, Response(b'mp_TEST_SECRET'))
        self.assertFalse((self.box / 'leak.png').exists())

    def test_read_disconnect_preserves_retry_and_request_key(self):
        for error in (OSError('mp_TEST_SECRET'), http.client.IncompleteRead(b'partial', 100)):
            response = Response()
            response.read = unittest.mock.Mock(side_effect=error)
            value, _ = self.request({'action': 'training_start', 'id': 'abc', 'request_key': 'same-key-1'}, response)
            self.assertFalse(value['ok'])
            self.assertEqual(value['code'], 'CONNECTION_FAILED')
            self.assertTrue(value['retryable'])
            self.assertEqual(value['request_key'], 'same-key-1')
            self.assertNotIn('mp_TEST_SECRET', json.dumps(value))

    def test_failed_download_cleans_only_created_file(self):
        fdopen = mp.os.fdopen

        class PartialWrite:
            def __init__(self, fd, mode):
                self.stream = fdopen(fd, mode)

            def write(self, data):
                self.stream.write(data[:2])
                raise OSError('disk full')

            def close(self):
                self.stream.close()

        args = {'action': 'download', 'asset': '/files/refs/a.png', 'path': 'partial.png'}
        with patch.object(mp.os, 'fdopen', side_effect=PartialWrite), self.assertRaises(mp.PipelineError):
            self.request(args, Response(b'image-content'))
        self.assertFalse((self.box / 'partial.png').exists())
        value, _ = self.request(args, Response(b'complete'))
        self.assertTrue(value['ok'])
        self.assertEqual((self.box / 'partial.png').read_bytes(), b'complete')

    def test_dense_json_and_unknown_field_guidance(self):
        value = {'ok': True, 'data': {'rows': [0] * 500000}}
        out = io.StringIO()
        message = json.dumps({'root': str(self.box), 'args': {'action': 'usage'}})
        with patch.dict(os.environ, {'MPIPE_TOKEN': 'mp_TEST_SECRET'}), patch.object(mp.sys, 'stdin', io.StringIO(message)), \
                patch.object(mp.sys, 'stdout', out), patch.object(mp, 'request', return_value=value):
            mp._client()
        self.assertLess(len(out.getvalue().encode()), mp.MAX_JSON)
        result = subprocess.CompletedProcess([], 0, out.getvalue(), '')
        with patch.object(mst, 'load_config', return_value=self.config), patch.object(mp.subprocess, 'run', return_value=result):
            self.assertEqual(len(json.loads(mp.call(self.rec, {'action': 'usage'}))['data']['rows']), 500000)
        with self.assertRaises(mp.PipelineError) as exc:
            mp.route({'action': 'generation_preview', 'request_key': 'preview-key-1', 'payload': {'request_key': 'secret-value'}})
        self.assertIn('request_key', str(exc.exception))
        self.assertIn('recipe_id', str(exc.exception))
        self.assertNotIn('secret-value', str(exc.exception))

    def test_complete_pipeline_operation_contract(self):
        required = {
            ('POST', '/api/characters/{id}/face'), ('POST', '/api/characters/{id}/sheet'),
            ('POST', '/api/concepts'), ('PUT', '/api/concepts/{id}'), ('POST', '/api/recipes'), ('PUT', '/api/recipes/{id}'),
            ('POST', '/api/poses'), ('PATCH', '/api/poses/{id}'), ('DELETE', '/api/poses/{id}'),
            ('POST', '/api/loras/families'), ('PATCH', '/api/loras/families/{id}'), ('DELETE', '/api/loras/families/{id}'),
            ('POST', '/api/loras/versions'), ('PATCH', '/api/loras/versions/{id}'), ('POST', '/api/loras/versions/{id}/file'),
            ('POST', '/api/loras/civitai'), ('POST', '/api/loras/backfill-examples'), ('POST', '/api/loras/versions/{id}/examples'),
            ('PATCH', '/api/base-models/{id}'), ('POST', '/api/base-models/{id}/example'),
            ('POST', '/api/runs/branch'), ('POST', '/api/runs'), ('POST', '/api/runs/more-like'),
            ('POST', '/api/runs/{id}/selection'), ('POST', '/api/runs/{id}/resume'), ('POST', '/api/runs/{id}/reroll'),
            ('POST', '/api/runs/{id}/cancel'), ('DELETE', '/api/runs/{id}'), ('PATCH', '/api/runs/{id}'),
            ('PATCH', '/api/run-items/{id}'), ('POST', '/api/history/{id}/again'), ('POST', '/api/trainings/{id}/cancel'),
            ('POST', '/api/prompt/write'), ('POST', '/api/prompt/translate'), ('POST', '/api/productions/parse')}
        self.assertLessEqual(required, {(method, path) for method, path, fields in mp.WRITES.values()})
        for path in mp.READS.values():
            self.assertFalse(any(part in path for part in ('/people', '/service-keys', '/agent-keys', '/invites', '/ppojji/')))
        for kind, collection in (('character', 'characters'), ('concept', 'concepts'), ('recipe', 'recipes')):
            self.assertEqual(mp.READS[kind + '_revision'], '/api/' + collection + '/{id}/revisions/{number}')
            self.assertIn((kind + '_revision_restore'), mp.WRITES)
        for action, (method, path, fields) in mp.WRITES.items():
            with self.subTest(action=action):
                self.assertFalse(any(part in path for part in ('/people', '/service-keys', '/agent-keys', '/invites', '/all-ages', '/review', '/confirm', '/export/', '/reload')))
                payload = {}
                if action == 'lora_import':
                    payload = {'url': 'https://civitai.com/models/123?modelVersionId=456'}
                elif action in ('lora_register', 'lora_upload'):
                    payload = {'meta': {}, 'file_name': 'model.safetensors'} if action == 'lora_register' else {'meta': {}, 'family_id': 'family', 'label': 'v1'}
                elif action == 'pose_create':
                    payload = {'name': '서기', 'category': '서기'}
                args = {'action': action, 'id': 'resource', 'number': 1, 'payload': payload, 'request_key': 'contract-key-1'}
                got_method, got_path, body = mp.route(args)
                self.assertEqual(got_method, method)
                self.assertEqual(got_path, path.replace('{id}', 'resource').replace('{number}', '1'))
                args.pop('request_key')
                with self.assertRaises(mp.PipelineError):
                    mp.route(args)

    def test_help_and_filters_are_fixed_and_need_no_vault(self):
        with patch.object(mst, 'load_config', return_value=self.config), patch.object(mp.subprocess, 'run') as run:
            value = json.loads(mp.call(self.rec, {'action': 'help', 'operation': 'run_branch'}))
        run.assert_not_called()
        self.assertEqual(value['endpoint'], '/api/runs/branch')
        self.assertEqual({s['kind'] for s in value['step_examples']}, {'edit', 'video', 'restyle', 'face_redraw', 'censor'})
        self.assertIn('request_key', value['example'])
        self.assertNotIn('request_key', value['example']['payload'])
        _, path, _ = mp.route({'action': 'history', 'filters': {'mine': True, 'cursor': 'a&evil=https://evil', 'limit': 50}})
        self.assertIn('cursor=a%26evil%3Dhttps%3A%2F%2Fevil', path)
        self.assertIn('mine=1', path)
        for args in ({'action': 'history', 'filters': {'url': 'https://evil'}},
                     {'action': 'events', 'filters': {'limit': 501}}, {'action': 'runs', 'filters': {'hidden': 'yes'}},
                     {'action': 'lora_import', 'request_key': 'import-key-1', 'payload': {'url': 'https://evil/models/123'}},
                     {'action': 'lora_import', 'request_key': 'import-key-1', 'payload': {'url': 'https://civitai.com@evil/models/123'}},
                     {'action': 'lora_register', 'request_key': 'register-key-1', 'payload': {'file_name': '../outside.safetensors', 'meta': {}}}):
            with self.subTest(args=args), self.assertRaises(mp.PipelineError):
                mp.route(args)

    def test_pose_and_lora_multipart_streaming(self):
        (self.box / 'model.safetensors').write_bytes(b'file-content')
        for action, payload, expected in (
                ('pose_create', {'name': '서기', 'category': '기타'}, b'name="name"'),
                ('lora_upload', {'family_id': 'fam', 'label': 'v1', 'meta': {'note': '메모'}}, b'name="meta"'),
                ('lora_file_upload', {}, b'filename="model.safetensors"')):
            value, request = self.request({'action': action, 'id': 'version', 'path': 'model.safetensors', 'payload': payload, 'request_key': 'upload-key-1'})
            self.assertTrue(value['ok'])
            self.assertIn(expected, request.data)
            self.assertIn(b'file-content', request.data)
            self.assertEqual(int(request.get_header('Content-length')), len(request.data))
        body = mp._Multipart(io.BytesIO(b'a' * 200000), b'prefix', b'suffix', 200000)
        parts = []
        while True:
            part = body.read(1000000)
            if not part:
                break
            self.assertLessEqual(len(part), 65536)
            parts.append(part)
        self.assertEqual(len(b''.join(parts)), body.length)
        self.assertEqual(b''.join(parts), b'prefix' + b'a' * 200000 + b'suffix')

    def test_legacy_writes_replay_conflict_and_unknown_outcome(self):
        Path(self.rec['stateDir']).mkdir()
        args = {'action': 'lora_family_create', 'payload': {'name': '화풍'}, 'request_key': 'legacy-key-1'}
        invoke = unittest.mock.Mock(return_value={'ok': True, 'data': {'id': 'family'}})
        self.assertEqual(mp._once(self.rec, args, self.box, invoke), mp._once(self.rec, args, self.box, invoke))
        invoke.assert_called_once()
        conflict = mp._once(self.rec, dict(args, payload={'name': '다른 화풍'}), self.box, invoke)
        self.assertEqual(conflict['code'], 'IDEMPOTENCY_CONFLICT')
        args = dict(args, request_key='legacy-key-2')
        invoke = unittest.mock.Mock(return_value={'ok': False, 'code': 'CONNECTION_FAILED', 'retryable': True})
        self.assertEqual(mp._once(self.rec, args, self.box, invoke)['code'], 'OUTCOME_UNKNOWN')
        self.assertEqual(mp._once(self.rec, args, self.box, invoke)['code'], 'OUTCOME_UNKNOWN')
        invoke.assert_called_once()
        (self.box / 'image.png').write_bytes(b'first')
        args = {'action': 'pose_create', 'path': 'image.png', 'payload': {}, 'request_key': 'legacy-key-3'}
        invoke = unittest.mock.Mock(return_value={'ok': True, 'data': {'id': 'pose'}})
        mp._once(self.rec, args, self.box, invoke)
        (self.box / 'image.png').write_bytes(b'changed')
        self.assertEqual(mp._once(self.rec, args, self.box, invoke)['code'], 'IDEMPOTENCY_CONFLICT')
        invoke.assert_called_once()
        for file in (Path(self.rec['stateDir']) / 'media-pipeline-requests').glob('*.json'):
            self.assertNotIn('mp_TEST_SECRET', file.read_text())
            self.assertNotIn('화풍', file.read_text())

    def test_legacy_upload_snapshot_is_the_hashed_file(self):
        Path(self.rec['stateDir']).mkdir()
        (self.box / 'image.png').write_bytes(b'original')
        args = {'action': 'pose_create', 'path': 'image.png', 'payload': {'name': '자세', 'category': '기타'}, 'request_key': 'snapshot-key-1'}
        seen = []

        def invoke(fd):
            (self.box / 'image.png').write_bytes(b'changed-after-hash')
            with mp._request_body(args, self.box, {}, fd) as (body, content_type, length):
                parts = []
                while True:
                    part = body.read(4096)
                    if not part:
                        break
                    parts.append(part)
                seen.append(b''.join(parts))
            return {'ok': True, 'data': {'id': 'pose'}}

        mp._once(self.rec, args, self.box, invoke)
        self.assertIn(b'original', seen[0])
        self.assertNotIn(b'changed-after-hash', seen[0])
        self.assertEqual(list((Path(self.rec['stateDir']) / 'media-pipeline-requests').glob('tmp*')), [])
        descriptors = []

        def fail(fd):
            descriptors.append(fd)
            raise OSError('connection failed')

        with self.assertRaises(OSError):
            mp._once(self.rec, dict(args, request_key='snapshot-key-2'), self.box, fail)
        with self.assertRaises(OSError):
            os.fstat(descriptors[0])

    def test_legacy_preflight_does_not_burn_request_key(self):
        Path(self.rec['stateDir']).mkdir()
        args = {'action': 'lora_register', 'request_key': 'preflight-key-1',
                'payload': {'family_id': 'fam', 'label': 'v1', 'file_name': 'model.safetensors', 'meta': {'note': '용도'}}}
        for response in (Response(b'{"error":"forbidden"}', 403), Response(b'{"unregistered":[]}')):
            opener = unittest.mock.Mock()
            opener.open.return_value = response
            with patch.object(mp.urllib.request, 'build_opener', return_value=opener):
                value = mp._once(self.rec, args, self.box, lambda fd: mp.request(args, self.box, 'mp_TEST_SECRET', fd))
            self.assertTrue(value['write_not_sent'])
            self.assertEqual(value['request_key'], args['request_key'])
            self.assertNotEqual(value.get('code'), 'OUTCOME_UNKNOWN')
            opener.open.assert_called_once()
            self.assertEqual(opener.open.call_args.args[0].method, 'GET')
            self.assertEqual(list((Path(self.rec['stateDir']) / 'media-pipeline-requests').glob('*.json')), [])
        invoke = unittest.mock.Mock(return_value={'ok': True, 'data': {'id': 'version'}})
        self.assertTrue(mp._once(self.rec, args, self.box, invoke)['ok'])
        invoke.assert_called_once()

    def test_legacy_record_update_is_atomic(self):
        Path(self.rec['stateDir']).mkdir()
        args = {'action': 'lora_family_create', 'request_key': 'atomic-key-1', 'payload': {'name': '화풍'}}
        invoke = unittest.mock.Mock(return_value={'ok': True, 'data': {'id': 'family'}})
        replace = os.replace
        count = [0]

        def replace_or_fail(source, target):
            count[0] += 1
            if count[0] == 2:
                raise OSError('disk full')
            return replace(source, target)

        with patch.object(mp.os, 'replace', side_effect=replace_or_fail), self.assertRaises(OSError):
            mp._once(self.rec, args, self.box, invoke)
        folder = Path(self.rec['stateDir']) / 'media-pipeline-requests'
        records = list(folder.glob('*.json'))
        self.assertEqual(len(records), 1)
        self.assertEqual(json.loads(records[0].read_text())['state'], 'pending')
        self.assertEqual(records[0].stat().st_mode & 0o777, 0o600)
        self.assertEqual(list(folder.glob('.entry-*')), [])
        self.assertEqual(mp._once(self.rec, args, self.box, invoke)['code'], 'OUTCOME_UNKNOWN')
        invoke.assert_called_once()

    def test_multipart_text_rejects_null_and_query_empty_refs(self):
        for args in ({'action': 'pose_create', 'payload': {'name': None, 'category': '서기'}},
                     {'action': 'lora_upload', 'payload': {'family_id': 'family', 'label': None, 'meta': {'note': '용도'}}},
                     {'action': 'lora_upload', 'payload': {'family_id': 123, 'label': 'v1', 'meta': {'note': '용도'}}}):
            with self.subTest(args=args), self.assertRaises(mp.PipelineError):
                mp.route(dict(args, request_key='text-key-1'))
        _, path, _ = mp.route({'action': 'recipe_pace', 'id': 'recipe', 'filters': {'refs': ''}})
        self.assertEqual(path, '/api/recipes/recipe/pace?refs=')

    def test_only_fixed_credential_child_receives_token(self):
        result = subprocess.CompletedProcess([], 0, '{"ok": true}', '')
        with patch.object(mst, 'load_config', return_value=self.config), patch.object(mlm, 'files_dir', return_value=self.box), \
                patch.object(mp.subprocess, 'run', return_value=result) as run, patch.dict(os.environ, {'MPIPE_TOKEN': 'untrusted-token'}):
            self.assertTrue(json.loads(mp.call(self.rec, {'action': 'usage'}))['ok'])
        argv = run.call_args.args[0]
        self.assertEqual(argv[:8], [str(mp.VAULT_RUN), '--project', 'crabs', '--item', mp.VAULT_ITEM, '--env', 'MPIPE_TOKEN=password', '--'])
        self.assertIn('-I', argv)
        self.assertNotIn('MPIPE_TOKEN', run.call_args.kwargs['env'])
        self.assertNotIn('PYTHONPATH', run.call_args.kwargs['env'])
        self.assertNotIn('PYTHONHOME', run.call_args.kwargs['env'])
        self.assertEqual(run.call_args.kwargs['stderr'], subprocess.DEVNULL)
        self.assertNotIn('untrusted-token', json.dumps(run.call_args.kwargs))
        sent = json.loads(run.call_args.kwargs['input'])
        self.assertEqual(sent, {'root': str(self.box), 'args': {'action': 'usage'}, 'upload_fd': None})
        with patch.object(mst, 'load_config', return_value=self.config), patch.object(mp.subprocess, 'run', side_effect=OSError('secret-value')):
            with self.assertRaises(mst.SessionError) as exc:
                mp.call(self.rec, {'action': 'usage'})
        self.assertNotIn('secret-value', str(exc.exception))


if __name__ == '__main__':
    unittest.main()
