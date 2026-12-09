#!/usr/bin/env python3
"""Bundle personal skills and instructions, and install a bundle into a home."""
import base64
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import tempfile


def bundle(home):
    files = {}
    source = home / '.agents/skills'
    for directory, subdirs, names in os.walk(source, followlinks=True):
        subdirs[:] = [d for d in subdirs if not d.startswith('.') and (directory, d) != (str(source), 'synced')]
        for name in names:
            path = Path(directory, name)
            files['skills/' + path.relative_to(source).as_posix()] = {
                'data': base64.b64encode(path.read_bytes()).decode(),
                'executable': bool(path.stat().st_mode & 0o111)}
    if not any(p.endswith('/SKILL.md') for p in files):
        raise ValueError('No skills found')
    files['instructions.md'] = {
        'data': base64.b64encode((home / 'agent/AGENTS.md').read_bytes()).decode(),
        'executable': False}
    return {'sourceHome': str(home), 'files': files}


def install(payload, home, instructions=b''):
    obj = json.loads(payload)
    decoded = {}
    for name, item in obj['files'].items():
        p = PurePosixPath(name)
        if p.is_absolute() or '..' in p.parts or str(p) != name:
            raise ValueError('Unsafe bundle path')
        if name != 'instructions.md' and not name.startswith('skills/'):
            raise ValueError('Unexpected bundle entry')
        data = base64.b64decode(item['data'], validate=True)
        if p.suffix == '.md':
            data = data.replace(obj['sourceHome'].encode() + b'/', str(home).encode() + b'/')
        decoded[name] = (data, 0o700 if item['executable'] else 0o600)
    if 'instructions.md' not in decoded or not any(p.endswith('/SKILL.md') for p in decoded):
        raise ValueError('Incomplete private configuration')
    data, mode = decoded['instructions.md']
    decoded['instructions.md'] = (data + instructions, mode)
    root = home / '.local/share/t3-private-config'
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = root / hashlib.sha256(payload + instructions).hexdigest()
    if not target.exists():
        stage = Path(tempfile.mkdtemp(dir=root))
        try:
            for name, (data, mode) in decoded.items():
                dest = stage / name
                dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                dest.write_bytes(data)
                dest.chmod(mode)
            stage.rename(target)
        finally:
            if stage.exists():
                shutil.rmtree(stage)
    links = {'.claude/skills': 'skills', '.agents/skills': 'skills',
             '.claude/AGENTS.md': 'instructions.md', '.codex/AGENTS.md': 'instructions.md'}
    retired = home / '.claude/CLAUDE.md'
    if retired.is_symlink() and Path(os.path.realpath(retired)).is_relative_to(root.resolve()):
        retired.unlink()
    for name, relative in links.items():
        link = home / name
        link.parent.mkdir(parents=True, exist_ok=True)
        if link.exists() and not link.is_symlink():
            backup = link.with_name(link.name + '.before-git')
            if backup.exists():
                raise ValueError('Existing backup prevents migration')
            link.rename(backup)
        temp = link.with_name(link.name + '.new')
        temp.unlink(missing_ok=True)
        temp.symlink_to(target / relative)
        temp.replace(link)
    print('private agent configuration installed')
