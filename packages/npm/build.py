#!/usr/bin/env python3
"""Package npm as Node's installer lays it out: `/usr/lib/node_modules/npm`, the registry
tarball as published (its dependencies are bundled in `node_modules`) less its Windows shims,
with `npm` and `npx` in `/usr/bin`.

Node's installer makes those two symlinks to `bin/npm-cli.js` and `bin/npx-cli.js`, whose
`#!/usr/bin/env node` needs an `env` the image may not have; here they are scripts that run
`/usr/bin/node` directly. npm finds its global prefix from `process.execPath`, so `/usr`.
"""

from __future__ import annotations

import os
import pathlib
import shutil

SRC = pathlib.Path(os.environ["WASMOS_SRC"])
DESTDIR = pathlib.Path(os.environ["WASMOS_DESTDIR"])
MODULE = "usr/lib/node_modules/npm"


def launcher(name: str, cli: str) -> None:
    path = DESTDIR / "usr/bin" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/usr/bin/node\nrequire('/{MODULE}/bin/{cli}');\n", encoding="utf-8")
    path.chmod(0o755)


def main() -> None:
    dest = DESTDIR / MODULE
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(SRC, dest, symlinks=True)
    # Windows shims (`npm.cmd`, `npx.ps1`, node-gyp's `.cmd` and `gyp.bat`): no use here.
    for pattern in ("*.cmd", "*.bat", "*.ps1"):
        for shim in dest.rglob(pattern):
            shim.unlink()
    # npm's builtin config. wpkg updates npm, so no registry check for a newer one on every run.
    # node-gyp builds addons against the nodejs package's headers and `config.gypi` in
    # `/usr/include/node`; without `nodedir` it would download upstream's, made for another target.
    (dest / "npmrc").write_text("update-notifier=false\nnodedir=/usr\n", encoding="utf-8")
    launcher("npm", "npm-cli.js")
    launcher("npx", "npx-cli.js")
    print(f"Installed npm -> /{MODULE}", flush=True)


if __name__ == "__main__":
    main()
