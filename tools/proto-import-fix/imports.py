"""Find checked-out imports and build a private Buf workspace description."""

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
import time
from urllib.parse import urlsplit, unquote

from include_paths import make_includes, matching_siblings, siblings


IMPORT = re.compile(r"""^\s*import\s+(?:(?:weak|public)\s+)?["']([^"'\r\n]+\.proto)["']\s*;""", re.M)
SKIP = {'node_modules', '__pycache__', 'dist', 'build', 'bin', 'tmp'}
COMMON = ('src/main/proto', 'src/test/proto', 'api', 'proto', 'protobuf', 'protos')
RULES = ['PACKAGE_DEFINED', 'IMPORT_USED']


class FixError(Exception):
    pass


def file_uri(uri):
    u = urlsplit(uri)
    if u.scheme != 'file' or u.netloc not in ('', 'localhost'):
        return None
    path = unquote(u.path)
    if os.name == 'nt' and re.match(r'^/[A-Za-z]:', path):
        path = path[1:]
    return Path(path).resolve() if path else None


def relative_path(value):
    if not isinstance(value, str) or not value or '\\' in value or '\0' in value:
        raise FixError('路径格式无效')
    p = PurePosixPath(value)
    if p.is_absolute() or ':' in value or '..' in p.parts:
        raise FixError('路径超出当前项目')
    return p


def has_config(root, source=None):
    folder = source.parent if source is not None else root
    while folder.is_relative_to(root):
        if any((folder / name).is_file() for name in ('buf.yaml', 'buf.work.yaml')):
            return True
        if folder == root:
            break
        folder = folder.parent
    return False


def safe_join(root, path):
    try:
        return (root / relative_path(path)).resolve().relative_to(root)
    except ValueError as exc:
        raise FixError('路径超出当前项目') from exc


def scan(root):
    """Only inspect local project files, under a time and size limit."""
    by_name = {}
    deadline = time.monotonic() + 0.65
    count = 0
    for directory, folders, files in os.walk(root, followlinks=False):
        folders[:] = sorted(d for d in folders if not d.startswith('.') and d not in SKIP)
        count += len(files) + len(folders)
        if count > 35000 or time.monotonic() > deadline:
            raise FixError('项目较大，未能在限定时间内确定导入目录')
        for name in files:
            if name.endswith('.proto'):
                p = Path(directory) / name
                if not p.is_symlink():
                    f = p.relative_to(root)
                    by_name.setdefault(name, []).append(PurePosixPath(f.as_posix()))
    return by_name


def candidates(index, reference):
    p = relative_path(reference)
    return sorted({PurePosixPath(*file.parts[:-len(p.parts)]).as_posix()
                   for file in index.get(p.name, []) if file.parts[-len(p.parts):] == p.parts})


def local_file(root, name):
    try:
        p = root / safe_join(root, name)
        if p.stat().st_size <= 2_000_000 and p.is_file():
            return p.read_text(encoding='utf-8')
    except (OSError, UnicodeError, FixError):
        pass
    return ''


def source_root(root, source):
    folder = source.relative_to(root).parent
    literal = [path.relative_to(root).as_posix() for path in make_includes(root) if path.is_relative_to(root)]
    for name in [*literal, *COMMON]:
        try:
            candidate = safe_join(root, name)
        except FixError:
            continue
        if folder.is_relative_to(candidate):
            return candidate.as_posix()
    return folder.as_posix()


def import_roots(root, index, reference, included):
    path = relative_path(reference)
    external = siblings(root, included) if root in included else {}
    return candidates(index, reference) + matching_siblings(external, path)


def config_for(root, source, reference, chosen, old):
    index = scan(root)
    included = make_includes(root)
    external = siblings(root, included)
    if external and root in included:
        return config_with_siblings(root, index, reference, chosen, included, external)

    if chosen not in candidates(index, reference):
        raise FixError('导入路径已变化，请重新打开快速修复')
    roots = {safe_join(root, name).as_posix() for name in old}
    if not any(source.is_relative_to(root / name) for name in roots):
        roots.add(source_root(root, source))
    roots.add(chosen)

    visited = set()
    pending = [source.relative_to(root).as_posix()]
    while pending:
        name = pending.pop()
        if name in visited:
            continue
        if len(visited) >= 400:
            raise FixError('导入链过大，无法安全推断全部依赖')
        visited.add(name)
        for dependency in IMPORT.findall(local_file(root, name)):
            matches = candidates(index, dependency)
            selected = sorted(roots.intersection(matches))
            if len(selected) == 0 and len(matches) == 1:
                selected = matches
                roots.add(matches[0])
            if len(selected) == 1:
                pending.append((PurePosixPath(selected[0]) / dependency).as_posix())

    paths = [PurePosixPath(p) for p in sorted(roots)]
    modules = []
    for p in paths:
        inner = [q.as_posix() for q in paths if q != p and q.is_relative_to(p)]
        modules.append({'path': p.as_posix(), **({'excludes': inner} if inner else {})})
    return {'version': 'v2', 'modules': modules, 'lint': {'use': RULES}}


def config_with_siblings(root, index, reference, chosen, included, external):
    if chosen not in import_roots(root, index, reference, included):
        raise FixError('导入路径已变化，请重新打开快速修复')
    local = [path for path in included if path.is_relative_to(root)]
    modules = []
    for path in local:
        excludes = [child.relative_to(root.parent).as_posix() for child in local
                    if child != path and child.is_relative_to(path)]
        row = {'path': path.relative_to(root.parent).as_posix()}
        if excludes:
            row['excludes'] = excludes
        modules.append(row)
    external_dirs = external_import_dirs(root, index, reference, chosen, local, external)
    for base, paths in sorted(external_dirs.items()):
        includes = sorted(path.relative_to(root.parent).as_posix() for path in paths)
        row = {'path': base.relative_to(root.parent).as_posix(), 'includes': includes}
        modules.append(row)
    return {'parent_workspace': True, 'version': 'v2', 'modules': modules, 'lint': {'use': RULES}}


def external_import_dirs(root, index, reference, chosen, local, external):
    pending = [root / file for files in index.values() for file in files]
    visited = set()
    result = {}
    while pending:
        file = pending.pop()
        if file in visited:
            continue
        if len(visited) >= 500:
            raise FixError('导入链过大，无法安全推断全部依赖')
        visited.add(file)
        for dependency in IMPORT.findall(local_file(root.parent, file.relative_to(root.parent).as_posix())):
            path = relative_path(dependency)
            if dependency == reference and chosen in external:
                labels = [chosen]
            elif any((base / path).is_file() for base in local):
                continue
            else:
                labels = matching_siblings(external, path)
            if len(labels) == 1:
                base = external[labels[0]]
                result.setdefault(base, set()).add((base / path).parent)
                pending.append(base / path)
    return result


def workspace_dir(root, cfg):
    return root.parent if (cfg or {}).get('parent_workspace') else root


def buf_config(cfg):
    return json.dumps({k: v for k, v in cfg.items() if k != 'parent_workspace'}, separators=(',', ':'))


def validate(buf, root, source, cfg):
    base = workspace_dir(root, cfg)
    args = [buf, 'build', '--config', buf_config(cfg),
            '--path', source.relative_to(base).as_posix(), '-o', os.devnull]
    try:
        result = subprocess.run(args, cwd=base, text=True, errors='replace',
                                capture_output=True, timeout=8)
    except subprocess.TimeoutExpired as exc:
        raise FixError('Buf 校验超时，未保存导入路径') from exc
    if result.returncode:
        error = next(iter(result.stderr.strip().splitlines()), '原因未知')
        raise FixError(f'Buf 校验失败，未保存导入路径：{error[:500]}')


def state_file(root):
    base = Path(os.environ.get('OPENIDEA_PROTO_STATE', Path.home() / '.openidea-proto-import-fix')).resolve()
    if base.is_relative_to(root):
        raise FixError('个人配置目录应在业务项目之外')
    key = hashlib.sha256(os.fsencode(root)).hexdigest()[:32]
    return base / f'{key}.json'


def load(root):
    try:
        raw = json.loads(state_file(root).read_text(encoding='utf-8'))
        base = workspace_dir(root, raw)
        allowed = [root, *siblings(root, make_includes(root)).values()] if base != root else [root]
        rows = []
        for row in raw['modules']:
            path = base / safe_join(base, row['path'])
            if not path.is_dir() or not any(path.is_relative_to(folder) for folder in allowed):
                return None
            normalized = {'path': path.relative_to(base).as_posix()}
            for key in ('includes', 'excludes'):
                entries = [base / safe_join(base, x) for x in row.get(key, [])]
                if not all(entry.is_relative_to(path) for entry in entries):
                    return None
                if entries:
                    normalized[key] = [entry.relative_to(base).as_posix() for entry in entries]
            rows.append(normalized)
        if rows:
            return {'parent_workspace': base != root, 'version': 'v2', 'modules': rows, 'lint': {'use': RULES}}
        return None
    except (OSError, ValueError, KeyError, TypeError, FixError):
        return None


def store(root, cfg):
    target = state_file(root)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix='.proto-fix-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as file:
            json.dump(cfg, file, ensure_ascii=False, indent=2)
            file.write('\n')
        os.replace(tmp, target)
    finally:
        Path(tmp).unlink(missing_ok=True)
