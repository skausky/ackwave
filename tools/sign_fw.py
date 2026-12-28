#!/usr/bin/env python3
"""Signs the firmware so boards take it over the air (main/ota_core.h).

  sign_fw.py --new-key     once: makes your key and main/update_key.h (its public half; build after it)
  sign_fw.py               after every build: puts the signed tag behind build/ackwave.bin

The private key stays on this PC (~/.local/share/ackwave/update-key.pem). Whoever has it can
update your boards: keep it off the Pi and out of git. Lost it: the boards need USB once more."""
import argparse
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
KEY = os.path.expanduser('~/.local/share/ackwave/update-key.pem')
MAGIC, TAG = b'ACKWOTA1', 128


def ssl(*a, data=None):
    return subprocess.run(['openssl', *a], input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True).stdout


def public(key):
    """The 65 bytes of the key's public point (P-256, uncompressed)."""
    der = ssl('ec', '-in', key, '-pubout', '-conv_form', 'uncompressed', '-outform', 'DER')
    if len(der) != 91 or der[26] != 4:
        raise SystemExit(f'{key} is not a P-256 key')
    return der[-65:]


def header(key, path):
    p = public(key)
    rows = ',\n    '.join(', '.join(f'0x{b:02x}' for b in p[i:i + 13]) for i in range(0, 65, 13))
    with open(path, 'w') as f:
        f.write('// Made by tools/sign_fw.py: the public half of your update key (not secret, but yours alone).\n'
                f'#define UPDATE_KEY {{ \\\n    {rows} }}\n'.replace(',\n    0x', ', \\\n    0x'))


def new_key(key, path):
    if os.path.exists(key):
        print(f'you already have a key: {key} (kept)')
    else:
        os.makedirs(os.path.dirname(key), mode=0o700, exist_ok=True)
        fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as f:
            f.write(ssl('ecparam', '-name', 'prime256v1', '-genkey', '-noout'))
        print(f'made your key: {key} (keep a copy somewhere safe)')
    header(key, path)


def raw_sig(der):
    """An openssl signature as r, s of 32 bytes each."""
    i, out = 2, b''
    for _ in range(2):
        n = der[i + 1]
        out += int.from_bytes(der[i + 2:i + 2 + n], 'big').to_bytes(32, 'big')
        i += 2 + n
    return out


def image_len(b):
    """Where the ESP image ends (segments, checksum, its own SHA-256)."""
    if len(b) < 24 or b[0] != 0xE9:
        raise SystemExit('not an ESP image')
    i = 24
    for _ in range(b[1]):
        i += 8 + struct.unpack_from('<I', b, i + 4)[0]
    i = (i | 15) + 1
    return i + 32 if b[23] else i


def sign(path, key, ver, num):
    with open(path, 'rb') as f:
        b = f.read()
    n = image_len(b)
    if len(b) < n or (len(b) > n and b[n:n + 8] != MAGIC):
        raise SystemExit(f'{path}: {len(b)} bytes, the image says {n}')
    app = b[:n]
    head = MAGIC + struct.pack('<II', n, num) + hashlib.sha256(app).digest() + ver.encode()[:16].ljust(16, b'\0')
    with tempfile.NamedTemporaryFile() as t:
        t.write(head)
        t.flush()
        tag = head + raw_sig(ssl('dgst', '-sha256', '-sign', key, t.name))
    assert len(tag) == TAG
    with open(path + '.part', 'wb') as f:
        f.write(app + tag)
    os.replace(path + '.part', path)
    return n


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument('--new-key', action='store_true')
    a.add_argument('--key', default=KEY)
    a.add_argument('--bin', default=os.path.join(ROOT, 'build', 'ackwave.bin'))
    a.add_argument('--header', default=os.path.join(ROOT, 'main', 'update_key.h'))
    o = a.parse_args()
    if o.new_key:
        return new_key(o.key, o.header)
    if not os.path.exists(o.key):
        sys.exit('no key yet: run it with --new-key, then build')
    want = bytes(int(x, 16) for x in re.findall(r'0x([0-9a-f]{2})', open(o.header).read())) if os.path.exists(o.header) else b''
    if want != public(o.key):
        sys.exit('main/update_key.h is not this key: run --new-key, build again')
    with open(o.bin, 'rb') as f:
        if want not in f.read():
            sys.exit('this build does not hold your key: build again')
    try:
        ver = json.load(open(os.path.join(os.path.dirname(o.bin), 'project_description.json')))['project_version']
    except (OSError, ValueError, KeyError):
        ver = 'unknown'
    n = sign(o.bin, o.key, ver, int(time.time()))
    print(f'signed {ver}: {n} bytes + tag')


if __name__ == '__main__':
    main()
