"""Collect installed license texts for the Windows Host, not arbitrary site-packages."""
from importlib.metadata import distribution
import json
from pathlib import Path
import sys

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


def _notice(path):
    return path.name.lower().startswith(('license', 'licence', 'notice', 'copying', 'thirdpartynotice'))


def collect(root: Path):
    """Yield PyInstaller data pairs. This is not an SBOM or distribution clearance."""
    python_license = Path(sys.base_prefix) / 'LICENSE.txt'
    if not python_license.is_file():
        raise FileNotFoundError(f'Missing Python license: {python_license}')
    yield str(python_license), 'notices/python/CPython'

    # Select a known dependency closure, never enumerate unrelated packages in the venv.
    pending = ['aiohttp', 'certifi', 'PyYAML', 'semantic-version', 'psutil', 'lark-oapi',
               'pywebpush', 'websockets', 'PyInstaller']
    seen = set()
    while pending:
        name = canonicalize_name(pending.pop())
        if name in seen:
            continue
        seen.add(name)
        dist = distribution(name)
        for dep in map(Requirement, dist.requires or ()):
            if not dep.marker or dep.marker.evaluate({'extra': ''}):
                pending.append(dep.name)
        for file in dist.files or ():
            if (not file.parts[0].endswith('.dist-info') or '..' in file.parts
                    or not (_notice(file) or 'licenses' in file.parts)):
                continue
            source = Path(dist.locate_file(file))
            if source.is_file() and not source.is_symlink():
                dest = Path('notices/python') / f'{name}-{dist.version}'
                yield str(source), str(dest.joinpath(*file.parts[1:-1]))

    ui = root / 'web-ui'
    lock = json.loads((ui / 'package-lock.json').read_text(encoding='utf-8'))
    for key, package in lock['packages'].items():
        if not key or (package.get('dev') and key not in ('node_modules/esbuild', 'node_modules/vite')):
            continue
        folder = (ui / key).resolve()
        if not folder.is_relative_to((ui / 'node_modules').resolve()):
            raise ValueError(f'Unexpected lockfile entry: {key}')
        actual = json.loads((folder / 'package.json').read_text(encoding='utf-8'))
        if actual['version'] != package['version']:
            raise ValueError(f'Version mismatch for {key}; run npm --prefix web-ui ci')
        notices = [f for f in folder.iterdir() if _notice(f) and f.is_file() and not f.is_symlink()]
        if not notices:
            raise FileNotFoundError(f'No license file found for {key}; review this package')
        for file in notices:
            yield str(file), f"notices/web/{key.removeprefix('node_modules/')}@{actual['version']}"
