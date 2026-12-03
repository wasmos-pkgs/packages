#!/usr/bin/env python3
"""What the CPython recipes (`python`, `python3.12`, `python3.14`) share to make `ctypes`
work on WasmOS. The module itself needs nothing but libffi; this is about finding libraries.
"""

from __future__ import annotations

import pathlib

FIND_LIBRARY_ANCHOR = (
    "        def find_library(name):\n"
    "            # See issue #9998\n"
    "            return _findSoname_ldconfig(name) or \\\n"
    "                   _get_soname(_findLib_gcc(name)) or _get_soname(_findLib_ld(name))\n"
)
FIND_LIBRARY_WASMOS = '''\
        def _findLib_wasmos(name):
            # WasmOS has no ldconfig and usually no compiler, so look where the loader
            # looks. musl keeps libm, libpthread and the like in libc.
            if name in ('m', 'pthread', 'dl', 'rt', 'crypt', 'util', 'resolv', 'xnet'):
                name = 'c'
            plain = 'lib%s.so' % name
            dirs = [d for d in os.environ.get('LD_LIBRARY_PATH', '').split(':') if d]
            for directory in dirs + ['/lib', '/usr/local/lib', '/usr/lib']:
                try:
                    names = os.listdir(directory)
                except OSError:
                    continue
                # The shortest versioned name is the one programs are linked against.
                found = sorted((n for n in names if n.startswith(plain + '.')),
                               key=lambda n: (len(n), n))
                if plain in names:
                    found.append(plain)
                for candidate in found:
                    try:
                        with open(os.path.join(directory, candidate), 'rb') as f:
                            if f.read(4) == b'\\0asm':
                                return candidate
                    except OSError:
                        pass
            return None

        def find_library(name):
            # See issue #9998
            return _findSoname_ldconfig(name) or \\
                   _get_soname(_findLib_gcc(name)) or _get_soname(_findLib_ld(name)) or \\
                   _findLib_wasmos(name)
'''


def patch_find_library(py_src: pathlib.Path) -> None:
    """`ctypes.util.find_library` asks ldconfig, gcc and ld, and WasmOS images have none of
    them, so `find_library("c")` was None. Give it a last resort that reads the library
    directories."""
    util_py = py_src / "Lib/ctypes/util.py"
    text = util_py.read_text(encoding="utf-8")
    if "_findLib_wasmos" in text:
        return
    if FIND_LIBRARY_ANCHOR not in text:
        raise SystemExit("Could not locate the Linux find_library in Lib/ctypes/util.py")
    util_py.write_text(text.replace(FIND_LIBRARY_ANCHOR, FIND_LIBRARY_WASMOS, 1), encoding="utf-8")
