"""``python -m canrec`` 启动图形界面。"""

from __future__ import annotations

from . import __version__
from .app import App

if __name__ == "__main__":
    App(version=__version__).mainloop()
