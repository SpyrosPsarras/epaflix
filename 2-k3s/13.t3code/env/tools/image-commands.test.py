#!/usr/bin/env python3
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class ImageCommandTests(unittest.TestCase):
    @unittest.skipIf(os.geteuid() == 0, 'Smoke staging permission check needs an unprivileged user')
    def test_smoke_stages_each_variants_guide_without_overwriting_readonly_files(self):
        smoke = (ROOT / 'env/tools/smoke.sh').read_text()
        staging = smoke.split("python3 - <<'PY'\n", 1)[1].split('\nPY\n', 1)[0]
        homelab = ROOT.parent / '13.t3code-homelab/files'
        work = ROOT.parent / '13.t3code-work/files'
        for variant, guide in (('homelab', homelab / 'homelab-ssh.md'),
                               ('work', ROOT / 'env/files/isolated-ssh.md')):
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as temporary:
                scripts = Path(temporary)
                code = staging
                for source, destination in (('/src', ROOT), ('/scripts', scripts),
                                            ('/homelab-src/files', homelab),
                                            ('/work-src/files', work)):
                    code = code.replace(repr(source), repr(str(destination)))
                result = subprocess.run([sys.executable, '-c', code],
                    env={**os.environ, 'MCP_HUB_INSTANCE': variant}, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((scripts / 'homelab-ssh.md').read_bytes(), guide.read_bytes())
                self.assertEqual((scripts / 'ssh-agent-ready.sh').read_bytes(),
                                 (ROOT / 'env/files/ssh-agent-ready.sh').read_bytes())
                for script in scripts.iterdir():
                    self.assertEqual(script.stat().st_mode & 0o777, 0o555, script.name)
                if variant == 'homelab':
                    self.assertEqual((scripts / 'ssh-config.sh').read_bytes(),
                                     (homelab / 'ssh-config.sh').read_bytes())
                    self.assertTrue((scripts / 'ssh-agent-ready.sh').is_file())
                else:
                    for name in ('work-ssh.md', 'work-ssh.py'):
                        self.assertEqual((scripts / name).read_bytes(), (work / name).read_bytes())
                    self.assertFalse((scripts / 'ssh-config.sh').exists())
                    self.assertFalse((scripts / 'homelab-ssh.conf').exists())


if __name__ == '__main__':
    unittest.main()
