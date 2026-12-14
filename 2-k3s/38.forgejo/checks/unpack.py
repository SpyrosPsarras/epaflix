import hashlib
import os
from pathlib import Path
import stat
import subprocess
import sys
import zipfile


WHEEL_SHA = 'ba1cc08a7ccde2d2ec775841541641e4548226580ab850948cbfda66a1befcdc'


def verify(path, digest):
    if path.stat().st_size > 850 * 1024 or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError('invalid input')


def unpack(path, digest, dest):
    verify(path, digest)
    with zipfile.ZipFile(path) as archive:
        files = archive.infolist()
        if len(files) > 512 or sum(f.file_size for f in files) > 32 * 1024 * 1024:
            raise ValueError('archive too large')
        for entry in files:
            name = Path(entry.filename)
            mode = entry.external_attr >> 16
            if (name.is_absolute() or '..' in name.parts or '.git' in name.parts
                    or not stat.S_ISREG(mode) or entry.is_dir()):
                raise ValueError('unsafe archive member')
            target = dest / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open('xb') as output:
                output.write(archive.read(entry))
            target.chmod(0o755 if mode & 0o111 else 0o644)


if __name__ == '__main__':
    if os.environ['PILOT'] == 'homelab-infra':
        wheel, = Path('/wheel').glob('*.whl')
        verify(wheel, WHEEL_SHA)
        subprocess.run([sys.executable, '-I', '-m', 'pip', 'install', '--no-index', '--no-deps',
                        '--no-cache-dir', '--target', '/work/deps', str(wheel)], check=True)
    unpack(Path('/input/source.zip'), os.environ['SOURCE_SHA256'], Path('/work/src'))
