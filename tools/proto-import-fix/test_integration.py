import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
import tempfile
from threading import Thread
import time
import unittest


ROOT = Path(__file__).parent
PROTO = 'syntax = "proto3";\npackage demo.v1;\nimport "google/api/types.proto";\nmessage Demo { google.api.Kind kind = 1; }\n'
DEP = 'syntax = "proto3";\npackage google.api;\nmessage Kind {}\n'
BUF = os.environ.get('OPENIDEA_PROTO_BUF')


class LSP:
    def __init__(self, command, root, state):
        self.p = subprocess.Popen(command, cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  env={**os.environ, 'OPENIDEA_PROTO_STATE': str(state)})
        self.received = Queue()
        Thread(target=self._read, daemon=True).start()

    def _read(self):
        pipe = self.p.stdout
        while header := pipe.readline():
            size = int(header.partition(b':')[2])
            while pipe.readline().strip():
                pass
            self.received.put(json.loads(pipe.read(size)))

    def send(self, method, params, id=None):
        msg = dict(jsonrpc='2.0', method=method, params=params)
        if id is not None:
            msg['id'] = id
        b = json.dumps(msg).encode()
        self.p.stdin.write(f'Content-Length: {len(b)}\r\n\r\n'.encode() + b)
        self.p.stdin.flush()

    def read(self, predicate, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                item = self.received.get(timeout=max(0, deadline - time.monotonic()))
            except Empty:
                break
            if predicate(item):
                return item
        raise AssertionError('Expected LSP message did not arrive')

    def close(self):
        if self.p.poll() is None:
            self.p.stdin.close()
            try:
                self.p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.p.kill(); self.p.wait(timeout=3)
        self.p.stdin.close()
        self.p.stdout.close()


class QuickFixIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='proto-import-test-')
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name).resolve()
        self.project = base / 'repo with spaces'
        self.state = base / 'user config'
        self.file = self.put('api/demo.proto', PROTO)
        self.put('third_party/google/api/types.proto', DEP)
        self.uri = self.file.as_uri()

    def put(self, rel, text):
        p = self.project / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    def start(self, text=PROTO):
        cmd = [sys.executable, str(ROOT / 'quickfix.py'), 'lsp', 'serve']
        client = LSP(cmd, self.project, self.state)
        self.addCleanup(client.close)
        client.send('initialize', {'rootUri': self.project.as_uri(), 'capabilities': {},
                                    'workspaceFolders': [{'uri': self.project.as_uri(), 'name': 'demo'}]}, 1)
        init = client.read(lambda m: m.get('id') == 1)['result']['capabilities']
        self.assertIn('definitionProvider', init)
        client.send('initialized', {})
        client.send('textDocument/didOpen', {'textDocument': {'uri': self.uri, 'languageId': 'proto',
                                                             'text': text, 'version': 1}})
        return client

    def diagnostics(self, client, predicate=lambda _: True):
        msg = client.read(lambda m: m.get('method') == 'textDocument/publishDiagnostics'
                          and m['params']['uri'] == self.uri and predicate(m['params']['diagnostics']))
        return msg['params']['diagnostics']

    def actions(self, client, diagnostics, send_diagnostics=True):
        d = next(x for x in diagnostics if 'imported file does not exist' in x['message'])
        client.send('textDocument/codeAction', {'textDocument': {'uri': self.uri}, 'range': d['range'],
                                                'context': {'diagnostics': [d] if send_diagnostics else [],
                                                            'only': ['quickfix']}}, 2)
        return [x for x in client.read(lambda m: m.get('id') == 2)['result'] or []
                if x.get('command', {}).get('command') == 'openidea.proto-fix.addLocalImportRoot']

    def apply(self, client, action):
        command = action['command']
        client.send('workspace/executeCommand', {'command': command['command'], 'arguments': command['arguments']}, 3)
        return client.read(lambda m: m.get('id') == 3)

    def test_one_click_rechecks_open_file_and_keeps_fix_on_reopen(self):
        client = self.start()
        actions = self.actions(client, self.diagnostics(client), send_diagnostics=False)
        self.assertEqual(len(actions), 1)
        self.assertIn('third_party', actions[0]['title'])
        result = self.apply(client, actions[0]); self.assertNotIn('error', result)
        self.diagnostics(client, lambda d: not d)
        self.assertEqual(self.file.read_text(), PROTO)
        self.assertFalse((self.project / 'buf.yaml').exists())
        self.assertEqual(len(list(self.state.glob('*.json'))), 1)
        reopened = self.start(); self.assertEqual(self.diagnostics(reopened), [])

    def test_two_matches_are_explicit_choices_and_bad_candidate_changes_nothing(self):
        self.put('other/google/api/types.proto', DEP.replace('Kind', 'Other'))
        client = self.start()
        actions = self.actions(client, self.diagnostics(client))
        self.assertEqual(len(actions), 2)
        self.assertFalse(self.state.exists())
        failed = self.apply(client, next(a for a in actions if 'other' in a['title']))
        self.assertIn('error', failed)
        self.assertFalse(self.state.exists())

    def test_makefile_sibling_include_keeps_real_uris(self):
        sdk = self.project.parent / 'framework'
        route = sdk / 'api/framework/v1/route.proto'
        route.parent.mkdir(parents=True)
        route.write_text(DEP)
        self.put('Makefile', 'FRAMEWORK_BIN ?= ../framework/bin\n'
                 'FRAMEWORK_DIR ?= $(dir $(FRAMEWORK_BIN))\n'
                 'PROTO_INC := -I. -Ithird_party -I$(abspath $(FRAMEWORK_DIR))\n')
        self.put('api/common/v1/info.proto', DEP.replace('Kind', 'Info'))
        text = PROTO.replace('google/api/types.proto', 'api/framework/v1/route.proto').replace(
            'message Demo {', 'import "api/common/v1/info.proto";\nmessage Demo { google.api.Info info = 2;')
        self.file.write_text(text)
        client = self.start(text)
        actions = self.actions(client, self.diagnostics(client))
        self.assertEqual([action['title'] for action in actions], ['添加 Proto 导入目录：../framework'])
        self.assertNotIn('error', self.apply(client, actions[0]))
        self.diagnostics(client, lambda d: not d)
        reopened = self.start(text)
        self.assertEqual(self.diagnostics(reopened), [])
        reopened.send('textDocument/definition', {'textDocument': {'uri': self.uri},
                                                  'position': {'line': 2, 'character': 15}}, 4)
        definition = reopened.read(lambda m: m.get('id') == 4)['result']
        self.assertEqual(definition[0]['uri'], route.as_uri())

    def test_existing_workspace_config_is_respected(self):
        self.put('buf.yaml', 'version: v2\nmodules:\n  - path: api\n')
        client = self.start()
        self.assertEqual(self.actions(client, self.diagnostics(client)), [])

    def test_missing_dependency_with_no_local_match_offers_no_guess(self):
        (self.project / 'third_party/google/api/types.proto').unlink()
        client = self.start()
        self.assertEqual(self.actions(client, self.diagnostics(client)), [])


if __name__ == '__main__':
    unittest.main()
