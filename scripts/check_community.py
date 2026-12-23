"""Check publishable files, never print potential credentials or follow symlinks."""
from pathlib import Path, PurePosixPath
import posixpath
import re
import subprocess
import sys
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
# High-confidence formats only. This does not replace manual review of release assets.
SECRET = re.compile(
    rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----|"
    rb"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{70,}|"
    rb"AKIA[A-Z0-9]{16}|sk-(?:proj-)?[A-Za-z0-9_-]{32,}|"
    rb"xox[baprs]-[A-Za-z0-9-]{24,})\b"
)
LOCAL = re.compile(r'''\]\(<?([^\s)>]+)>?(?:\s+"[^"]*")?\)|<(?:img|a)\b[^>]*?(?:src|href)=["']([^"']+)''', re.I)
PRIVATE_FILES = {'.env', 'auth.json', 'models.json', 'id_rsa', 'id_ed25519', 'drafts.json'}


def files():
    # An untracked local screenshot or guide cannot satisfy a published link.
    names = subprocess.check_output(['git', 'ls-files', '-z', '--cached'], cwd=ROOT)
    for name in names.decode('utf-8').split('\0'):
        if not name:
            continue
        path = ROOT / name
        if path.is_symlink() or ROOT not in path.resolve().parents:
            raise ValueError(f'Unexpected link or path: {name}')
        if not path.is_file():
            raise ValueError(f'Missing tracked file: {name}')
        yield name


def links(name, markdown, targets):
    fence = None
    for n, line in enumerate(markdown.splitlines(), 1):
        if line.lstrip().startswith(('```', '~~~')):
            marker = line.lstrip()[:3]
            if fence in (marker, None):
                fence = None if fence else marker
            continue
        if fence:
            continue
        for match in LOCAL.finditer(re.sub(r'`[^`]*`', '', line)):
            url = urlsplit(match[1] or match[2])
            if url.scheme or url.netloc or not url.path:
                continue
            path = unquote(url.path)
            target = posixpath.normpath(posixpath.join(posixpath.dirname(name), path))
            if target not in targets:
                yield f'{name}:{n}: missing repository link: {target}'


def check():
    names = set(files())
    targets = names | {str(p) for name in names for p in PurePosixPath(name).parents}
    for name in sorted(names):
        path = ROOT / name
        if path.name.lower() in PRIVATE_FILES or path.suffix.lower() in {'.pfx', '.key', '.p12'}:
            yield f'{name}: potentially private file'
        data = path.read_bytes()
        if SECRET.search(data):
            yield f'{name}: possible secret (value withheld)'
        if name.endswith('.md') and ('/' not in name or name.startswith(('docs/', '.github/'))):
            yield from links(name, data.decode('utf-8-sig'), targets)


if __name__ == '__main__':
    errors = list(check())
    if errors:
        print(*errors, sep='\n', file=sys.stderr)
        sys.exit(1)
    print('Repository links and credential patterns: OK')
