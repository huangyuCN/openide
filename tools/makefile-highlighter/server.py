"""Local, highlighting-only Makefile LSP; never reads projects or runs recipes."""
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).with_name('lib')))
from pygments.lexers.make import MakefileLexer
from pygments.token import Comment, Keyword, Name, String

LEGEND = ['function', 'namespace', 'variable', 'selfKeyword', 'parameter']


class MakeLexer(MakefileLexer):
    # A tab-indented `if` belongs to the shell recipe, not Automake's preprocessor.
    r_special = re.compile(r'^(?!\t)' + MakefileLexer.r_special.pattern[1:])


def paint(cells, start, end, role):
    cells[start:end] = [role] * (end - start)


def lexical_roles(text):
    masked = re.sub(r'(?m)^(\t[ \t]*)([@+-]+)',
                    lambda m: m[1] + ' ' * len(m[2]), text)
    # Keep offsets stable while letting BashLexer recognize Make's escaped dollar.
    masked = masked.replace('$$', ' $')
    cells = [None] * len(text)
    comments = bytearray(len(text))
    for offset, token, value in MakeLexer().get_tokens_unprocessed(masked):
        end = min(offset + len(value), len(text))
        role = None
        if token in Comment:
            if token in Comment.Preproc:
                match = re.match(r'\s*([.\w-]+)', value)
                if match:
                    paint(cells, offset + match.start(1), offset + match.end(1), ('selfKeyword', 0))
            else:
                comments[offset:end] = b'\1' * (end - offset)
        elif token in Name.Function:
            role = ('function', 1)
        elif token in Name.Variable:
            role = ('variable', 0)
        elif token in Name.Builtin:
            role = ('namespace', 0)
        elif token in Keyword:
            role = ('selfKeyword', 0)
        elif token in String and token not in String.Escape:
            role = ('parameter', 0)
        if role:
            paint(cells, offset, end, role)
    return cells, comments


def command_roles(text, cells, comments):
    offset = 0
    for line in text.splitlines(keepends=True):
        if line.startswith('\t'):
            pattern = r'(?:^\t[ \t]*[@+-]*|[;&|]+\s*|\b(?:then|do)\s+)([\w./~-]+)'
            for match in re.finditer(pattern, line):
                a, b = offset + match.start(1), offset + match.end(1)
                if comments[a] or (cells[a] and cells[a][0] in ('parameter', 'selfKeyword')):
                    continue
                paint(cells, a, b, ('namespace', 0))
        offset += len(line)


def expansion_roles(text, cells, comments):
    patterns = [r'(?<!\$)\$\(([\w.-]+)(?=[)\s,])',
                r'(?<!\$)\$\{([\w.-]+)\}',
                r'\$\$[A-Za-z_][A-Za-z_0-9]*|\$[<@^?*+%|]']
    for pattern in patterns:
        for match in re.finditer(pattern, text):
            if comments[match.start()]:
                continue
            a, b = match.span(1) if match.lastindex else match.span()
            function = match.lastindex and text[match.end():match.end()+1] not in (')', '}')
            paint(cells, a, b, ('namespace' if function else 'variable', 0))


def highlight(text):
    cells, comments = lexical_roles(text)
    command_roles(text, cells, comments)
    expansion_roles(text, cells, comments)
    result, start = [], 0
    while start < len(text):
        end, role = start + 1, cells[start]
        while end < len(text) and cells[end] == role and text[end] != '\n':
            end += 1
        if role and text[start:end].strip():
            result.append((start, end, *role))
        start = end
    return result


def encode(text):
    positions, line, col = [], 0, 0
    for char in text:
        positions.append((line, col))
        if char == '\n':
            line, col = line + 1, 0
        else:
            col += 2 if ord(char) > 0xffff else 1
    positions.append((line, col))
    data, last_line, last_col = [], 0, 0
    for start, end, kind, flags in highlight(text):
        line, col = positions[start]
        end_line, end_col = positions[end]
        if end_line != line:
            end_col = col + len(text[start:end].rstrip('\n').encode('utf-16-le')) // 2
        # OpenIDEA leaves plain variable tokens unstyled, and namespaces have
        # their own inherited palette. Use its explicit global/builtin roles.
        if kind == 'variable':
            flags |= 4
        elif kind == 'namespace':
            kind, flags = 'function', flags | 2
        data.extend([line - last_line, col if line != last_line else col - last_col,
                     end_col - col, LEGEND.index(kind), flags])
        last_line, last_col = line, col
    return data


def read_message():
    headers = {}
    while line := sys.stdin.buffer.readline():
        if line in (b'\r\n', b'\n'):
            body = sys.stdin.buffer.read(int(headers.get(b'content-length', b'0')))
            return json.loads(body) if body else None
        key, _, value = line.partition(b':')
        headers[key.lower()] = value.strip()
    return None


def reply(request_id, result):
    body = json.dumps({'jsonrpc': '2.0', 'id': request_id, 'result': result}).encode()
    sys.stdout.buffer.write(f'Content-Length: {len(body)}\r\n\r\n'.encode() + body)
    sys.stdout.buffer.flush()


def main():
    documents = {}
    while message := read_message():
        method, params = message.get('method'), message.get('params') or {}
        result = None
        if method == 'initialize':
            result = {'capabilities': {'textDocumentSync': 1, 'semanticTokensProvider': {
                'legend': {'tokenTypes': LEGEND, 'tokenModifiers': ['declaration', 'defaultLibrary', 'global']},
                'full': True, 'range': False}}, 'serverInfo': {'name': 'Makefile Colors (Pygments)', 'version': '1.0'}}
        elif method == 'textDocument/didOpen':
            doc = params['textDocument']
            documents[doc['uri']] = doc['text']
        elif method == 'textDocument/didChange':
            for change in params['contentChanges']:
                documents[params['textDocument']['uri']] = change['text']
        elif method == 'textDocument/didClose':
            documents.pop(params['textDocument']['uri'], None)
        elif method == 'textDocument/semanticTokens/full':
            result = {'data': encode(documents.get(params['textDocument']['uri'], ''))}
        elif method == 'exit':
            break
        if 'id' in message:
            reply(message['id'], result)


if __name__ == '__main__':
    main()
