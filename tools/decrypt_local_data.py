"""临时解密本地加密数据（仅用于回滚旧版本或人工排查）。

用法：
    python tools/decrypt_local_data.py "D:\\ACE\\AutoNetGuard"

会把 report_history.json / scheduled_mails.json 从 DPAPI 密文转为明文，
并保留一份 .enc.bak 密文备份。明文包含工作内容，用完请及时删除。
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from netguard.secret_store import decode_from_storage  # noqa: E402

TARGETS = (
    ('report_history.json', 'AutoNetGuard Report History'),
    ('scheduled_mails.json', 'AutoNetGuard Scheduled Mails'),
)


def main() -> int:
    if len(sys.argv) < 2:
        print('用法: python tools/decrypt_local_data.py <运行目录>')
        return 2
    base = Path(sys.argv[1])
    if not base.is_dir():
        print('目录不存在: %s' % base)
        return 2
    for name, description in TARGETS:
        path = base / name
        if not path.exists():
            print('跳过（不存在）: %s' % path)
            continue
        raw = path.read_text(encoding='utf-8')
        text = decode_from_storage(raw, description)
        if text == raw:
            print('已是明文，跳过: %s' % path)
            continue
        backup = path.with_name(path.name + '.enc.bak')
        if not backup.exists():
            shutil.copy2(path, backup)
        path.write_text(text, encoding='utf-8')
        print('已解密: %s（密文备份 %s）' % (path, backup))
    print('注意：解密后的文件为明文敏感数据，确认后请删除或重新加密。')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
