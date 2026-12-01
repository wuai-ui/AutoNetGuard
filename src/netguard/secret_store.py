"""Windows DPAPI 敏感数据加解密与本地文件落盘辅助。"""

from __future__ import annotations

import base64

import win32crypt

from .logging_utils import log


def protect_secret(value: str, description: str) -> str:
    """用 Windows DPAPI 加密敏感信息（仅当前用户可解密）。"""
    if not value:
        return ''
    blob = win32crypt.CryptProtectData(
        value.encode('utf-8'), description, None, None, None, 0
    )
    return base64.b64encode(blob).decode('ascii')


def unprotect_secret(encoded: str, description: str) -> str:
    if not encoded:
        return ''
    try:
        blob = base64.b64decode(encoded.encode('ascii'))
        _, data = win32crypt.CryptUnprotectData(
            blob, None, None, None, 0
        )
        return data.decode('utf-8')
    except Exception as exc:
        log(f'解密敏感数据失败（{description}）: {exc}')
        return ''


def encode_for_storage(text: str, description: str) -> str:
    """把 JSON 文本转为 DPAPI 密文；失败时退回明文，避免影响可用性。"""
    try:
        encoded = protect_secret(text, description)
        return encoded or text
    except Exception as exc:
        log(f'加密本地数据失败（{description}），降级为明文保存: {exc}')
        return text


def decode_from_storage(text: str, description: str) -> str:
    """读取存储文本：JSON 明文直接返回；否则按 DPAPI 密文解密。"""
    stripped = (text or '').strip()
    if not stripped:
        return ''
    if stripped.startswith('{') or stripped.startswith('['):
        return stripped
    decoded = unprotect_secret(stripped, description)
    return decoded or stripped


__all__ = [
    'protect_secret',
    'unprotect_secret',
    'encode_for_storage',
    'decode_from_storage',
]
