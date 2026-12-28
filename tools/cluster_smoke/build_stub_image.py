"""Pack this machine's Python plus the stub server into an OCI image archive.

Standard library only: no Docker, no registry, no download. Linux only.
Prints the digest reference to use as runtime_image.

    python tools/cluster_smoke/build_stub_image.py --output /tmp/stub.tar
"""
import argparse
import gzip
import hashlib
import io
import json
import platform
import re
import subprocess
import sys
import sysconfig
import tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPOSITORY = 'registry.invalid/sglang-stub'
SKIP = {'test', 'tests', 'idlelib', 'tkinter', 'site-packages', 'dist-packages', '__pycache__', 'ensurepip', 'turtledemo'}


def libraries(binary):
    """Shared libraries and loader that a dynamic binary needs."""
    output = subprocess.run(['ldd', str(binary)], capture_output=True, text=True).stdout
    return {Path(p) for p in re.findall(r'(/\S+)', output) if Path(p).exists()}


def root_files():
    """Map path inside the image -> file on this machine."""
    python = Path(sys.executable).resolve()
    stdlib = Path(sysconfig.get_path('stdlib'))
    files = {'usr/bin/python3': python}
    needed = libraries(python)
    for source in stdlib.rglob('*'):
        # Static libraries are for compiling Python, not running it, and are huge.
        if source.is_file() and source.suffix != '.a' and not SKIP & set(source.relative_to(stdlib).parts):
            files[str(source).lstrip('/')] = source
            if source.suffix == '.so':
                needed |= libraries(source)
    for library in needed:
        files[str(library).lstrip('/')] = library.resolve()
    for source in (HERE / 'stub').rglob('*.py'):
        files['opt/stub/' + source.relative_to(HERE / 'stub').as_posix()] = source
    return files


def layer(files):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w') as archive:
        for target, source in sorted(files.items()):
            info = tarfile.TarInfo(target)
            info.size, info.mode = source.stat().st_size, 0o755
            with source.open('rb') as stream:
                archive.addfile(info, stream)
    return buffer.getvalue()


def build(output):
    blobs = {}

    def blob(data, media_type):
        digest = hashlib.sha256(data).hexdigest()
        blobs[digest] = data
        return {'mediaType': media_type, 'digest': 'sha256:' + digest, 'size': len(data)}

    raw = layer(root_files())
    prefix = sysconfig.get_config_var('prefix')
    config = blob(json.dumps({
        'architecture': {'x86_64': 'amd64', 'aarch64': 'arm64'}[platform.machine()], 'os': 'linux',
        'config': {'Env': ['PATH=/usr/bin', 'PYTHONPATH=/opt/stub', 'PYTHONHOME=' + prefix,
                           'PYTHONDONTWRITEBYTECODE=1'], 'User': '10001'},
        'rootfs': {'type': 'layers', 'diff_ids': ['sha256:' + hashlib.sha256(raw).hexdigest()]},
    }).encode(), 'application/vnd.oci.image.config.v1+json')
    manifest = blob(json.dumps({
        'schemaVersion': 2, 'mediaType': 'application/vnd.oci.image.manifest.v1+json', 'config': config,
        'layers': [blob(gzip.compress(raw, 1, mtime=0), 'application/vnd.oci.image.layer.v1.tar+gzip')],
    }).encode(), 'application/vnd.oci.image.manifest.v1+json')
    reference = f'{REPOSITORY}@{manifest["digest"]}'
    manifest['annotations'] = {'io.containerd.image.name': reference}
    members = {'oci-layout': b'{"imageLayoutVersion":"1.0.0"}',
               'index.json': json.dumps({'schemaVersion': 2, 'manifests': [manifest]}).encode()}
    members.update({f'blobs/sha256/{digest}': data for digest, data in blobs.items()})
    with tarfile.open(output, 'w') as archive:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return reference


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--output', type=Path, required=True)
    print(build(parser.parse_args().output))
