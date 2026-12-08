"""Wrap the installed Buf language server and add a local-only code action."""

import json
import os
from pathlib import Path
from queue import Empty, Queue
import shutil
import subprocess
import sys
from threading import Thread
import time

from imports import (
    IMPORT, FixError, buf_config, config_for, file_uri, has_config, import_roots, load, scan, store,
    validate, workspace_dir,
)
from include_paths import make_includes


COMMAND = 'openidea.proto-fix.addLocalImportRoot'
LOCAL_INIT = 'openidea-proto-fix/reinitialize'
MISSING = 'imported file does not exist'


def real_buf():
    override = os.environ.get('OPENIDEA_PROTO_BUF')
    if override:
        if os.access(override, os.X_OK):
            return override
        raise RuntimeError('OPENIDEA_PROTO_BUF 未指向可执行的 Buf')
    managed = Path.home() / 'Library/Application Support/ai.l0ng.openidea/tools'
    for candidate in (managed / 'buf/bin/buf', managed / 'buf/buf/bin/buf'):
        if os.access(candidate, os.X_OK):
            return str(candidate)
    path = shutil.which('buf')
    if path:
        return path
    raise RuntimeError('找不到 Buf，请先在 OpenIDEA 安装 Buf 或设置 OPENIDEA_PROTO_BUF')


def read_frame(stream):
    headers = {}
    while line := stream.readline(8192):
        if not line.strip():
            size = int(headers['content-length'])
            if not 0 < size <= 32 * 1024 * 1024:
                raise ValueError('LSP frame size')
            data = stream.read(size)
            return json.loads(data) if len(data) == size else None
        key, _, value = line.decode('ascii').partition(':')
        headers[key.lower()] = value.strip()
    return None


def write_frame(stream, message):
    body = json.dumps({'jsonrpc': '2.0', **message}).encode('utf-8')
    stream.write(f'Content-Length: {len(body)}\r\n\r\n'.encode() + body)
    stream.flush()


def read_messages(stream, sender, events):
    try:
        while (message := read_frame(stream)) is not None:
            events.put((sender, message))
    except (OSError, ValueError, KeyError) as exc:
        print(f'Proto Import Fix: LSP 通信错误 ({type(exc).__name__})', file=sys.stderr)
    finally:
        events.put((sender, None))


class Backend:
    def __init__(self, buf, root, events, config=None):
        args = [buf, 'lsp', 'serve']
        if config:
            args += ['--config', buf_config(config)]
        self.process = subprocess.Popen(args, cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        Thread(target=read_messages, args=(self.process.stdout, self, events), daemon=True).start()

    def send(self, message):
        write_frame(self.process.stdin, message)

    def stop(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.process.stdin.close()


def offset(text, position):
    lines = text.split('\n')
    line, col = position['line'], position['character']
    prefix = len(lines[line].encode('utf-16-le')[:2 * col].decode('utf-16-le'))
    return sum(len(x) + 1 for x in lines[:line]) + prefix


def change_text(doc, params):
    text = doc['text']
    for change in params['contentChanges']:
        if 'range' in change:
            r = change['range']
            text = text[:offset(text, r['start'])] + change['text'] + text[offset(text, r['end']):]
        else:
            text = change['text']
    return {**doc, **params['textDocument'], 'text': text}


def intersects(diagnostic, selection):
    key = lambda p: (p['line'], p['character'])
    target = diagnostic['range']
    return key(target['start']) <= key(selection['end']) and key(selection['start']) <= key(target['end'])


class Relay:
    def __init__(self, buf):
        self.buf = buf
        self.events = Queue(maxsize=128)
        self.deferred = []
        self.docs = {}
        self.requests = {}
        self.offers = {}
        self.diagnostics = {}
        self.root = None
        self.backend = None
        self.config = None
        self.init = None
        self.offered_index = None

    @staticmethod
    def send(message):
        write_frame(sys.stdout.buffer, message)

    def start(self, init):
        self.init = init
        params = init.get('params', {})
        folders = params.get('workspaceFolders') or []
        root = file_uri(folders[0]['uri'] if len(folders) == 1 else (params.get('rootUri') or ''))
        if len(folders) <= 1 and root and root.is_dir() and not has_config(root):
            self.root = root
            self.config = load(root)
        self.backend = self.spawn_backend(self.config, init, root if root and root.is_dir() else None)

    def spawn_backend(self, cfg, init, root):
        base = workspace_dir(root, cfg)
        if base != root:
            params = {**init['params'], 'rootUri': base.as_uri(), 'rootPath': str(base),
                      'workspaceFolders': [{'uri': base.as_uri(), 'name': base.name}]}
            init = {**init, 'params': params}
        backend = Backend(self.buf, base, self.events, cfg)
        backend.send(init)
        return backend

    def action_list(self, params):
        if not self.root:
            return []
        context = params.get('context', {})
        if context.get('only') and 'quickfix' not in context['only']:
            return []
        uri = params.get('textDocument', {}).get('uri', '')
        source = file_uri(uri)
        doc = self.docs.get(uri)
        if not source or not doc or not source.is_relative_to(self.root) or has_config(self.root, source):
            return []
        lines = doc['text'].split('\n')
        out = []
        included = make_includes(self.root)
        diagnostics = context.get('diagnostics') or self.diagnostics.get(uri, [])
        for d in diagnostics:
            if not d.get('message', '').startswith(MISSING) or d.get('source', 'buf-lsp') != 'buf-lsp':
                continue
            if not intersects(d, params['range']):
                continue
            n = d['range']['start']['line']
            match = IMPORT.match(lines[n]) if 0 <= n < len(lines) else None
            if not match:
                continue
            ref = match.group(1)
            try:
                if self.offered_index is None or time.monotonic() - self.offered_index[0] > 2:
                    self.offered_index = (time.monotonic(), scan(self.root))
                roots = import_roots(self.root, self.offered_index[1], ref, included)
            except FixError:
                continue
            for directory in roots[:12]:
                args = (uri, ref, directory)
                self.offers[args] = doc['version']
                title = f'添加 Proto 导入目录：{directory}'
                out.append({'title': title, 'kind': 'quickfix', 'isPreferred': len(roots) == 1,
                            'diagnostics': [d], 'command': {'title': title, 'command': COMMAND, 'arguments': args}})
        if len(self.offers) > 1000:
            self.offers = dict(list(self.offers.items())[-1000:])
        return out

    def receive_client(self, m):
        method = m.get('method')
        params = m.get('params') or {}
        if method == 'initialize':
            self.start(m)
            return
        if not self.backend:
            return
        doc = params.get('textDocument', {})
        uri = doc.get('uri')
        if method == 'textDocument/didOpen' and self.root:
            self.docs[uri] = doc
        elif method == 'textDocument/didClose':
            self.docs.pop(uri, None)
            self.diagnostics.pop(uri, None)
        elif method == 'textDocument/didChange' and uri in self.docs:
            self.docs[uri] = change_text(self.docs[uri], params)
            self.diagnostics.pop(uri, None)
        elif method == 'workspace/executeCommand' and params.get('command') == COMMAND:
            self.apply(m['id'], params.get('arguments', []))
            return
        if method and 'id' in m:
            self.requests[m['id']] = (method, params)
        self.backend.send(m)

    def receive_backend(self, m):
        if m.get('method') == 'textDocument/publishDiagnostics':
            params = m['params']
            if params['uri'] in self.docs:
                self.diagnostics[params['uri']] = params['diagnostics']
        if 'id' in m and 'result' in m and 'method' not in m:
            if m['id'] == self.init['id'] and self.root:
                caps = m['result']['capabilities']
                commands = caps.setdefault('executeCommandProvider', {}).setdefault('commands', [])
                if COMMAND not in commands:
                    commands.append(COMMAND)
            request = self.requests.pop(m['id'], None)
            if request and request[0] == 'textDocument/codeAction':
                actions = self.action_list(request[1])
                if actions:
                    m['result'] = (m['result'] or []) + actions
        elif 'id' in m and 'error' in m and 'method' not in m:
            self.requests.pop(m['id'], None)
        self.send(m)

    def restart_with(self, cfg):
        fresh = self.spawn_backend(cfg, {**self.init, 'id': LOCAL_INIT}, self.root)
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                try:
                    sender, m = self.events.get(timeout=max(0, deadline - time.monotonic()))
                except Empty:
                    break
                if sender is not fresh:
                    self.deferred.append((sender, m))
                    continue
                if m is None or m.get('id') == LOCAL_INIT and 'result' not in m:
                    raise FixError('Buf 无法加载新的导入配置')
                if m.get('id') == LOCAL_INIT:
                    fresh.send({'method': 'initialized', 'params': {}})
                    for doc in self.docs.values():
                        fresh.send({'method': 'textDocument/didOpen', 'params': {'textDocument': doc}})
                    store(self.root, cfg)
                    return fresh
                self.deferred.append((sender, m))
            raise FixError('Buf 重检启动超时')
        except Exception:
            fresh.stop()
            raise

    def apply(self, request, args):
        try:
            if not self.root or len(args) != 3 or not all(isinstance(x, str) for x in args):
                raise FixError('快速修复参数不完整')
            uri, reference, chosen = args
            source = file_uri(uri)
            doc = self.docs.get(uri)
            if not source or not doc or self.offers.get(tuple(args)) != doc['version']:
                raise FixError('文件已变化，请重新打开快速修复')
            if not source.is_relative_to(self.root) or has_config(self.root, source):
                raise FixError('项目已经有 Buf 配置，请先检查该配置')
            if source.read_text(encoding='utf-8') != doc['text'].replace('\r\n', '\n'):
                raise FixError('请先保存协议文件，再运行快速修复')
            old = [m['path'] for m in (self.config or {}).get('modules', [])]
            if workspace_dir(self.root, self.config) != self.root:
                old = []
            cfg = config_for(self.root, source, reference, chosen, old)
            validate(self.buf, self.root, source, cfg)
            fresh = self.restart_with(cfg)
            old_backend, self.backend = self.backend, fresh
            self.config = cfg
            self.offers.clear()
            self.diagnostics.clear()
            for id in self.requests:
                self.send({'id': id, 'error': {'code': -32801, 'message': 'Buf workspace changed'}})
            self.requests.clear()
            old_backend.stop()
            self.send({'id': request, 'result': None})
        except (FixError, OSError, UnicodeError) as e:
            self.send({'id': request, 'error': {'code': -32001, 'message': str(e)}})
            self.send({'method': 'window/showMessage', 'params': {'type': 2, 'message': str(e)}})

    def run(self):
        Thread(target=read_messages, args=(sys.stdin.buffer, None, self.events), daemon=True).start()
        try:
            while True:
                sender, m = self.deferred.pop(0) if self.deferred else self.events.get()
                if sender is None:
                    if m is None:
                        break
                    self.receive_client(m)
                    if m.get('method') == 'exit':
                        break
                elif sender is self.backend:
                    if m is None:
                        break
                    self.receive_backend(m)
        finally:
            if self.backend:
                self.backend.stop()


def main():
    try:
        args = sys.argv[1:]
        buf = real_buf()
        if args != ['lsp', 'serve']:
            return subprocess.call([buf, *args])
        Relay(buf).run()
        return 0
    except (OSError, RuntimeError, ValueError) as exc:
        print(f'Proto Import Fix: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
