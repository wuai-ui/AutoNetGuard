"""自定义低代码工作台「日志生成机器人」自动触发（占位模板）。

背景：
    部分低代码工时系统需要在工作台页面手动触发「筛选」，机器人才会把当日工作日志
    发送到本人邮箱；AutoNetGuard 的晚报扫描依赖这封草稿邮件。

说明：
    公开仓库仅保留通用调用骨架与占位参数，不含任何真实公司地址、签名盐值或密钥；
    如需对接自有工作台，可通过环境变量或本地配置替换下列占位常量。
"""

from __future__ import annotations

import copy
import datetime as dt
import gzip
import hashlib
import http.client
import json
import os
import random
import re
import ssl
import time
import urllib.parse
import uuid
import zlib
from typing import Optional

from .logging_utils import log

DEFAULT_WORKBENCH_BASE_URL = ''
DEFAULT_WORKBENCH_APP_NAME = os.environ.get(
    'AUTONETGUARD_WORKBENCH_APP_NAME', '日志模板'
)
DEFAULT_WORKBENCH_DATASOURCE_NAME = os.environ.get(
    'AUTONETGUARD_WORKBENCH_DATASOURCE', 'YOUR_WORK_LOG_DATASOURCE'
)
DEFAULT_WORKBENCH_TRIGGER_MINUTES = 2

_WORKBENCH_API_PREFIX = os.environ.get(
    'AUTONETGUARD_WORKBENCH_API_PREFIX', '/api/v1'
).rstrip('/')
_WORKBENCH_AES_KEY = (
    os.environ.get('AUTONETGUARD_WORKBENCH_AES_KEY', 'YOUR_16BYTE_KEY0')
    .encode('utf-8')[:16]
    .ljust(16, b'0')
)
_SIGN_SALT = os.environ.get(
    'AUTONETGUARD_WORKBENCH_SIGN_SALT', 'YOUR_SIGN_SALT'
)
_USER_AGENT = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
)


class WorkbenchError(Exception):
    """工作台登录或触发失败。"""


class WorkbenchAuthError(WorkbenchError):
    """工作台账号/密码认证失败（用于限制重试，避免账号被锁定）。"""


def _normalize_pin(value: str) -> str:
    pin = re.sub(r'[^0-9a-fA-F]', '', value or '').lower()
    if pin and (len(pin) != 64):
        raise WorkbenchError('证书指纹必须是 64 位 SHA-256 十六进制')
    return pin


def _ssl_context(cert_pin: str) -> ssl.SSLContext:
    """有指纹时先放行握手再做指纹校验；无指纹时使用系统信任链校验。"""
    if cert_pin:
        return ssl._create_unverified_context()
    return ssl.create_default_context()


def _http_json(
    url: str,
    *,
    method: str = 'GET',
    body: Optional[object] = None,
    headers: Optional[dict] = None,
    timeout: int = 25,
    cert_pin: str = '',
) -> object:
    pin = _normalize_pin(cert_pin)
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode('utf-8')
    request_headers = {
        'User-Agent': _USER_AGENT,
        'Accept': 'application/json, text/plain, */*',
        'Accept-Encoding': 'gzip, deflate',
        'Connection': 'keep-alive',
    }
    if data is not None:
        request_headers['Content-Type'] = 'application/json'
    if headers:
        request_headers.update(headers)

    parts = urllib.parse.urlsplit(url)
    if parts.scheme != 'https':
        raise WorkbenchError('为保护账号密码，工作台地址必须使用 https')
    if not parts.hostname:
        raise WorkbenchError('工作台地址无效，请检查主机名')
    kwargs = {'timeout': timeout, 'context': _ssl_context(pin)}
    path = parts.path or '/'
    if parts.query:
        path += '?' + parts.query
    connection = http.client.HTTPSConnection(
        parts.hostname, parts.port, **kwargs
    )
    try:
        # 先完成 TLS 握手并校验证书指纹，再发送任何账号/密码数据
        connection.connect()
        if pin:
            der = connection.sock.getpeercert(binary_form=True)
            actual = hashlib.sha256(der or b'').hexdigest()
            if actual != pin:
                raise WorkbenchError(
                    '工作台证书指纹不匹配：'
                    f'当前 {actual[:16]}… 与配置 {pin[:16]}… 不一致，已拒绝连接'
                )
        connection.request(
            method, path, body=data, headers=request_headers
        )
        response = connection.getresponse()
        raw = response.read()
        status = response.status
    except WorkbenchError:
        raise
    except Exception as exc:
        raise WorkbenchError(f'连接工作台失败: {exc}') from exc
    finally:
        try:
            connection.close()
        except Exception:
            pass

    encoding = ''
    try:
        encoding = (response.getheader('Content-Encoding') or '').lower()
    except Exception:
        pass
    if encoding == 'gzip':
        try:
            raw = gzip.decompress(raw)
        except Exception:
            pass
    elif encoding == 'deflate':
        try:
            raw = zlib.decompress(raw)
        except Exception:
            pass

    text = raw.decode('utf-8', errors='replace')
    if status >= 400:
        raise WorkbenchError(f'HTTP {status}: {text[:300]}')
    try:
        return json.loads(text)
    except Exception as exc:
        raise WorkbenchError('工作台返回内容不是 JSON') from exc


def _encrypt_password(password: str) -> str:
    try:
        from Crypto.Cipher import AES
        from Crypto.Util.Padding import pad
    except Exception as exc:
        raise WorkbenchError('缺少 pycryptodome，无法加密工作台密码') from exc
    cipher = AES.new(_WORKBENCH_AES_KEY, AES.MODE_CBC, _WORKBENCH_AES_KEY)
    return cipher.encrypt(
        pad(password.encode('utf-8'), AES.block_size)
    ).hex()


def _signed_headers(access_token: str, user_id: str) -> dict:
    timestamp = (
        str(int(time.time() * 1000))
        + str(random.randint(0, 9999)).zfill(4)
    )
    signature = hashlib.md5(
        f'{timestamp}{_SIGN_SALT}{user_id}'.encode('utf-8')
    ).hexdigest()
    return {
        'Authorization': f'Bearer {access_token}',
        'User-ID': user_id,
        'timestamp': timestamp,
        'X-Signature': signature,
        'tenantid': '',
        'locale': 'zh-cn',
        'projectId': '',
    }


def _login(
    base_url: str,
    username: str,
    password: str,
    cert_pin: str = '',
) -> tuple[str, str]:
    code_data = _http_json(
        base_url + f'{_WORKBENCH_API_PREFIX}/user/code',
        cert_pin=cert_pin,
    )
    if not isinstance(code_data, dict):
        raise WorkbenchError('验证码接口返回异常')
    captcha = str(code_data.get('text') or '').strip()
    if not captcha:
        raise WorkbenchError('验证码接口未返回可用验证码')
    try:
        login_data = _http_json(
            base_url + f'{_WORKBENCH_API_PREFIX}/user/login',
            method='POST',
            body={
                'username': username,
                'password': _encrypt_password(password),
                'code': captcha,
            },
            headers={
                'Origin': base_url,
                'Referer': base_url + '/login',
            },
            cert_pin=cert_pin,
        )
    except WorkbenchError as exc:
        text = str(exc)
        if any(
            code in text
            for code in ('HTTP 400', 'HTTP 401', 'HTTP 403')
        ):
            raise WorkbenchAuthError(
                f'工作台登录失败: {text}'
            ) from exc
        raise
    if not isinstance(login_data, dict):
        raise WorkbenchAuthError('登录接口返回异常')
    token = str(login_data.get('accessToken') or '').strip()
    user_id = str(login_data.get('user_id') or '').strip()
    if not token or not user_id:
        message = str(login_data.get('message') or '用户名或密码错误')
        raise WorkbenchAuthError(f'工作台登录失败: {message}')
    return token, user_id


def _find_app(
    base_url: str,
    access_token: str,
    user_id: str,
    cert_pin: str = '',
) -> str:
    apps = _http_json(
        base_url + f'{_WORKBENCH_API_PREFIX}/workbench/apps',
        headers=_signed_headers(access_token, user_id),
        cert_pin=cert_pin,
    )
    if not isinstance(apps, list) or not apps:
        raise WorkbenchError('工作台应用列表为空')
    app = next(
        (
            item
            for item in apps
            if str(item.get('name') or '') == DEFAULT_WORKBENCH_APP_NAME
        ),
        apps[0],
    )
    app_id = str(app.get('_id') or '').strip()
    if not app_id:
        raise WorkbenchError('未找到可用的工作台应用')
    return app_id


def _find_table_widget(
    base_url: str,
    access_token: str,
    user_id: str,
    app_id: str,
    cert_pin: str = '',
) -> tuple[dict, dict]:
    menu = _http_json(
        base_url + f'{_WORKBENCH_API_PREFIX}/app/{app_id}/menu/get',
        headers=_signed_headers(access_token, user_id),
        cert_pin=cert_pin,
    )
    if not isinstance(menu, dict):
        raise WorkbenchError('工作台菜单返回异常')
    for entry in menu.get('menuList') or []:
        if not isinstance(entry, dict) or entry.get('type') != 'dash':
            continue
        for widget in entry.get('widgetGroup') or []:
            if not isinstance(widget, dict):
                continue
            config = widget.get('dataConfig') or {}
            if (
                widget.get('widgetType') == 'data_table'
                and str(config.get('name') or '')
                == DEFAULT_WORKBENCH_DATASOURCE_NAME
            ):
                return entry, widget
    raise WorkbenchError('未找到「日志生成机器人」数据表组件')


def _js_iso_utc(day: dt.date, offset_days: int = 0) -> str:
    local_dt = dt.datetime.combine(day, dt.time.min) + dt.timedelta(
        days=offset_days
    )
    return local_dt.astimezone(dt.timezone.utc).strftime(
        '%Y-%m-%dT%H:%M:%S.000Z'
    )


def build_query_payload(
    entry: dict,
    table: dict,
    email: str,
    day: dt.date,
) -> dict:
    """构造与前端「筛选」按钮完全一致的请求体（便于单元测试）。"""
    data_source = str((table.get('dataConfig') or {}).get('dataSource') or '')
    start_iso = _js_iso_utc(day)
    end_iso = _js_iso_utc(day, 1)
    conditions: list[dict] = []
    for widget in entry.get('widgetGroup') or []:
        if not isinstance(widget, dict):
            continue
        if widget.get('widgetType') != 'filter_widget':
            continue
        if table.get('widgetId') not in (widget.get('triggers') or []):
            continue
        field = next(
            (
                item
                for item in widget.get('fields') or []
                if isinstance(item, dict)
                and item.get('modelLabel') == data_source
            ),
            None,
        )
        if field is None:
            continue
        field_name = str(field.get('field') or '')
        condition = {
            'formType': widget.get('formType'),
            'propertyLabel': field_name,
            'operator': widget.get('operator'),
            'isDynamicParam': field.get('isDynamicParam'),
        }
        params = copy.deepcopy(
            (widget.get('defaultConfig') or {}).get('filterParams') or {}
        )
        condition.update(params)
        if field_name.startswith('time'):
            condition['value'] = [start_iso, end_iso]
        elif field_name.startswith('email'):
            condition['value'] = [email]
        else:
            continue
        conditions.insert(0, condition)

    table_payload = copy.deepcopy(table)
    table_payload['filter'] = {'cond': conditions, 'rel': 'and'}
    table_payload['page'] = 1
    return {
        'processBatchId': str(uuid.uuid4()),
        'entryId': entry.get('entryId'),
        'widgetGroup': [table_payload],
    }


def trigger_work_log(
    base_url: str,
    username: str,
    password: str,
    email: str,
    *,
    day: Optional[dt.date] = None,
    timeout: int = 25,
    cert_pin: str = '',
) -> dict:
    """登录工作台并触发一次「筛选」，让机器人把当日日志发到本人邮箱。"""
    base = (base_url or DEFAULT_WORKBENCH_BASE_URL).strip().rstrip('/')
    username = (username or '').strip()
    email = (email or '').strip()
    pin = _normalize_pin(cert_pin)
    if not base:
        raise WorkbenchError('未配置工作台地址')
    if not base.startswith('https://'):
        raise WorkbenchError('为保护账号密码，工作台地址必须使用 https')
    if not username or not password:
        raise WorkbenchError('未配置工作台账号或密码')
    if not email:
        raise WorkbenchError('未配置日志接收邮箱')
    target_day = day or dt.date.today()

    token, user_id = _login(base, username, password, cert_pin=pin)
    app_id = _find_app(base, token, user_id, cert_pin=pin)
    entry, table = _find_table_widget(
        base, token, user_id, app_id, cert_pin=pin
    )
    payload = build_query_payload(entry, table, email, target_day)
    response = _http_json(
        base + f'{_WORKBENCH_API_PREFIX}/app/{app_id}/dash/queryDashViewData',
        method='POST',
        body=payload,
        headers=_signed_headers(token, user_id),
        timeout=timeout,
        cert_pin=pin,
    )

    message = ''
    success = False
    if isinstance(response, list):
        for item in response:
            if not isinstance(item, dict) or not item.get('success'):
                continue
            success = True
            rows = item.get('data') or []
            if rows and isinstance(rows[0], dict):
                message = str(rows[0].get('message') or '').strip()
            break
    if not success:
        raise WorkbenchError(f'工作台拒绝触发: {str(response)[:200]}')
    result = {
        'message': message or '已触发工作台日志邮件',
        'app_id': app_id,
        'date': target_day.isoformat(),
    }
    log(
        f'工作台日志邮件已触发: {target_day.isoformat()} '
        f'-> {email} | {result["message"]}'
    )
    return result


def fetch_cert_fingerprint(base_url: str, *, timeout: int = 20) -> str:
    """连接工作台并返回服务器证书 SHA-256 指纹（不发送账号密码）。"""
    base = (base_url or '').strip().rstrip('/')
    if not base.startswith('https://'):
        raise WorkbenchError('工作台地址必须使用 https')
    parts = urllib.parse.urlsplit(base)
    if not parts.hostname:
        raise WorkbenchError('工作台地址无效，请检查主机名')
    connection = http.client.HTTPSConnection(
        parts.hostname,
        parts.port,
        timeout=timeout,
        context=ssl._create_unverified_context(),
    )
    try:
        connection.connect()
        der = connection.sock.getpeercert(binary_form=True)
        if not der:
            raise WorkbenchError('无法读取工作台证书')
        return hashlib.sha256(der).hexdigest()
    except WorkbenchError:
        raise
    except Exception as exc:
        raise WorkbenchError(f'获取工作台证书失败: {exc}') from exc
    finally:
        try:
            connection.close()
        except Exception:
            pass


__all__ = [
    'DEFAULT_WORKBENCH_BASE_URL',
    'DEFAULT_WORKBENCH_TRIGGER_MINUTES',
    'WorkbenchAuthError',
    'WorkbenchError',
    'build_query_payload',
    'fetch_cert_fingerprint',
    'trigger_work_log',
]
