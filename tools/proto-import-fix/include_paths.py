"""Resolve static Makefile include paths without running Make."""

import os
from pathlib import Path
import re


ASSIGN = re.compile(r'^\s*(\w+)\s*(?::=|\?=|=)\s*([^#\n]+)', re.M)
MACRO = re.compile(r'\$\(([^()$]+)\)')
INCLUDE = re.compile(r'(?:^|\s|=)(?:-I[ \t]*|--proto_path[= \t]+)([\w./-]+)(?=\s|$)')


def expand(makefile, root):
    variables = dict(ASSIGN.findall(makefile))

    def substitute(match):
        expression = match[1].strip()
        name, _, path = expression.partition(' ')
        if name == 'dir' and path and '$' not in path:
            return os.path.dirname(path) + '/'
        if name == 'abspath' and path and '$' not in path:
            return os.path.abspath(root / path)
        return variables.get(expression, '$unsupported')

    content = makefile
    for _ in range(8):
        if len(content) > 200_000:
            return ''
        new = MACRO.sub(substitute, content)
        if new == content:
            return new
        content = new
    return content


def make_includes(root):
    try:
        file = root / 'Makefile'
        if file.is_symlink():
            return ()
        with file.open(encoding='utf-8') as f:
            makefile = f.read(100_000)
    except (OSError, UnicodeError):
        return ()
    result = {}
    for name in INCLUDE.findall(expand(makefile, root)):
        path = Path(os.path.abspath(root / name))
        if not path.is_relative_to(root.parent) or path == root.parent:
            continue
        if any(part.startswith('.') for part in path.relative_to(root.parent).parts):
            continue
        if path == path.resolve() and path.is_dir():
            result[path] = None
    return tuple(result)


def siblings(root, includes):
    return {os.path.relpath(path, root): path for path in includes if not path.is_relative_to(root)}


def matching_siblings(external, reference):
    result = []
    for label, base in external.items():
        file = base / reference
        if file.is_file() and file.resolve() == file:
            result.append(label)
    return result
