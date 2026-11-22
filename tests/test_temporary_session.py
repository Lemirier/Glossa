from __future__ import annotations

import io
import json
import logging
import tempfile
import threading
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
import main
import desktop_tools
import workspace_tools
from api_auth import api_headers
from cancellation import raise_if_cancelled
from conversation_context import ConversationContext
from memory_store import MemoryStore
from model_router import ModelOutput
from temporary_session import TemporarySessions, PrivacyLogFilter, PrivacyStream, clear_marker, marker_path, private_logs
from turn_store import TurnStore


class TemporarySessionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.base = Path(self.directory.name)
        self.saved = {name: getattr(main, name) for name in (
            'history', 'conversation_context', 'memory_store', 'temporary_sessions',
            '_normal_session_snapshot', 'current_mode', 'vision_mode_forced')}
        main.history = deque([{'role': 'user', 'content': 'ordinary message'}, {'role': 'assistant', 'content': 'ordinary reply'}])
        main.conversation_context = ConversationContext()
        main.memory_store = MemoryStore(self.base)
        main.memory_store.save_history(list(main.history))
        main.memory_store.set_summary('ordinary memory')
        main.memory_store.set_core_memory('ordinary core')
        main.temporary_sessions = TemporarySessions()
        main._normal_session_snapshot = None
        main.current_mode = 'normal'
        main.vision_mode_forced = False
        self.client = TestClient(main.app)
        self.headers = api_headers(main.API_TOKEN)
        self.log = self.base / 'private-test.log'
        self.handler = logging.FileHandler(self.log, encoding='utf-8')
        self.handler.addFilter(PrivacyLogFilter())
        self.logger = logging.getLogger('temporary-test')
        self.logger.setLevel(logging.INFO)
        self.logger.addHandler(self.handler)
        self.logger.propagate = False
        self.logger.info('ordinary diagnostic')
        self.baseline = self.files()

    def files(self):
        return {str(p.relative_to(self.base)): p.read_bytes() for p in self.base.rglob('*') if p.is_file()}

    def enter(self):
        result = self.client.post('/session/temporary', headers=self.headers)
        self.assertEqual(result.status_code, 200)
        return result.json()['session_id']

    def tearDown(self):
        main.temporary_sessions.end(main._leave_temporary_state, main.cancel_request_status)
        clear_marker()
        for name, value in self.saved.items():
            setattr(main, name, value)
        self.logger.removeHandler(self.handler)
        self.handler.close()
        self.client.close()
        self.directory.cleanup()

    def test_private_chat_reset_exit_and_stale_requests_never_touch_files(self):
        normal = main.history
        context = main.conversation_context
        sid = self.enter()
        self.assertEqual(marker_path().read_text(), 'active')
        self.assertEqual(list(main.history), [])
        with main.temporary_sessions.request_scope('private-direct', sid):
            snapshot = main.create_prompt_snapshot().content
            self.assertNotIn('ordinary memory', snapshot)
            self.assertNotIn('ordinary core', snapshot)
            with main.source_commit_scope([{'tool': 'attachment', 'name': 'PRIVATE-SENTINEL.txt', 'context': 'PRIVATE-SENTINEL-source'}]):
                main.remember_turn('PRIVATE-SENTINEL-user', 'PRIVATE-SENTINEL-answer')
            self.assertTrue(main.conversation_context.sources)
            self.logger.error('PRIVATE-SENTINEL-log')
            text_stream = io.StringIO()
            PrivacyStream(text_stream).write('PRIVATE-SENTINEL-stderr')
            self.assertEqual(text_stream.getvalue(), '')
            binary_stream = io.TextIOWrapper(io.BytesIO())
            PrivacyStream(binary_stream).buffer.write(b'PRIVATE-SENTINEL-binary')
            self.assertEqual(binary_stream.buffer.getvalue(), b'')
            main.archive_and_clear_history()
            self.assertFalse(main.history)
            self.assertFalse(main.conversation_context.sources)
            main.remember_turn('PRIVATE-SENTINEL-user2', 'PRIVATE-SENTINEL-answer2')
        self.assertEqual(self.files(), self.baseline)
        self.assertEqual(self.client.get('/memory', headers=self.headers).json()['summary'], '')
        self.assertEqual(self.client.put('/memory', headers=self.headers, json={'summary': 'PRIVATE-SENTINEL'}).status_code, 403)
        self.assertEqual(self.client.put('/core-memory', headers=self.headers, json={'content': 'PRIVATE-SENTINEL'}).status_code, 403)
        self.assertEqual(self.client.delete('/memory', headers=self.headers).status_code, 403)
        self.assertFalse(self.client.post('/session/exit', headers=self.headers).json()['temporary'])
        self.assertIs(main.history, normal)
        self.assertIs(main.conversation_context, context)
        self.assertIsNone(main._normal_session_snapshot)
        self.assertFalse(marker_path().exists())
        stale = self.client.post('/chat', headers=self.headers, json={'message': 'PRIVATE-SENTINEL-late', 'session_id': sid})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()['error'], 'session_changed')
        late_headers = {**self.headers, 'X-Glossa-Session-ID': sid}
        self.assertEqual(self.client.put('/memory', headers=late_headers, json={'summary': 'PRIVATE-SENTINEL-late'}).status_code, 403)
        with private_logs():
            self.logger.exception('PRIVATE-SENTINEL-late-worker')
        self.assertEqual(self.files(), self.baseline)
        self.logger.info('ordinary logging resumed')
        self.assertIn(b'ordinary logging resumed', self.log.read_bytes())

    def test_actual_chat_path_and_stream_use_only_volatile_history(self):
        sid = self.enter()
        with patch('main.handle_desktop_tool', return_value=None), \
             patch('main.generate_model_response', return_value=ModelOutput(text='PRIVATE-SENTINEL-answer')), \
             patch('main.generate_model_response_with_progress', return_value=ModelOutput(text='PRIVATE-SENTINEL-answer')), \
             patch('main.self_check_generated_code', side_effect=lambda output, *args: output), \
             patch.object(main.memory_store, 'save_history') as save, \
             patch.object(main.memory_store, 'append_pending') as pending:
            result = self.client.post('/chat', headers=self.headers, json={'message': '请回答 PRIVATE-SENTINEL', 'session_id': sid}).json()
            self.assertTrue(result['temporary'])
            self.assertEqual(result['session_id'], sid)
            self.assertIn('PRIVATE-SENTINEL-answer', result['reply'])
            stream = self.client.post('/chat/stream', headers=self.headers, json={'message': '继续 PRIVATE-SENTINEL', 'session_id': sid})
            self.assertEqual(stream.status_code, 200)
            self.assertIn('PRIVATE-SENTINEL-answer', stream.text)
            save.assert_not_called()
            pending.assert_not_called()
        self.assertGreaterEqual(len(main.history), 2)
        self.client.post('/session/exit', headers=self.headers)
        self.assertEqual(self.files(), self.baseline)

    def test_exit_cancels_inflight_generation_before_restoring_normal(self):
        sid = self.enter()
        entered = threading.Event()
        release = threading.Event()
        results = []
        def blocked(*args):
            entered.set()
            release.wait(2)
            raise_if_cancelled()
            main.remember_turn('PRIVATE-SENTINEL', 'must not commit')
        def worker():
            results.append(main.process_chat(main.ChatRequest(message='PRIVATE-SENTINEL', request_id='private-inflight', session_id=sid)))
        with patch('main._process_chat_active', side_effect=blocked):
            thread = threading.Thread(target=worker)
            thread.start()
            self.assertTrue(entered.wait(2))
            status = main.temporary_sessions.end(main._leave_temporary_state, main.cancel_request_status, timeout=0.01)
            self.assertTrue(status['ending'])
            self.assertTrue(marker_path().exists())
            release.set()
            thread.join(2)
            self.assertFalse(thread.is_alive())
        result = json.loads(results[0].body)
        self.assertEqual(result['error'], 'request_cancelled')
        self.assertTrue(result['temporary'])
        self.assertTrue(self.client.post('/session/exit', headers=self.headers).json()['ok'])
        self.assertEqual(self.files(), self.baseline)

    def test_private_failure_and_duplicate_request_remain_safe(self):
        sid = self.enter()
        with patch('main._process_chat_active', side_effect=RuntimeError('PRIVATE-SENTINEL-exception')):
            response = main.process_chat(main.ChatRequest(message='PRIVATE-SENTINEL', session_id=sid))
        self.assertNotIn('PRIVATE-SENTINEL', response.body.decode())
        self.assertEqual(json.loads(response.body)['error'], 'temporary_request_failed')
        with main.temporary_sessions.request_scope('duplicate', sid):
            result = main.process_chat(main.ChatRequest(message='PRIVATE-SENTINEL', session_id=sid, request_id='duplicate'))
            self.assertEqual(json.loads(result.body)['error'], 'request_id_conflict')
            self.assertEqual(main.temporary_sessions.status()['active_requests'], 1)
        self.assertEqual(self.files(), self.baseline)

    def test_recording_and_generated_code_cannot_write(self):
        sid = self.enter()
        with main.temporary_sessions.request_scope('private-code', sid), \
             patch('workspace_tools.execute_designated_tool') as manager:
            self.assertFalse(desktop_tools.capture_screenshot()['ok'])
            self.assertFalse(desktop_tools.record_screen(5)['ok'])
            result = workspace_tools.execute_workspace_tool('workspace_write', {'path': 'PRIVATE-SENTINEL.py', 'content': 'PRIVATE-SENTINEL'})
            self.assertFalse(result['ok'])
            output = ModelOutput(text='code', workspace={'kind': 'code', 'content': 'PRIVATE-SENTINEL', 'language': 'python'})
            main.persist_generated_workspace(output)
            self.assertFalse(output.workspace['saved'])
            manager.assert_not_called()
        self.assertEqual(self.files(), self.baseline)

    def test_ram_ledger_supports_pages_and_clear_without_creating_directory(self):
        root = self.base / 'never-created'
        store = TurnStore(root, memory_only=True)
        store.append_turn(request_id='private', user_text='PRIVATE-SENTINEL', assistant_text='PRIVATE-SENTINEL-answer')
        self.assertEqual(store.status()['turns_in_memory'], 1)
        self.assertEqual(store.list_turn_page()['total'], 1)
        self.assertFalse(root.exists())
        store.clear()
        self.assertEqual(store.status()['turns_in_memory'], 0)

    def test_private_cpp_check_and_debug_capture_never_create_files(self):
        import code_check
        sid = self.enter()
        with main.temporary_sessions.request_scope('private-compiler', sid), \
             patch('code_check.find_c_compiler', return_value='gcc'), \
             patch('code_check.tempfile.TemporaryDirectory') as directory, \
             patch('code_check.subprocess.run') as run:
            run.return_value.returncode = 0
            run.return_value.stderr = ''
            code_check.check_c_family('int main() { return 0; }', 'cpp')
            self.assertIn('-fsyntax-only', run.call_args.args[0])
            self.assertEqual(run.call_args.args[0][-1], '-')
            self.assertEqual(run.call_args.kwargs['input'], 'int main() { return 0; }')
            directory.assert_not_called()
            from unittest.mock import Mock
            image = Mock()
            main.screen_context_provider._save_debug_screenshot(image)
            image.save.assert_not_called()
        self.assertEqual(self.files(), self.baseline)

    def test_late_access_logs_do_not_record_private_endpoint_traces(self):
        sid = self.enter()
        self.client.post('/session/exit', headers=self.headers)
        guard = PrivacyLogFilter()
        for path in ('/chat', '/chat/stream', '/session/temporary', '/session/exit'):
            record = logging.LogRecord('uvicorn.access', logging.INFO, '', 0, '%s - "%s %s HTTP/%s" %s', ('127.0.0.1', 'POST', path, '1.1', 200), None)
            self.assertFalse(guard.filter(record))
        self.assertFalse(marker_path().exists())
        self.assertEqual(self.files(), self.baseline)

    def test_attachment_parser_inherits_private_context_for_late_logs(self):
        import attachments
        sid = self.enter()
        source = attachments.AttachmentSource(0, self.base / 'dummy.txt', 'dummy.txt', 1, 'text')
        def extract(*args, **kwargs):
            from temporary_session import request_session_id, privacy_active
            self.assertEqual(request_session_id(), sid)
            self.assertTrue(privacy_active())
            self.logger.warning('PRIVATE-SENTINEL-parser')
            return 'PRIVATE-SENTINEL', 'utf-8', False
        with main.temporary_sessions.request_scope('private-parser', sid), patch('attachments._extract_source', side_effect=extract):
            value = attachments._extract_with_deadline(source, 100, vision_describer=None, ocr_extractor=None)
            self.assertEqual(value[0], 'PRIVATE-SENTINEL')
        self.assertEqual(self.files(), self.baseline)

    def test_simultaneous_exit_requests_restore_normal_history_exactly_once(self):
        sid = self.enter()
        normal = main._normal_session_snapshot[0]
        results = []
        ready = threading.Barrier(3)
        def end():
            ready.wait()
            results.append(main.temporary_sessions.end(main._leave_temporary_state, lambda _: None))
        with main.temporary_sessions.request_scope('blocked-exit', sid):
            threads = [threading.Thread(target=end) for _ in range(2)]
            for thread in threads:
                thread.start()
            ready.wait()
            # Wait until both exit callers have reached the condition wait.
            import time
            deadline = time.monotonic() + 1
            while time.monotonic() < deadline:
                with main.temporary_sessions._condition:
                    waiting = len(main.temporary_sessions._condition._waiters)
                if waiting == 2:
                    break
                time.sleep(0.005)
            self.assertEqual(waiting, 2)
        for thread in threads:
            thread.join(2)
            self.assertFalse(thread.is_alive())
        self.assertEqual(len(results), 2)
        self.assertIs(main.history, normal)
        self.assertEqual(len(main.history), 2)
        self.assertEqual(self.files(), self.baseline)


if __name__ == '__main__':
    unittest.main()
