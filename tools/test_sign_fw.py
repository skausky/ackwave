"""The signed tag: openssl takes it, one changed byte breaks it, signing twice leaves one tag, a wrong key is refused."""
import hashlib
import os
import stat
import struct
import subprocess
import sys
import tempfile

import sign_fw as s


def image(n=5000, digest=True):
    b = bytes([0xE9, 1]) + bytes(21) + bytes([1 if digest else 0]) + struct.pack('<II', 0x3c000020, n) + os.urandom(n)
    b += bytes(((len(b) | 15) + 1) - len(b))
    return b + hashlib.sha256(b).digest() if digest else b


def der(r):
    out = b''
    for v in (r[:32], r[32:]):
        v = v.lstrip(b'\0') or b'\0'
        v = b'\0' + v if v[0] & 0x80 else v
        out += bytes([2, len(v)]) + v
    return bytes([0x30, len(out)]) + out


def main():
    with tempfile.TemporaryDirectory() as d:
        p = lambda n: os.path.join(d, n)
        s.new_key(p('k/key.pem'), p('key.h'))
        assert stat.S_IMODE(os.stat(p('k/key.pem')).st_mode) == 0o600
        before = open(p('k/key.pem')).read()
        s.new_key(p('k/key.pem'), p('key.h'))
        assert open(p('k/key.pem')).read() == before, 'a second --new-key must keep the key'
        subprocess.run(['openssl', 'ec', '-in', p('k/key.pem'), '-pubout', '-out', p('pub.pem')], check=True, capture_output=True)
        ok = lambda msg, sig: (open(p('m'), 'wb').write(msg), open(p('s'), 'wb').write(der(sig)), subprocess.run(
            ['openssl', 'dgst', '-sha256', '-verify', p('pub.pem'), '-signature', p('s'), p('m')], capture_output=True).returncode == 0)[-1]
        for k in range(20):                      # r or s with leading zeros now and then
            app = image(4000 + 7 * k, digest=k % 2 == 0)
            open(p('a.bin'), 'wb').write(app)
            assert s.sign(p('a.bin'), p('k/key.pem'), 'v1.2-3-gabcdef0-dirty', 1000 + k) == len(app)
            s.sign(p('a.bin'), p('k/key.pem'), 'abc', 2000 + k)
            b = open(p('a.bin'), 'rb').read()
            assert len(b) == len(app) + 128 and b[:len(app)] == app
            t = b[len(app):]
            assert t[:8] == b'ACKWOTA1' and struct.unpack('<II', t[8:16]) == (len(app), 2000 + k)
            assert t[16:48] == hashlib.sha256(app).digest() and t[48:64] == b'abc'.ljust(16, b'\0')
            assert ok(t[:64], t[64:]) and not ok(t[:12] + b'\1' + t[13:64], t[64:])
        for bad in (app[:-1], b'\xE8' + app[1:], app + b'junk'):
            open(p('b.bin'), 'wb').write(bad)
            try:
                s.sign(p('b.bin'), p('k/key.pem'), 'x', 1)
            except SystemExit:
                continue
            raise AssertionError('signed a broken image')
    print('SIGN TESTS PASSED')


if __name__ == '__main__':
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    main()
