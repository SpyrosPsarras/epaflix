"""Send one verified OCI layout over loopback after the builder exits."""
import hashlib
import json
import os
import stat
import sys
from pathlib import Path
import re
import signal
import socket
import tarfile


LIMIT = 512 * 1024**2


def check(ok):
    if not ok:
        raise ValueError('invalid image handoff')


def prepare(root):
    # Kaniko renames mode-0600 temporary layers. No writer runs during this init step.
    blobs = root / 'blobs' / 'sha256'
    check(blobs.resolve() == blobs)
    for path in blobs.iterdir():
        check(re.fullmatch('[0-9a-f]{64}', path.name))
        info = path.lstat()
        check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as source:
            os.fchmod(source.fileno(), 0o444)


def send(root, stream):
    files = {}
    total = 0

    def include(name, descriptor=None, metadata=True):
        nonlocal total
        path = root / name
        check(path.resolve() == path and path.is_file())
        size = path.stat().st_size
        check(not metadata or size <= 2 * 1024**2)
        if name not in files:
            total += size
            check(total <= LIMIT)
            files[name] = size
        if descriptor is not None:
            check(size == descriptor['size'])
            with path.open('rb') as source:
                check(hashlib.file_digest(source, 'sha256').hexdigest() == path.name)
        if metadata:
            return json.loads(path.read_bytes())

    def blob(descriptor, metadata=True):
        digest = descriptor['digest']
        check(re.fullmatch(r'sha256:[0-9a-f]{64}', digest))
        return include('blobs/sha256/' + digest[7:], descriptor, metadata)

    check(include('oci-layout')['imageLayoutVersion'] == '1.0.0')
    index = include('index.json')
    check(index['schemaVersion'] == 2 and len(index['manifests']) == 1)
    manifest = blob(index['manifests'][0])
    check(manifest['schemaVersion'] == 2 and len(manifest['layers']) <= 128)
    config = blob(manifest['config'])
    check(config['architecture'] == 'amd64' and config['os'] == 'linux')
    for layer in manifest['layers']:
        blob(layer, metadata=False)

    # Frame the tar so kubectl port-forward need not propagate a TCP half-close.
    blocks = 2 + sum(1 + (size + 511) // 512 for size in files.values())
    length = ((blocks * 512 + tarfile.RECORDSIZE - 1) // tarfile.RECORDSIZE) * tarfile.RECORDSIZE
    stream.write(length.to_bytes(8, 'big'))
    with tarfile.open(fileobj=stream, mode='w|', format=tarfile.USTAR_FORMAT) as archive:
        for name, size in files.items():
            entry = tarfile.TarInfo(name)
            entry.size = size
            with (root / name).open('rb') as source:
                archive.addfile(entry, source)


if __name__ == '__main__':
    if sys.argv[1:] == ['prepare']:
        prepare(Path('/out'))
        sys.exit(0)
    signal.alarm(120)
    with socket.create_server(('127.0.0.1', 8080)) as server:
        client, _ = server.accept()
        with client:
            with client.makefile('wb') as stream:
                send(Path('/out'), stream)
            check(client.recv(1) == b'1')
