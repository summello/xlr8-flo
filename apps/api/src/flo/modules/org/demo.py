"""The operator command for the demo tenant (E18-S09 P3).

    python -m flo.modules.org.demo create [--org-code DEMO]

The seed composes every module, so it lives in the composition root (`flo.api.demo`), which a module
may not import. This entry point replaces its own process with that one.
"""

import os
import sys

if __name__ == "__main__":
    os.execv(sys.executable, [sys.executable, "-m", "flo.api.demo", *sys.argv[1:]])
