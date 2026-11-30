"""生成 exe 图标 assets/AutoNetGuard.ico。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from netguard.icons import save_ico  # noqa: E402


def main() -> None:
    assets = ROOT / 'assets'
    assets.mkdir(parents=True, exist_ok=True)
    target = assets / 'AutoNetGuard.ico'
    save_ico(str(target))
    print(f'icon written: {target}')


if __name__ == '__main__':
    main()
