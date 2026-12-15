import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('export', Path(__file__).parents[1] / 'private/export.py')
export = importlib.util.module_from_spec(spec)
spec.loader.exec_module(export)


class Export(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.blobs = self.root / 'blobs/sha256'
        self.blobs.mkdir(parents=True)
        (self.root / 'oci-layout').write_text('{"imageLayoutVersion":"1.0.0"}')
        self.config = self.blob(b'{"architecture":"amd64","os":"linux"}')
        self.layer = self.blob(b'layer')
        self.index()

    def blob(self, data):
        digest = hashlib.sha256(data).hexdigest()
        (self.blobs / digest).write_bytes(data)
        return {'digest': 'sha256:' + digest, 'size': len(data)}

    def index(self):
        manifest = self.blob(json.dumps({'schemaVersion': 2, 'config': self.config, 'layers': [self.layer]}).encode())
        (self.root / 'index.json').write_text(json.dumps({'schemaVersion': 2, 'manifests': [manifest]}))

    def test_only_referenced_files(self):
        self.blob(b'unreferenced')
        stream = io.BytesIO()
        export.send(self.root, stream)
        stream.seek(0)
        self.assertEqual(int.from_bytes(stream.read(8), 'big'), len(stream.getvalue()) - 8)
        with tarfile.open(fileobj=stream) as archive:
            self.assertEqual(len(archive.getnames()), 5)
            self.assertTrue(all(m.isfile() for m in archive))

    def test_prepares_only_regular_blobs_for_read_only_export(self):
        layer = self.blobs / self.layer['digest'][7:]
        layer.chmod(0o600)
        export.prepare(self.root)
        self.assertEqual(layer.stat().st_mode & 0o777, 0o444)
        export.send(self.root, io.BytesIO())
        target = self.root / 'other'
        target.write_bytes(b'outside')
        target.chmod(0o600)
        layer.unlink()
        layer.symlink_to(target)
        with self.assertRaises((OSError, ValueError)):
            export.prepare(self.root)
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)

    def test_rejects_modified_layer(self):
        (self.blobs / self.layer['digest'][7:]).write_bytes(b'other')
        with self.assertRaises(ValueError):
            export.send(self.root, io.BytesIO())

    def test_rejects_linked_directory(self):
        self.blobs.rename(self.root / 'other')
        self.blobs.symlink_to(self.root / 'other')
        with self.assertRaises((OSError, ValueError)):
            export.prepare(self.root)
        with self.assertRaises(ValueError):
            export.send(self.root, io.BytesIO())

    def test_rejects_path_and_incorrect_size(self):
        for bad in [{'digest': '../config'}, {'size': 2}, {'size': 513 * 1024**2}]:
            self.layer = self.blob(b'layer') | bad
            self.index()
            with self.assertRaises(ValueError):
                export.send(self.root, io.BytesIO())


if __name__ == '__main__':
    unittest.main()
