#!/usr/bin/env python3
"""Runs one module of CPython's `test_ctypes`: `run.py test_callbacks`.

The tests named under `skip` in `manifest.json`, next to this file, are reported as skipped
with the reason given there. A name there that no test has is an error, so the list cannot
go stale unnoticed. The exit status is 0 if every other test passed.
"""

import importlib
import json
import pathlib
import sys
import unittest


def each_test(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from each_test(item)
        else:
            yield item


def main():
    if len(sys.argv) != 2:
        print("usage: run.py <module of test.test_ctypes>", file=sys.stderr)
        return 2
    name = sys.argv[1]
    manifest = json.loads((pathlib.Path(__file__).parent / "manifest.json").read_text(encoding="utf-8"))
    prefix = f"test.test_ctypes.{name}."
    skip = {test: why for test, why in manifest["skip"].items() if test.startswith(prefix)}

    try:
        module = importlib.import_module(prefix[:-1])
    except unittest.SkipTest as reason:
        print(f"{name}: skipped: {reason}")
        return 0

    suite = unittest.defaultTestLoader.loadTestsFromModule(module)
    for test in each_test(suite):
        why = skip.pop(test.id(), None)
        if why is not None:
            method = getattr(test, test._testMethodName)
            setattr(test, test._testMethodName, unittest.skip(why)(method))
    if skip:
        print(f"{name}: manifest.json skips tests that do not exist: {sorted(skip)}", file=sys.stderr)
        return 2

    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
