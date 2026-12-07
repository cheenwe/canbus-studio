#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自检脚本入口（CI 用，避免依赖 Windows 路径写法）。

    python tools/selftest.py --with-ui --out selftest.json
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from canrec.selftest import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
