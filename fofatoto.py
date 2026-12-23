#!/usr/bin/env python3
# -c 是检查账号的选项。程序不会通过 sys.executable 启动 Python 子进程。
# nuitka-project: --no-deployment-flag=self-execution
"""
FOFA 查询工具 - 单文件
"""

from __future__ import annotations

import argparse
import base64
import csv
import errno
import gzip
import hashlib
import hmac
import html
import http.client
import http.cookies
import http.server
import io
import ipaddress
import json
import math
import os
import re
import secrets
import select
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import urllib.error
import urllib.request
import uuid
import webbrowser
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from enum import StrEnum
from html.parser import HTMLParser
from pathlib import Path
from types import MappingProxyType
from typing import Callable, Generic, Mapping, Optional, TypeVar
from urllib.parse import parse_qs, quote, unquote_to_bytes, urlencode, urljoin, urlparse

# ============ Banner ============

APP_VERSION = "1.12.5"
GITHUB_URL = "https://github.com/keyblues/fofatoto"
_API_KEY_PLACEHOLDER = "your-fofa-key-here"
HUNTER_BASE_URL = "https://hunter.qianxin.com"
_HUNTER_KEY_PLACEHOLDER = "your-hunter-key-here"
_HUNTER_POINT_LABELS = {
    "rest_equity_point": "剩余权益积分",
    "rest_free_point": "今日剩余免费积分",
    "day_free_point": "每日免费积分上限",
}
DEFAULT_CONFIG_TOML = f"""# 可选。填写某个账号的 name，省略时使用第一个可用账号。
# default_account = "个人账号"

# 支持多账号切换，添加账号时复制整个 [[accounts]] 段。
[[accounts]]
# name = "个人账号"
# 使用中转服务时填写完整的 HTTP 或 HTTPS 地址。
url = "https://fofa.info"
key = "{_API_KEY_PLACEHOLDER}"

# 可选。添加后可在 Web 账号弹窗选择 Hunter。
# [[accounts]]
# name = "Hunter"
# provider = "hunter"
# key = "{_HUNTER_KEY_PLACEHOLDER}"

# Web 登录默认关闭。开启时将 enabled 设为 true，并填写自己的访问密钥。
[web_auth]
enabled = false
secret = ""
"""
LEGACY_CONFIG_JSON = json.dumps(
    {
        "url": "https://fofa.info",
        "key": _API_KEY_PLACEHOLDER,
        "web_auth": {"enabled": False, "secret": ""},
    },
    ensure_ascii=False,
    indent=4,
) + "\n"
DEFAULT_WEB_PORT = 17380
FOFA_PAGE_MAX_SIZE = 10000
FOFA_PREVIEW_DEFAULT_SIZE = 100
_URL_DEFAULT_PORTS = {"http": "80", "https": "443"}
_URL_HTTPS_PORTS = (_URL_DEFAULT_PORTS["https"], "8443", "4443")
DEFAULT_FIELD_LIST = [
    "host",
    "ip",
    "port",
    "protocol",
    "domain",
    "title",
    "server",
    "country",
    "city",
]
DEFAULT_FIELDS = ",".join(DEFAULT_FIELD_LIST)

# 已知第三方 FOFA 中转站的账户信息查询 API
# 键为域名（后缀匹配），值为 URL 模板（{base_url} / {key} 占位符）
# 未匹配时回退到标准 FOFA /api/v1/info/my 接口。
RELAY_INFO_APIS = {
    "fafaapi.info": "{base_url}/fofaapi/v1/validate-key?key={key}",
}

BANNER = rf"""  _____ ___  _____ _      _____ ___ _____ ___
 |  ___/ _ \|  ___/ \    |_   _/ _ \_   _/ _ \
 | |_ | | | | |_ / _ \     | || | | || || | | |
 |  _|| |_| |  _/ ___ \    | || |_| || || |_| |
 |_|   \___/|_|/_/   \_\   |_| \___/ |_| \___/

                        FOFA Query Tool v{APP_VERSION}
                        {GITHUB_URL}"""

def _enable_windows_ansi() -> bool:
    """在 Windows 控制台（含双击 exe / cmd / Windows Terminal）开启 VT/ANSI 颜色支持。"""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
        kernel32.GetStdHandle.restype = wintypes.HANDLE
        kernel32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetConsoleMode.restype = wintypes.BOOL
        kernel32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.SetConsoleMode.restype = wintypes.BOOL

        invalid_handle = wintypes.HANDLE(-1).value
        enable_vt = 0x0001 | 0x0004  # ENABLE_PROCESSED_OUTPUT | ENABLE_VIRTUAL_TERMINAL_PROCESSING
        stdout_ok = False
        for std_id, is_stdout in ((-11, True), (-12, False)):  # STD_OUTPUT_HANDLE, STD_ERROR_HANDLE
            handle = kernel32.GetStdHandle(wintypes.DWORD(std_id))
            if not handle or handle == invalid_handle:
                continue
            mode = wintypes.DWORD()
            if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                continue
            if (mode.value & enable_vt) == enable_vt or kernel32.SetConsoleMode(handle, mode.value | enable_vt):
                if is_stdout:
                    stdout_ok = True
        return stdout_ok
    except Exception:
        return False


def _detect_color_enabled(
    *,
    env: Optional[Mapping[str, str]] = None,
    interactive: Optional[bool] = None,
    os_name: Optional[str] = None,
    enable_windows_ansi: Callable[[], bool] = _enable_windows_ansi,
) -> bool:
    env = os.environ if env is None else env
    interactive = sys.stdout.isatty() if interactive is None else interactive
    os_name = os.name if os_name is None else os_name
    if env.get("NO_COLOR"):
        return False
    if env.get("FORCE_COLOR"):
        if os_name == "nt":
            enable_windows_ansi()
        return True
    if not interactive:
        return False
    if os_name != "nt":
        return True
    if enable_windows_ansi():
        return True
    return bool(
        env.get("WT_SESSION")
        or env.get("ANSICON")
        or env.get("TERM_PROGRAM")
        or env.get("ConEmuANSI") == "ON"
    )


INTERACTIVE_OUTPUT = sys.stdout.isatty()
COLOR_ENABLED = _detect_color_enabled(interactive=INTERACTIVE_OUTPUT)

GREEN = "\033[92m" if COLOR_ENABLED else ""
YELLOW = "\033[93m" if COLOR_ENABLED else ""
RED = "\033[91m" if COLOR_ENABLED else ""
CYAN = "\033[96m" if COLOR_ENABLED else ""
GRAY = "\033[90m" if COLOR_ENABLED else ""
BOLD = "\033[1m" if COLOR_ENABLED else ""
RESET = "\033[0m" if COLOR_ENABLED else ""

def highlight(text: str, value: str) -> str:
    return f"{text}: {BOLD}{value}{RESET}"


# ============ Web UI 模板 ============

# Web UI 字段选择器的字段分组（分类名 -> 字段列表），经 __FIELD_CATEGORIES_JSON__
# 占位符注入前端。字段全集以 FofaResult 为准（KNOWN_FIELDS | CUSTOM_FIELDS），
# 模块加载时 _validate_web_field_categories() 校验分组与之完全一致。
WEB_FIELD_CATEGORIES: list[dict] = [
    {"name": "核心", "fields": ["host", "ip", "port", "protocol", "domain"]},
    {"name": "服务", "fields": ["title", "server", "product", "version"]},
    {
        "name": "位置",
        "fields": ["country", "city", "region", "country_name", "latitude", "longitude"],
    },
    {"name": "网络", "fields": ["asn", "org", "base_protocol", "link", "url"]},
    {"name": "证书", "fields": ["cert", "jarm", "icp", "cname", "header", "banner"]},
    {"name": "时间", "fields": ["lastupdatetime"]},
    {"name": "系统", "fields": ["os", "product_category"]},
]

# Hunter 个人和企业语法查询接口共用的返回字段。
HUNTER_FIELD_CATEGORIES = [
    {"name": "核心", "fields": ["url", "ip", "port", "domain", "protocol", "base_protocol", "is_web"]},
    {"name": "服务", "fields": ["web_title", "status_code", "header_server", "header", "banner", "component", "os"]},
    {"name": "网络", "fields": ["ip_tag", "asset_tag", "is_risk_protocol", "isp", "as_org"]},
    {"name": "归属", "fields": ["country", "province", "city", "company", "number", "icp_exception"]},
    {"name": "证书", "fields": ["cert_sha256", "ssl_certificate"]},
    {"name": "时间", "fields": ["updated_at"]},
]
HUNTER_FIELD_NAMES = frozenset(name for category in HUNTER_FIELD_CATEGORIES for name in category["fields"])
HUNTER_DEFAULT_FIELD_LIST = [
    "ip", "domain", "url", "port", "protocol",
    "web_title", "status_code", "number", "country",
]
HUNTER_PREVIEW_DEFAULT_SIZE = 10
HUNTER_PAGE_MAX_SIZE = 100
HUNTER_PREVIEW_MAX_SIZE = 2000
HUNTER_PAGE_INTERVAL = 1.1
HUNTER_TIME_RANGE_DEFAULT = "1m"
HUNTER_TIME_RANGES: tuple[tuple[str, str, Optional[int]], ...] = (
    ("1m", "一个月", None),
    ("6m", "半年", 179),
    ("1y", "一年", 364),
)
_HUNTER_TZ = timezone(timedelta(hours=8))


def _normalize_hunter_time_range(value: object) -> str:
    if value is None or value == "":
        return HUNTER_TIME_RANGE_DEFAULT
    if isinstance(value, str):
        normalized = value.strip().lower()
        if any(key == normalized for key, _, _ in HUNTER_TIME_RANGES):
            return normalized
    raise FofaAPIError("Hunter 时间范围无效，仅支持一个月、半年或一年")


def _hunter_time_window(
    time_range: str = HUNTER_TIME_RANGE_DEFAULT,
    *,
    today: Optional[date] = None,
) -> Optional[tuple[str, str]]:
    normalized = _normalize_hunter_time_range(time_range)
    offset_days = next(days for key, _, days in HUNTER_TIME_RANGES if key == normalized)
    if offset_days is None:
        return None
    end_date = today if today is not None else datetime.now(_HUNTER_TZ).date()
    start_date = end_date - timedelta(days=offset_days)
    return start_date.isoformat(), end_date.isoformat()

AGGREGATE_PROVIDERS = ("fofa", "hunter")
# 两列分别对应 FOFA 和 Hunter 的返回字段（空字符串表示该平台不提供），独立于查询语法的字段映射。
# FOFA /api/v1/search/all 无 status_code 返回字段，通过免费的 header 首行提取 HTTP 状态码。
AGGREGATE_FIELD_MAP = {
    "ip": ("ip", "ip"),
    "domain": ("domain", "domain"),
    "url": ("host", "url"),
    "port": ("port", "port"),
    "protocol": ("protocol", "protocol"),
    "base_protocol": ("base_protocol", "base_protocol"),
    "title": ("title", "web_title"),
    "status_code": ("header", "status_code"),
    "component": ("", "component"),
    "server": ("server", "header_server"),
    "os": ("os", "os"),
    "header": ("header", "header"),
    "banner": ("banner", "banner"),
    "cert": ("cert", "ssl_certificate"),
    "icp": ("icp", "number"),
    "company": ("", "company"),
    "org": ("org", "as_org"),
    "country": ("country", "country"),
    "region": ("region", "province"),
    "city": ("city", "city"),
    "updated_at": ("lastupdatetime", "updated_at"),
}
AGGREGATE_FIELD_CATEGORIES = [
    {"name": "核心", "fields": ["ip", "domain", "url", "port", "protocol", "base_protocol"]},
    {"name": "服务", "fields": ["title", "status_code", "component", "server", "os", "header", "banner"]},
    {"name": "归属", "fields": ["icp", "company", "org", "country", "region", "city"]},
    {"name": "证书", "fields": ["cert"]},
    {"name": "时间", "fields": ["updated_at"]},
]
AGGREGATE_DEFAULT_FIELD_LIST = [
    "ip", "domain", "url", "port", "protocol",
    "title", "status_code", "icp", "country",
]
_AGGREGATE_ENDPOINT_FIELDS = ("url", "ip", "port", "protocol", "base_protocol")

_COUNTRY_CODE_TO_ZH = {
    "CN": "中国", "HK": "中国香港", "TW": "中国台湾", "MO": "中国澳门",
    "US": "美国", "JP": "日本", "KR": "韩国", "SG": "新加坡",
    "GB": "英国", "UK": "英国", "DE": "德国", "FR": "法国",
    "RU": "俄罗斯", "CA": "加拿大", "AU": "澳大利亚", "NL": "荷兰",
    "IN": "印度", "BR": "巴西", "VN": "越南", "TH": "泰国",
    "ID": "印度尼西亚", "MY": "马来西亚", "PH": "菲律宾", "SE": "瑞典",
    "CH": "瑞士", "IT": "意大利", "ES": "西班牙", "PL": "波兰",
    "UA": "乌克兰", "TR": "土耳其", "AE": "阿联酋", "ZA": "南非",
    "MX": "墨西哥", "AR": "阿根廷", "CL": "智利", "CO": "哥伦比亚",
    "IE": "爱尔兰", "FI": "芬兰", "NO": "挪威", "DK": "丹麦",
    "BE": "比利时", "AT": "奥地利", "CZ": "捷克", "PT": "葡萄牙",
    "GR": "希腊", "IL": "以色列", "SA": "沙特阿拉伯", "EG": "埃及",
    "NZ": "新西兰", "PK": "巴基斯坦", "BD": "孟加拉国", "KH": "柬埔寨",
    "LA": "老挝", "MM": "缅甸", "MN": "蒙古", "KZ": "哈萨克斯坦",
    "UZ": "乌兹别克斯坦", "RO": "罗马尼亚", "HU": "匈牙利", "BG": "保加利亚",
    "SK": "斯洛伐克", "HR": "克罗地亚", "RS": "塞尔维亚", "LT": "立陶宛",
    "LV": "拉脱维亚", "EE": "爱沙尼亚", "LU": "卢森堡", "IS": "冰岛",
    "PE": "秘鲁", "VE": "委内瑞拉", "EC": "厄瓜多尔", "UY": "乌拉圭",
    "NG": "尼日利亚", "KE": "肯尼亚", "MA": "摩洛哥", "IR": "伊朗",
    "IQ": "伊拉克", "QA": "卡塔尔", "KW": "科威特", "OM": "阿曼",
    "BH": "巴林", "JO": "约旦", "LK": "斯里兰卡", "NP": "尼泊尔",
    "KP": "朝鲜", "BY": "白俄罗斯", "GE": "格鲁吉亚", "AM": "亚美尼亚",
    "AZ": "阿塞拜疆", "CY": "塞浦路斯", "MT": "马耳他", "PA": "巴拿马",
    "CR": "哥斯达黎加", "PR": "波多黎各", "SC": "塞舌尔", "MU": "毛里求斯",
}
_COUNTRY_ALIASES_TO_ZH = {
    "china": "中国", "中国大陆": "中国", "中华人民共和国": "中国",
    "hong kong": "中国香港", "香港": "中国香港", "香港特别行政区": "中国香港",
    "taiwan": "中国台湾", "台湾": "中国台湾", "台湾省": "中国台湾",
    "macao": "中国澳门", "macau": "中国澳门", "澳门": "中国澳门", "澳门特别行政区": "中国澳门",
    "united states": "美国", "united states of america": "美国", "usa": "美国",
    "japan": "日本", "south korea": "韩国", "korea": "韩国", "singapore": "新加坡",
    "united kingdom": "英国", "germany": "德国", "france": "法国", "russia": "俄罗斯",
    "canada": "加拿大", "australia": "澳大利亚", "netherlands": "荷兰", "india": "印度",
    "brazil": "巴西", "vietnam": "越南", "thailand": "泰国", "indonesia": "印度尼西亚",
    "malaysia": "马来西亚", "philippines": "菲律宾", "sweden": "瑞典", "switzerland": "瑞士",
    "italy": "意大利", "spain": "西班牙", "poland": "波兰", "ukraine": "乌克兰",
    "turkey": "土耳其", "ireland": "爱尔兰", "finland": "芬兰", "norway": "挪威",
    "denmark": "丹麦", "belgium": "比利时", "austria": "奥地利", "israel": "以色列",
}
_COUNTRY_ZH_TO_CODE = {
    name: code for code, name in _COUNTRY_CODE_TO_ZH.items() if code != "UK"
}
_REGION_EN_TO_ZH = {
    "beijing": "北京", "tianjin": "天津", "shanghai": "上海", "chongqing": "重庆",
    "hebei": "河北", "shanxi": "山西", "liaoning": "辽宁", "jilin": "吉林",
    "heilongjiang": "黑龙江", "jiangsu": "江苏", "zhejiang": "浙江", "anhui": "安徽",
    "fujian": "福建", "jiangxi": "江西", "shandong": "山东", "henan": "河南",
    "hubei": "湖北", "hunan": "湖南", "guangdong": "广东", "hainan": "海南",
    "sichuan": "四川", "guizhou": "贵州", "yunnan": "云南", "shaanxi": "陕西",
    "gansu": "甘肃", "qinghai": "青海", "taiwan": "台湾",
    "inner mongolia": "内蒙古", "nei mongol": "内蒙古", "guangxi": "广西",
    "tibet": "西藏", "xizang": "西藏", "ningxia": "宁夏", "xinjiang": "新疆",
    "hong kong": "香港", "macao": "澳门", "macau": "澳门",
}
_CITY_EN_TO_ZH = {
    "beijing": "北京", "shanghai": "上海", "guangzhou": "广州", "shenzhen": "深圳",
    "hangzhou": "杭州", "nanjing": "南京", "wuhan": "武汉", "chengdu": "成都",
    "chongqing": "重庆", "xi'an": "西安", "xian": "西安", "tianjin": "天津",
    "suzhou": "苏州", "dongguan": "东莞", "foshan": "佛山", "changsha": "长沙",
    "zhengzhou": "郑州", "qingdao": "青岛", "jinan": "济南", "dalian": "大连",
    "shenyang": "沈阳", "harbin": "哈尔滨", "changchun": "长春", "fuzhou": "福州",
    "xiamen": "厦门", "hefei": "合肥", "nanchang": "南昌", "kunming": "昆明",
    "guiyang": "贵阳", "nanning": "南宁", "shijiazhuang": "石家庄", "baoding": "保定",
    "taiyuan": "太原", "lanzhou": "兰州", "urumqi": "乌鲁木齐", "hohhot": "呼和浩特",
    "haikou": "海口", "ningbo": "宁波", "wuxi": "无锡", "wenzhou": "温州",
    "zhuhai": "珠海", "huizhou": "惠州", "zhongshan": "中山", "quanzhou": "泉州",
    "yantai": "烟台", "weifang": "潍坊", "xuzhou": "徐州", "changzhou": "常州",
    "nantong": "南通", "shaoxing": "绍兴", "jiaxing": "嘉兴", "jinhua": "金华",
    "taizhou": "台州", "langfang": "廊坊", "tangshan": "唐山", "luoyang": "洛阳",
    "yichang": "宜昌", "xiangyang": "襄阳", "zhuzhou": "株洲", "mianyang": "绵阳",
    "linyi": "临沂", "zibo": "淄博", "jining": "济宁", "weihai": "威海",
    "yangzhou": "扬州", "zhenjiang": "镇江", "yancheng": "盐城", "huaian": "淮安",
    "lianyungang": "连云港", "huzhou": "湖州", "quzhou": "衢州", "lishui": "丽水",
    "wuhu": "芜湖", "bengbu": "蚌埠", "zhangzhou": "漳州", "putian": "莆田",
    "ganzhou": "赣州", "jiujiang": "九江", "shantou": "汕头", "zhanjiang": "湛江",
    "jiangmen": "江门", "zhaoqing": "肇庆", "maoming": "茂名", "qingyuan": "清远",
    "handan": "邯郸", "cangzhou": "沧州", "qinhuangdao": "秦皇岛", "baotou": "包头",
    "datong": "大同", "anshan": "鞍山", "daqing": "大庆", "kaifeng": "开封",
    "xinxiang": "新乡", "nanyang": "南阳", "hengyang": "衡阳", "yueyang": "岳阳",
    "jingzhou": "荆州", "deyang": "德阳", "nanchong": "南充", "yibin": "宜宾",
    "zunyi": "遵义", "liuzhou": "柳州", "guilin": "桂林",
    "yinchuan": "银川", "xining": "西宁", "lhasa": "拉萨", "sanya": "三亚",
    "hong kong": "香港", "macao": "澳门", "macau": "澳门", "taipei": "台北",
    "kaohsiung": "高雄", "taichung": "台中",
    "tokyo": "东京", "osaka": "大阪", "seoul": "首尔", "singapore": "新加坡",
    "london": "伦敦", "new york": "纽约", "los angeles": "洛杉矶", "san jose": "圣何塞",
    "san francisco": "旧金山", "seattle": "西雅图", "ashburn": "阿什本",
    "chicago": "芝加哥", "dallas": "达拉斯", "miami": "迈阿密", "frankfurt": "法兰克福",
    "amsterdam": "阿姆斯特丹", "paris": "巴黎", "moscow": "莫斯科", "sydney": "悉尼",
    "melbourne": "墨尔本", "toronto": "多伦多", "montreal": "蒙特利尔",
    "mumbai": "孟买", "bangalore": "班加罗尔", "bangkok": "曼谷", "hanoi": "河内",
    "ho chi minh city": "胡志明市", "jakarta": "雅加达", "kuala lumpur": "吉隆坡",
    "manila": "马尼拉", "dubai": "迪拜",
}


def _place_en_title(name: str) -> str:
    return " ".join(part[0].upper() + part[1:] for part in name.split(" ") if part)


_REGION_ZH_TO_EN: dict[str, str] = {}
for _en_name, _zh_name in _REGION_EN_TO_ZH.items():
    _REGION_ZH_TO_EN.setdefault(_zh_name, _place_en_title(_en_name))

_CITY_ZH_TO_EN: dict[str, str] = {}
for _en_name, _zh_name in _CITY_EN_TO_ZH.items():
    _CITY_ZH_TO_EN.setdefault(_zh_name, _place_en_title(_en_name))

WEB_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>FOFATOTO</title>
<style>
:root{--primary:#1a365d;--primary-dark:#0f2440;--primary-light:#2c5282;--accent:#3182ce;--accent-hover:#2b6cb0;--accent-border:rgba(49,130,206,0.3);--bg:#e6e9ee;--card-bg:#fff;--text:#1a202c;--text-secondary:#64748b;--border:#d0d5dd;--table-header:#f1f5f9;--table-stripe:#f4f7fb;--success:#16a34a;--danger:#dc2626;--warning:#d97706;--chip-bg:#e8f0fe;--chip-border:#c5d9f0;--src-fofa:#4f5fd6;--src-hunter:#2f7d3a;--src-both:#7c4ddb}
*{box-sizing:border-box;margin:0;padding:0}
::-webkit-scrollbar{width:8px;height:8px;background:transparent}
::-webkit-scrollbar-track,::-webkit-scrollbar-corner{background:transparent}
::-webkit-scrollbar-thumb{background:rgba(100,116,139,.32);background-clip:padding-box;border:2px solid transparent;border-radius:8px;min-height:32px;min-width:32px}
::-webkit-scrollbar-thumb:hover{background-color:rgba(100,116,139,.55)}
::-webkit-scrollbar-thumb:active{background-color:rgba(71,85,105,.7)}
::-webkit-scrollbar-button{display:none;width:0;height:0}
@supports not selector(::-webkit-scrollbar){*{scrollbar-width:thin;scrollbar-color:rgba(100,116,139,.4) transparent}}
html{height:100%;overflow:hidden}
body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;background:var(--bg);color:var(--text);font-size:13px;line-height:1.5;height:100dvh;overflow:hidden}
.header{background:var(--primary-dark);color:#fff;padding:0 28px;min-height:52px;display:flex;align-items:center;justify-content:space-between;gap:16px;font-size:13px;border-bottom:2px solid var(--primary)}
.header .brand{display:flex;align-items:baseline;gap:8px;min-width:0}
.header .logo{font-weight:700;font-size:17px;line-height:1;letter-spacing:1.5px;color:#e2e8f0;text-decoration:none;white-space:nowrap}
.header .logo:hover{color:#fff}
.version-badge{display:inline-block;font-size:11px;line-height:1;font-weight:600;letter-spacing:0;color:#94a3b8;white-space:nowrap}
.update-badge{display:none;font-size:11px;line-height:1;font-weight:600;color:#fbd38d;text-decoration:none;border:1px solid rgba(251,211,141,.45);border-radius:999px;padding:3px 7px;white-space:nowrap}
.update-badge:hover{color:#fff;border-color:#fbd38d}
.header .account{display:flex;gap:12px;align-items:center;justify-content:flex-end;flex-wrap:wrap;font-size:12px;color:#a0aec0;min-width:0;text-align:right}
.header .account strong{color:#e2e8f0}
.account-picker{min-width:0}
.account-picker summary{display:flex;align-items:center;gap:7px;cursor:pointer;list-style:none}
.account-picker summary::-webkit-details-marker{display:none}
.account-picker summary:hover .account-name,.account-picker summary:focus-visible .account-name{color:#fff;text-decoration:underline;text-underline-offset:3px}
.account-avatar{display:inline-flex;align-items:center;justify-content:center;position:relative;overflow:hidden;width:28px;height:28px;border-radius:50%;background:rgba(148,163,184,.2);color:#cbd5e1;flex-shrink:0}
.account-avatar img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
.account-name{max-width:160px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:600;color:#e2e8f0}
.account-chevron{width:6px;height:6px;margin:-3px 2px 0 0;border:solid currentColor;border-width:0 1px 1px 0;transform:rotate(45deg);flex-shrink:0}
.account-picker[open] .account-chevron{transform:rotate(225deg);margin-top:3px}
.account-popup{position:fixed;top:calc(var(--header-height,52px) + 8px);left:14px;z-index:100;width:312px;max-width:calc(100vw - 28px);text-align:left;color:var(--text);background:var(--card-bg);border:1px solid var(--border);border-radius:4px;box-shadow:0 8px 24px rgba(15,36,64,.18)}
.account-sections{display:grid;grid-template-columns:minmax(0,1fr)}
.account-popup[data-layout="columns"]{width:552px}
.account-popup[data-layout="columns"] .account-sections{grid-template-columns:repeat(2,minmax(0,1fr))}
.account-popup[data-layout="columns"] .account-section+.account-section{border-left:1px solid var(--border)}
.account-section{min-width:0;padding:10px 12px}
.account-section-title{font-size:12px;font-weight:600;color:var(--text-secondary);margin-bottom:6px}
.account-service-tabs{display:none;background:var(--card-bg);border-bottom:2px solid var(--border);border-radius:4px 4px 0 0}
.account-popup[data-layout="tabs"] .account-service-tabs{display:flex}
.account-popup[data-layout="tabs"] .account-section-title,.account-popup[data-layout="tabs"][data-provider="fofa"] #hunterAccounts,.account-popup[data-layout="tabs"][data-provider="hunter"] #fofaAccounts{display:none}
.account-service-tab{flex:1 1 0;min-width:0;padding:7px 8px;font-size:12px;text-align:center}
.select-field{position:relative;min-width:0}
.select-field::after{content:"";position:absolute;z-index:1;top:50%;right:10px;width:6px;height:6px;border:solid var(--text-secondary);border-width:0 1px 1px 0;transform:translateY(-70%) rotate(45deg);pointer-events:none}
.select-field:hover::after,.select-field:focus-within::after{border-color:var(--accent)}
.select-field select{appearance:none;display:block;width:100%;min-width:0;padding:4px 26px 4px 8px;font:inherit;font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.select-field select:focus-visible{border-color:var(--accent);outline:2px solid var(--accent-border);outline-offset:1px}
@supports (appearance:base-select){
.select-field select,.select-field select::picker(select){appearance:base-select}
.select-field select>button{display:block;width:100%;min-width:0;padding:0;border:0;background:none;color:inherit;font:inherit;text-align:left}
.select-field selectedcontent{display:block;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.select-field select::picker-icon{display:none}
.select-field:has(select:open)::after{transform:translateY(-30%) rotate(225deg)}
.select-field select::picker(select){width:anchor-size(width);min-width:0;max-width:calc(100vw - 28px);margin-top:4px;padding:3px;color:var(--text);background:var(--card-bg);border:1px solid var(--border);border-radius:2px;box-shadow:0 4px 12px rgba(0,0,0,0.08)}
.select-field option:not([hidden]){min-width:0;gap:6px;padding:4px 7px;border-radius:2px;white-space:normal;overflow-wrap:anywhere;cursor:pointer}
.select-field option:hover,.select-field option:focus-visible{background:var(--table-header)}
.select-field option:checked{background:#eff6ff;color:var(--accent);font-weight:600}
.select-field option::checkmark{order:1;margin-left:auto;color:var(--accent)}
}
.account-detail{border-top:1px solid var(--border);margin-top:8px;padding-top:8px;line-height:1.5}
.account-facts{display:grid;gap:4px 10px}
.account-facts[hidden]{display:none}
.account-fact{display:grid;grid-template-columns:78px minmax(0,1fr);align-items:baseline;gap:8px;min-width:0}
.account-fact dt,.account-fact dd,.account-detail-error{min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.account-fact dt,.account-detail-message{color:var(--text-secondary)}
.account-fact dd{font-variant-numeric:tabular-nums}
.account-detail-error{color:var(--danger);margin-top:4px}
.account-popup-actions{display:flex;justify-content:flex-end;gap:8px;padding:6px 12px;border-top:1px solid var(--border)}
.account-popup-actions .mini-btn{flex:0 1 auto;margin:0}
.account-popup[data-compact="true"] .account-section{padding:7px 10px}
.account-popup[data-compact="true"] .account-detail{border:0;margin:0;padding:0}
.account-popup[data-compact="true"][data-view="accounts"] .account-detail,.account-popup[data-compact="true"][data-view="details"] .select-field{display:none}
.account-popup[data-compact="true"] .account-facts{grid-template-columns:repeat(2,minmax(0,1fr));gap:4px 8px}
.account-popup[data-compact="true"] .account-fact{display:block}
.account-popup[data-compact="true"] .account-fact-wide{grid-column:1/-1;display:grid;grid-template-columns:74px minmax(0,1fr)}
.account-status{display:flex;align-items:center;justify-content:inherit;flex-wrap:wrap;gap:inherit;min-width:0;line-height:1.6}
.account-status[hidden]{display:none}
.vip-badge{padding:2px 8px;border-radius:2px;font-size:11px;font-weight:600}
.vip-badge.active{background:var(--success);color:#fff}
.vip-badge.inactive{background:var(--danger);color:#fff}
.vip-badge.relay{background:rgba(148,163,184,.2);color:#e2e8f0}
.container{width:100%;max-width:1400px;height:calc(100dvh - var(--header-height,52px));margin:0 auto;padding:16px 24px;overflow-y:auto;overscroll-behavior:contain}
.mode-tabs{display:flex;overflow-x:auto;overflow-y:hidden;border-bottom:2px solid var(--border);margin-bottom:16px;background:var(--card-bg);border-radius:2px 2px 0 0}
.mode-tab{flex:0 0 auto;padding:10px 20px;font-size:13px}
.mode-tab,.account-service-tab{font-weight:600;color:var(--text-secondary);cursor:pointer;border:none;background:none;border-bottom:2px solid transparent;margin-bottom:-2px;transition:all 0.15s ease}
.mode-tab:hover,.account-service-tab:hover{color:var(--primary)}
.mode-tab.active,.account-service-tab[aria-pressed=true]{color:var(--primary);border-bottom-color:var(--accent)}
.card{background:var(--card-bg);border:1px solid var(--border);border-left:3px solid var(--accent-border);border-radius:2px;padding:16px;margin-bottom:16px}
.search-card{--search-row-gap:8px;--search-control-height:38px;--option-control-height:26px;--option-group-gap:10px;--option-text-inset:8px;padding-block:14px}
.search-row{display:flex;gap:var(--search-row-gap);align-items:flex-start}
.search-input-wrap{position:relative;flex:1;min-width:0;min-height:var(--search-control-height)}
.search-row input[type=text]{width:100%;padding:8px 12px;font-size:13px;font-family:"SF Mono","Fira Code",Consolas,Monaco,monospace;border:1px solid var(--border);border-radius:2px;background:#fafbfc;color:var(--text);outline:none;transition:all 0.15s ease}
.search-row input[type=text]:focus{border-color:var(--accent);background:#fff}
.search-row textarea#queryInput{display:block;width:100%;padding:8px 12px;font-size:13px;line-height:1.5;font-family:"SF Mono","Fira Code",Consolas,Monaco,monospace;border:1px solid var(--border);border-radius:2px;background:#fafbfc;color:var(--text);outline:none;transition:border-color 0.15s ease,background 0.15s ease;resize:none;overflow:hidden;white-space:nowrap;min-height:var(--search-control-height);max-height:200px}
.search-row textarea#queryInput:focus{border-color:var(--accent);background:#fff;position:absolute;left:0;right:0;top:0;z-index:50;box-shadow:0 6px 18px rgba(15,36,64,0.16);white-space:pre-wrap;max-height:calc(100dvh - 160px)}
.search-row textarea#queryInput.drop-target{border-color:var(--accent);background:#eff6ff;outline:2px dashed rgba(49,130,206,0.45);outline-offset:-2px}
.search-row .btn{flex-shrink:0;min-height:var(--search-control-height)}
.btn{padding:8px 20px;font-size:13px;font-weight:600;border:1px solid transparent;border-radius:2px;cursor:pointer;white-space:nowrap;transition:all 0.15s ease}
.btn:disabled{opacity:.65;cursor:not-allowed}
.btn-primary{background:var(--accent);color:#fff;border-color:var(--accent)}
.btn-primary:hover{background:var(--accent-hover)}
.btn-secondary{background:var(--card-bg);color:var(--text);border-color:var(--border)}
.btn-secondary:hover{background:#f1f5f9}
.btn-danger{background:var(--danger);color:#fff;border-color:var(--danger)}
.btn-danger:hover{background:#b91c1c}
.field-row{display:flex;gap:8px;margin-top:var(--search-row-gap)}
.field-row>label{font-size:12px;line-height:22px;color:var(--text-secondary);font-weight:600;flex-shrink:0}
.field-picker{position:relative;flex:1;min-width:0}
.field-control{display:flex;flex-wrap:wrap;gap:4px;align-items:center;min-height:22px}
.chip{display:inline-flex;align-items:center;gap:3px;background:var(--chip-bg);border:1px solid var(--chip-border);border-radius:2px;padding:2px 6px;font-size:11px;cursor:grab;user-select:none;font-family:"SF Mono","Fira Code",Consolas,Monaco,monospace;transition:all 0.15s ease}
.chip:hover{border-color:var(--accent)}
.chip-label{line-height:1.4}
.chip-remove{cursor:pointer;color:var(--text-secondary);font-size:13px;line-height:1;width:14px;height:14px;display:inline-flex;align-items:center;justify-content:center;border-radius:1px;transition:all 0.15s ease}
.chip-remove:hover{color:var(--danger);background:rgba(220,38,38,0.08)}
.chip.dragging{opacity:.35;cursor:grabbing}
.chip.drop-before{box-shadow:-2px 0 0 0 var(--accent)}
.chip.drop-after{box-shadow:2px 0 0 0 var(--accent)}
.field-trigger{display:inline-flex;align-items:center;justify-content:center;width:22px;height:22px;border:1px dashed var(--border);border-radius:2px;cursor:pointer;color:var(--text-secondary);font-size:15px;font-weight:700;line-height:1;transition:all 0.15s ease;flex-shrink:0}
.field-trigger:hover{border-color:var(--accent);color:var(--accent);background:var(--chip-bg)}
.field-panel{display:none;position:absolute;top:calc(100% + 4px);inset-inline:0;background:var(--card-bg);border:1px solid var(--border);border-radius:2px;z-index:200;max-height:340px;overflow:hidden;box-shadow:0 4px 16px rgba(0,0,0,0.12)}
.field-panel.open{display:flex;flex-direction:column}
.fp-search-wrap{padding:8px;border-bottom:1px solid var(--border);flex-shrink:0}
.fp-search{width:100%;padding:5px 8px;font-size:12px;border:1px solid var(--border);border-radius:2px;background:#fafbfc;outline:none;font-family:"SF Mono","Fira Code",Consolas,Monaco,monospace;transition:all 0.15s ease}
.fp-search:focus{border-color:var(--accent);background:#fff}
.fp-body{overflow-y:auto;flex:1;padding:4px 0}
.fp-cat-name{font-size:10px;font-weight:700;color:var(--text-secondary);text-transform:uppercase;letter-spacing:0.8px;padding:6px 10px 4px}
.fp-cat-fields{display:flex;flex-wrap:wrap;gap:2px;padding:0 8px 6px}
.fp-field{display:inline-flex;align-items:center;user-select:none;font-size:11px;font-family:"SF Mono","Fira Code",Consolas,Monaco,monospace;padding:3px 8px;border:1px solid var(--border);border-radius:2px;background:var(--card-bg);color:var(--text);cursor:grab;transition:all 0.15s ease;line-height:1.4}
.fp-field.dragging{opacity:.35;cursor:grabbing}
.fp-field:hover{border-color:var(--accent);color:var(--accent)}
.fp-field.selected{background:var(--accent);color:#fff;border-color:var(--accent)}
.fp-field.selected::after{content:'';display:inline-block;width:10px;height:10px;margin-left:4px;background:rgba(255,255,255,0.9);clip-path:polygon(20% 50%,40% 70%,80% 20%,70% 15%,40% 55%,28% 40%);vertical-align:middle}
.fp-field.hidden{display:none}
.fp-empty{padding:16px 10px;text-align:center;color:var(--text-secondary);font-size:12px}
.options-row{display:flex;align-items:center;flex-wrap:wrap;gap:6px var(--option-group-gap);margin-top:var(--search-row-gap);min-height:var(--option-control-height)}
.options-row label{font-size:12px;color:var(--text-secondary);font-weight:600}
.option-control{display:flex;align-items:center;gap:8px;min-height:var(--option-control-height);white-space:nowrap}
.options-row .mini-btn,.option-control select,.option-control input:is([type=number],[type=text]){height:var(--option-control-height);line-height:16px}
.option-control input:is([type=number],[type=text]){width:68px;padding:0 var(--option-text-inset);font-family:inherit;font-weight:inherit;font-size:11px;font-variant-numeric:tabular-nums;color:var(--text);border:1px solid var(--border);border-radius:2px;background:#fafbfc;outline:none;transition:border-color 0.15s ease,background-color 0.15s ease}
.option-control input[type=text]{width:92px}
.option-control input.option-limit{width:84px}
.option-limit-hint{font-weight:400;color:var(--text-secondary)}
.option-control input:is([type=number],[type=text]):focus{border-color:var(--accent);background:var(--card-bg);outline:2px solid var(--accent-border);outline-offset:1px}
.option-control input[type=checkbox]{margin:0}
.instant-selectors,.instant-actions{display:flex;align-items:center;gap:var(--option-group-gap)}
.instant-selectors .select-field{width:68px}
.instant-selectors>label:first-child .select-field{width:76px}
.instant-selectors .select-field select{padding-block:0;padding-inline:var(--option-text-inset) 22px;text-align:left;font-variant-numeric:tabular-nums}
.instant-selectors .select-field::after{right:8px;transform:translateY(calc(-50% - 2px)) rotate(45deg)}
@supports (appearance:base-select){
.instant-selectors .select-field select{display:flex;align-items:center}
.instant-selectors .select-field:has(select:open)::after{transform:translateY(calc(-50% + 2px)) rotate(225deg)}
.instant-selectors .select-field select::picker(select){padding:2px 0}
.instant-selectors .select-field option:not([hidden]){align-items:center;gap:4px;min-height:var(--option-control-height);padding:3px var(--option-text-inset);white-space:nowrap;overflow-wrap:normal}
}
.options-row .mini-btn{display:inline-flex;align-items:center;justify-content:center;padding:0 var(--option-text-inset);white-space:nowrap}
#instantOptions [hidden]{display:none}
#exclusionChips{flex-basis:100%;min-width:0}
#exclusionChips:empty{display:none}
.batch-textarea{display:block;width:100%;min-height:160px;margin-top:var(--search-row-gap);padding:10px;font-size:12px;font-family:"SF Mono","Fira Code",Consolas,Monaco,monospace;border:1px solid var(--border);border-radius:2px;background:#fafbfc;resize:vertical;outline:none;transition:all 0.15s ease}
.batch-textarea:focus{border-color:var(--accent);background:#fff}
.history-dropdown{display:none;position:absolute;top:calc(100% + 4px);left:0;right:0;z-index:80;background:var(--card-bg);border:1px solid var(--border);border-radius:2px;max-height:min(300px,calc(100dvh - 180px));overflow-y:auto;overscroll-behavior:contain;box-shadow:0 8px 18px rgba(15,36,64,0.14)}
.history-dropdown.show{display:block}
.history-item{display:flex;justify-content:space-between;align-items:center;gap:8px;padding:6px 12px;font-size:12px;font-family:"SF Mono","Fira Code",Consolas,Monaco,monospace;border-bottom:1px solid var(--border);cursor:pointer}
.history-item:last-child{border-bottom:none}
.history-item:hover,.history-item.active{background:var(--table-stripe)}
.history-item .query-text{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.history-actions{display:flex;gap:4px;margin-left:12px;flex-shrink:0}
.h-act{font-size:11px;color:var(--text-secondary);cursor:pointer;padding:2px 6px;border:1px solid var(--border);border-radius:2px;background:var(--card-bg);transition:all 0.15s ease}
.h-act:hover{background:var(--table-header);color:var(--text)}
.h-act.del:hover{color:var(--danger);border-color:var(--danger)}
.stats-bar{display:flex;align-items:center;justify-content:space-between;gap:16px;padding:10px 16px 5px;background:var(--table-header);border:1px solid var(--border);border-radius:2px;margin-bottom:12px;font-size:12px;color:var(--text-secondary)}
.stats-metrics{display:flex;gap:28px;align-items:center;flex-wrap:wrap}
.stats-actions{display:flex;gap:6px;align-items:center;flex-wrap:wrap}
.aggregate-errors{padding:8px 16px;border-top:1px solid var(--border);color:var(--danger);font-size:12px;line-height:1.6;overflow-wrap:anywhere}
.aggregate-errors[hidden]{display:none}
.preview-status{font-size:11px;font-weight:600;color:var(--success);white-space:nowrap;max-width:260px;overflow:hidden;text-overflow:ellipsis}
.stat-item{display:inline-flex;align-items:center;gap:6px}
.stat-filter{font:inherit;color:inherit;background:transparent;border:1px solid transparent;border-radius:3px;padding:2px 6px;margin:-2px -6px;cursor:pointer;transition:background-color 0.15s ease,border-color 0.15s ease,color 0.15s ease}
.stat-filter:hover{background:var(--card-bg);border-color:var(--border);color:var(--text)}
.stat-filter:focus-visible{outline:2px solid var(--accent-border);outline-offset:1px}
.stat-filter.active[data-source-filter="fofa"]{background:#eaeefd;border-color:#bcc7f5;color:var(--src-fofa)}
.stat-filter.active[data-source-filter="hunter"]{background:#e9f4ea;border-color:#b5dcb9;color:var(--src-hunter)}
.stat-filter.active[data-source-filter="both"]{background:#f1eafd;border-color:#cdb8f5;color:var(--src-both)}
.stat-filter.active .stat-value{color:inherit}
.stat-dot{display:inline-block;width:7px;height:7px;border-radius:50%;flex-shrink:0}
.stat-value{font-weight:700;color:var(--text)}
.mini-btn{display:inline-flex;align-items:center;justify-content:center;height:26px;padding:0 8px;font-family:inherit;font-size:11px;line-height:16px;white-space:nowrap}
.mini-btn[hidden]{display:none}
.mini-btn,.select-field select{font-weight:600;border:1px solid var(--border);border-radius:2px;background:var(--card-bg);color:var(--text-secondary);cursor:pointer;transition:all 0.15s ease}
.mini-btn:hover,.select-field select:hover{border-color:var(--accent);color:var(--accent);background:#eff6ff}
.mini-btn.pick-active{border-color:var(--warning);color:var(--warning);background:#fffbeb}
#resultsTable.picking td{cursor:crosshair}
#resultsTable.picking td:hover{background:#fffbeb;outline:1px solid var(--warning);box-shadow:inset 0 0 0 1px var(--warning)}
.settings-wrap{position:relative;display:flex}
.settings-popup{display:none;position:absolute;top:100%;left:0;margin-top:4px;background:var(--card-bg);border:1px solid var(--border);border-radius:2px;padding:10px 12px;z-index:100;box-shadow:0 4px 12px rgba(0,0,0,0.08);min-width:180px;max-width:calc(100vw - 48px)}
.settings-popup.show{display:block}
.settings-popup label{display:flex;align-items:center;gap:6px;padding:4px 0;font-size:12px;cursor:pointer;white-space:nowrap}
.settings-popup .settings-select-row{justify-content:space-between;gap:8px;cursor:default}
.settings-popup .settings-select-row .select-field{width:80px;flex-shrink:0}
.settings-popup .settings-select-row .select-field select{height:24px;padding:0 22px 0 8px;line-height:16px;text-align:left}
.settings-popup .settings-select-row .select-field::after{right:8px;transform:translateY(calc(-50% - 2px)) rotate(45deg)}
@supports (appearance:base-select){
.settings-popup .settings-select-row .select-field select{display:flex;align-items:center}
.settings-popup .settings-select-row .select-field:has(select:open)::after{transform:translateY(calc(-50% + 2px)) rotate(225deg)}
.settings-popup .settings-select-row .select-field select::picker(select){padding:2px 0}
.settings-popup .settings-select-row .select-field option:not([hidden]){align-items:center;gap:4px;min-height:24px;padding:3px 8px;white-space:nowrap;overflow-wrap:normal}
}
.cache-settings{border-top:1px solid var(--border);margin-top:6px;padding-top:6px;min-width:200px}
.cache-summary,.cache-hint,.cache-note{font-size:11px;color:var(--text-secondary);line-height:1.6}
.cache-hint{margin:4px 0 6px;white-space:normal}
.cache-note{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.cache-status{display:inline-flex;align-items:center;gap:8px;min-width:0;max-width:100%;flex:1 1 180px}
.cache-status .mini-btn{flex:0 0 auto}
.exc-chips{display:inline-flex;gap:4px;flex-wrap:wrap;align-items:center}
.exc-chip{display:inline-flex;align-items:center;gap:3px;padding:2px 6px;font-size:11px;background:#fef2f2;border:1px solid #fecaca;color:#991b1b;border-radius:2px;white-space:nowrap}
.exc-chip .exc-x{cursor:pointer;font-weight:700;color:#dc2626;opacity:.7}
.exc-chip .exc-x:hover{opacity:1}
.server-status{font-weight:700}
.server-status.ok{color:var(--success)}
.server-status.fail{color:var(--danger)}
#resultsArea>.card{margin-bottom:0}
.table-container{background:var(--card-bg);border:1px solid var(--border);border-radius:2px;overflow:auto;overscroll-behavior:contain;max-height:calc(100dvh - 340px)}
table{width:100%;min-width:760px;border-collapse:collapse;font-size:12px}
thead{position:sticky;top:0;z-index:1}
th{background:var(--table-header);padding:4px 12px 7px;text-align:left;font-weight:600;font-size:11px;line-height:18px;color:var(--text-secondary);text-transform:uppercase;letter-spacing:.5px;border-bottom:2px solid var(--border);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;cursor:pointer;user-select:none;transition:all 0.15s ease}
th:hover{color:var(--text)}
th.sorted{color:var(--accent)}
td{padding:7px 12px;border-bottom:1px solid var(--border);max-width:320px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:11.5px;line-height:18px}
tbody tr.vs-stripe{background:var(--table-stripe)}
tbody tr:not(.vs-spacer):hover{background:#e8f0fe}
tbody tr.vs-last td{border-bottom:none}
tr.vs-spacer,tr.vs-spacer td{padding:0;border:0;line-height:0;font-size:0}
#resultsTable.scrolling tbody tr:hover{background:transparent}
#resultsTable.scrolling tbody tr.vs-stripe:hover{background:var(--table-stripe)}
td.cell-copied{background:#dcfce7;box-shadow:inset 0 0 0 1px #86efac}
td a{color:var(--accent);text-decoration:none;transition:all 0.15s ease}
td a:hover{text-decoration:underline}
td.mono{font-family:"SF Mono","Fira Code",Consolas,Monaco,monospace;font-size:11px}
th.src-cell{padding-inline:8px}
td.src-cell{padding:7px 8px;text-overflow:clip}
.src-badge{display:inline-block;width:48px;text-align:center;padding:0;border-radius:4px;font-size:10.5px;font-weight:600;line-height:17px;vertical-align:baseline}
.src-badge.fofa{background:#eaeefd;color:#4f5fd6;border:1px solid #bcc7f5}
.src-badge.hunter{background:#e9f4ea;color:#2f7d3a;border:1px solid #b5dcb9}
.src-badge.both{background:#f1eafd;color:#7c4ddb;border:1px solid #cdb8f5}
.overlay{display:none;position:fixed;top:0;left:0;right:0;bottom:0;background:rgba(15,36,64,.85);z-index:1000;justify-content:center;align-items:center}
.overlay.show{display:flex}
.overlay-content{background:var(--card-bg);border:1px solid var(--border);border-radius:2px;padding:32px 40px;min-width:420px;max-width:520px}
.overlay-content h3{font-size:15px;font-weight:700;margin-bottom:20px;color:var(--primary)}
.icon-modal-input{width:100%;padding:8px 12px;font-size:13px;font-family:"SF Mono","Fira Code",Consolas,Monaco,monospace;border:1px solid var(--border);border-radius:2px;background:#fafbfc;color:var(--text);outline:none;margin-bottom:12px;transition:all 0.15s ease}
.icon-modal-input:focus{border-color:var(--accent);background:#fff}
.icon-modal-error{display:none;background:#fef2f2;border:1px solid #fecaca;color:var(--danger);border-radius:2px;padding:8px 10px;font-size:12px;margin-bottom:12px;text-align:left;word-break:break-all}
.progress-track{height:8px;background:var(--border);overflow:hidden;margin-bottom:12px;border-radius:1px}
.progress-fill{height:100%;width:0;background:linear-gradient(90deg,var(--accent) 30%,#63b3ed 50%,var(--accent) 70%);background-size:200% 100%;transition:width .3s;animation:shimmer 2s ease-in-out infinite}
@keyframes shimmer{0%{background-position:200% center}100%{background-position:-200% center}}
.export-panel{display:none;background:var(--card-bg);border:1px solid var(--border);border-left:3px solid var(--accent);border-radius:2px;margin-bottom:16px;overflow:hidden}
.export-panel.show{display:block}
.export-panel-head{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:12px 14px;background:var(--table-header);border-bottom:1px solid var(--border)}
.export-panel-title{font-size:13px;font-weight:700;color:var(--primary)}
.export-panel-state{font-size:12px;font-weight:700;color:var(--accent);white-space:nowrap}
.export-panel-body{padding:14px}
.export-meta{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin:12px 0}
.export-meta-item{border:1px solid var(--border);background:#fafbfc;border-radius:2px;padding:8px 10px}
.export-meta-label{display:block;font-size:11px;color:var(--text-secondary);margin-bottom:2px}
.export-meta-value{display:block;font-size:13px;font-weight:700;color:var(--text);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.export-panel-msg{font-size:12px;color:var(--text-secondary);line-height:1.6}
.export-panel-actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px}
.query-feedback{font-size:12px;line-height:1.6;margin:0 0 12px;color:var(--text-secondary);overflow-wrap:anywhere}
.query-feedback.error{color:var(--danger)}
.query-loading{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:10px 14px;border-radius:2px;font-size:12px;margin-bottom:12px;background:#eff6ff;border:1px solid #bfdbfe;color:var(--primary-light)}
.query-loading[hidden]{display:none}
.query-loading .mini-btn{flex:0 0 auto}
.config-alert{display:none;background:#fff7ed;border:1px solid #fed7aa;border-left:3px solid var(--warning);border-radius:2px;padding:12px 14px;margin-bottom:16px;font-size:12px;color:#7c2d12}
.config-alert.show{display:block}
.config-alert strong{display:block;color:#9a3412;font-size:13px;margin-bottom:6px}
.config-alert ul{margin:6px 0;padding-left:20px}
.config-alert details{margin:8px 0}
.config-alert summary{cursor:pointer}
.config-alert code{display:block;background:#ffedd5;border:1px solid #fed7aa;color:#7c2d12;padding:6px 8px;margin-top:8px;overflow:auto;font-family:"SF Mono","Fira Code",Consolas,Monaco,monospace;font-size:11px}
.config-alert pre{background:#fffaf0;border:1px solid #fed7aa;margin-top:8px;padding:8px;overflow:auto;font-family:"SF Mono","Fira Code",Consolas,Monaco,monospace;font-size:11px;line-height:1.5;white-space:pre-wrap}
.empty-state{text-align:center;padding:40px 20px;color:var(--text-secondary);font-size:13px}
@media (max-width: 760px){
.header{align-items:flex-start;flex-direction:column;padding:10px 14px;gap:6px}
.header .brand{width:100%;justify-content:space-between}
.header .account{justify-content:flex-start;text-align:left;gap:6px 10px}
.container{padding:12px}
.mode-tabs{margin-bottom:12px}
.mode-tab{flex:1 1 0;min-width:0;text-align:center;padding:9px 12px}
.card{padding:12px;margin-bottom:12px}
.search-row{flex-direction:column;align-items:stretch}
.search-row .btn{width:100%}
.field-row{display:block}
.field-row>label{display:block;line-height:18px;margin-bottom:4px}
.field-panel{max-height:min(300px,calc(100dvh - 220px))}
#instantOptions{position:relative}
.settings-wrap{position:static}
.settings-popup{left:auto;right:0}
.history-item{align-items:flex-start;flex-direction:column}
.history-actions{margin-left:0}
.stats-bar{align-items:stretch;flex-direction:column;gap:8px}
.stats-metrics{gap:10px 18px}
.stats-actions{justify-content:flex-start}
.preview-status{width:100%;max-width:none}
.export-meta{grid-template-columns:repeat(2,minmax(0,1fr))}
td{max-width:240px}
.overlay-content{width:calc(100vw - 24px);min-width:0;max-width:none;padding:24px}
}
@media (max-width: 420px){
.container{padding:8px}
.mode-tab{font-size:12px;padding:8px 6px}
.chip{max-width:100%}
.chip-label{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.batch-textarea{min-height:120px}
.history-dropdown{max-height:calc(100dvh - 170px)}
.mini-btn{flex:1;text-align:center}
.stats-actions{width:100%}
.empty-state{padding:28px 14px}
}
@media (max-height: 620px){
.container{padding-top:10px;padding-bottom:10px}
.card{padding:12px;margin-bottom:10px}
.mode-tabs{margin-bottom:10px}
.batch-textarea{min-height:96px}
}
</style>
</head>
<body>
<div class="header">
<div class="brand"><a class="logo" href="__GITHUB_URL__" target="_blank" rel="noopener">FOFATOTO</a><span class="version-badge">v__APP_VERSION__</span><a class="update-badge" id="updateBadge" target="_blank" rel="noopener"></a></div>
<div class="account" id="accountInfo">
<details class="account-picker" id="accountPicker" hidden>
<summary>
<span class="account-avatar" aria-hidden="true">
<svg viewBox="0 0 24 24" width="18" height="18" fill="currentColor"><circle cx="12" cy="7" r="4"/><path d="M4 22v-2a8 8 0 0 1 16 0v2z"/></svg>
<img id="accountAvatar" alt="" referrerpolicy="no-referrer" hidden onerror="this.hidden=true">
</span>
<span class="account-name" id="accountName">选择账号</span>
<span class="account-chevron" aria-hidden="true"></span>
</summary>
<div class="account-popup">
<div class="account-service-tabs" role="group" aria-label="账号服务">
<button type="button" class="account-service-tab" id="fofaAccountTab" aria-controls="fofaAccounts" aria-pressed="true" onclick="showAccountPane(&quot;fofa&quot;)">FOFA</button>
<button type="button" class="account-service-tab" id="hunterAccountTab" aria-controls="hunterAccounts" aria-pressed="false" onclick="showAccountPane(&quot;hunter&quot;)">Hunter</button>
</div>
<div class="account-sections">
<section class="account-section" id="fofaAccounts" hidden>
<h2 class="account-section-title">FOFA</h2>
<div class="select-field"><select id="fofaAccountSelect" aria-label="选择 FOFA 账号"><button type="button"><selectedcontent></selectedcontent></button></select></div>
<div class="account-detail" id="accountDetail" hidden>
<dl class="account-facts" id="accountFacts"></dl>
<div class="account-detail-message" id="accountDetailMessage" role="status" hidden></div>
<div class="account-detail-error" id="accountDetailError" hidden></div>
</div>
</section>
<section class="account-section" id="hunterAccounts" hidden>
<h2 class="account-section-title">Hunter</h2>
<div class="select-field"><select id="hunterAccountSelect" aria-label="选择 Hunter 账号"><button type="button"><selectedcontent></selectedcontent></button></select></div>
<div class="account-detail" id="hunterAccountDetail" hidden>
<dl class="account-facts" id="hunterAccountFacts"></dl>
<div class="account-detail-message" id="hunterAccountDetailMessage" role="status" hidden></div>
<div class="account-detail-error" id="hunterAccountDetailError" hidden></div>
</div>
</section>
</div>
<div class="account-popup-actions">
<button type="button" class="mini-btn" id="accountDetailsToggle" onclick="toggleAccountPopupDetails()" hidden>查看详情</button>
<button type="button" class="mini-btn" onclick="accountSession.reload(false,true)">重新读取账号配置</button>
</div>
</div>
</details>
<span class="account-status" id="accountStatus" aria-live="polite">加载中...</span>
</div>
</div>
<div class="container">
<div class="mode-tabs">
<button class="mode-tab active" data-mode="instant">即时预览</button>
<button class="mode-tab" data-mode="export">深度导出</button>
<button class="mode-tab" data-mode="batch">批量模式</button>
</div>
<div class="config-alert" id="configAlert">
<strong id="configAlertTitle">没有可用的 FOFA 账号</strong>
<div id="configAlertText"></div>
<ul id="configIssues" hidden></ul>
<code id="configPath"></code>
<details><summary id="configExampleTitle">查看配置示例</summary><pre id="configTemplate"></pre></details>
<button type="button" class="mini-btn" onclick="accountSession.reload(false,true)">重新读取配置</button>
</div>
<div class="card search-card">
<div class="search-row">
<div class="search-input-wrap">
<textarea id="queryInput" placeholder="FOFA 查询语法，如 domain=baidu.com" autofocus autocomplete="off" spellcheck="false" rows="1"></textarea>
<div class="history-dropdown" id="historyDropdown"></div>
</div>
<button class="btn btn-primary" id="searchBtn" onclick="executeSearch()">搜索</button>
</div>
<div class="query-feedback" id="queryFeedback" role="status" aria-live="polite" hidden></div>
<div class="field-row">
<label>字段</label>
<div class="field-picker">
<div class="field-control" id="fieldControl"></div>
<div class="field-panel" id="fieldPanel">
<div class="fp-search-wrap"><input type="text" class="fp-search" id="fpSearch" placeholder="搜索字段..." spellcheck="false" autocomplete="off"></div>
<div class="fp-body" id="fpBody"></div>
</div>
</div>
</div>
<div class="options-row" id="instantOptions">
<div class="instant-selectors">
<label class="option-control">来源<span class="select-field">
<select id="instantProvider" aria-label="查询来源" onchange="setInstantProvider(this.value)">
<button type="button"><selectedcontent></selectedcontent></button>
<option value="fofa">FOFA</option><option value="hunter">Hunter</option><option value="aggregate">聚合</option>
</select></span></label>
<label class="option-control" data-fofa-preview>数量<span class="select-field">
<select id="instantSize">
<button type="button"><selectedcontent></selectedcontent></button>
__FOFA_PREVIEW_OPTIONS__
</select></span></label>
<label class="option-control" id="hunterPreviewSize" hidden>数量<span class="select-field">
<select id="instantHunterSize">
<button type="button"><selectedcontent></selectedcontent></button>
__HUNTER_PREVIEW_OPTIONS__
</select></span></label>
<label class="option-control" id="aggregatePreviewSize" hidden>每源数量<span class="select-field">
<select id="instantAggregateSize">
<button type="button"><selectedcontent></selectedcontent></button>
__AGGREGATE_PREVIEW_OPTIONS__
</select></span></label>
</div>
<div class="instant-selectors">
<label class="option-control">语法<span class="select-field">
<select id="instantSyntax" aria-label="输入语法" onchange="setInstantSyntax(this.value)">
<button type="button"><selectedcontent></selectedcontent></button>
<option value="">随来源</option><option value="fofa">FOFA</option><option value="hunter">Hunter</option>
</select></span></label>
<button type="button" class="mini-btn" id="convertQueryBtn" onclick="convertPreviewQuery()" title="将输入转换为当前来源的原生语法" hidden>转换语法</button>
</div>
<div class="instant-actions">
<button class="mini-btn" data-icon-extract onclick="openIconModal()">Icon 提取</button>
<div class="settings-wrap"><button class="mini-btn" onclick="toggleSettings(event)">设置</button><div class="settings-popup" id="settingsPopup"><label><input type="checkbox" id="fitToWindow" checked onchange="previewTable.setFit(this.checked)"> 适应窗口宽度</label><label data-fofa-preview><input type="checkbox" id="instantFull"> 全部数据</label><label class="settings-select-row" data-hunter-preview hidden><span>Hunter 时间范围</span><span class="select-field"><select id="instantHunterTimeRange" aria-label="Hunter 时间范围"><button type="button"><selectedcontent></selectedcontent></button>__HUNTER_TIME_RANGE_OPTIONS__</select></span></label><label data-pick-query><input type="checkbox" id="instantAutoQuery"> 选取查询后自动搜索</label><label><input type="checkbox" id="showHistory" checked onchange="toggleShowHistory(this)"> 显示历史记录</label><div class="cache-settings"><label><input type="checkbox" id="previewCacheEnabled" checked onchange="previewCache.toggle(this.checked)"> 缓存预览结果</label><div class="cache-summary" id="previewCacheSummary">正在读取缓存...</div><div class="cache-summary" id="previewCacheStats">缓存命中 0 次，命中率 0%</div><div class="cache-hint">24 小时过期；单条最多 5 MiB，总计最多 50 MiB。深度、批量导出不缓存。</div><button type="button" class="mini-btn" onclick="previewCache.clear()">清空查询缓存</button></div>
<button type="button" class="mini-btn" id="logoutBtn" style="display:none;margin-top:6px" onclick="logoutWebAuth()">退出登录</button></div></div>
</div>
<span class="cache-status" hidden><span class="cache-note" id="previewCacheSource"></span><button class="mini-btn" id="refreshPreviewBtn" style="display:none" onclick="executeSearch(true)" title="跳过缓存，重新查询会使用当前账号的额度">重新查询</button></span>
<span class="exc-chips" id="exclusionChips"></span>
</div>
<div class="options-row" id="exportOptions" style="display:none">
<label class="option-control">数量上限<input class="option-limit" type="number" id="exportMaxSize" value="0" min="0" step="1"><span class="option-limit-hint">0 表示不限制</span></label>
<label class="option-control"><input type="checkbox" id="exportFull">全部数据</label>
</div>
<div id="batchOptions" style="display:none">
<div class="options-row">
<label class="option-control">占位符<input type="text" id="batchPlaceholder" value="{}"></label>
<label class="option-control">每目标上限<input class="option-limit" type="number" id="batchMaxSize" value="0" min="0" step="1"><span class="option-limit-hint">0 表示不限制</span></label>
</div>
<textarea class="batch-textarea" id="batchTargets" placeholder="在此粘贴目标，每行一个..."></textarea>
</div>
</div>
<div class="export-panel" id="exportPanel">
<div class="export-panel-head">
<div class="export-panel-title" id="exportPanelTitle">深度导出</div>
<div class="export-panel-state" id="exportPanelState">等待中</div>
</div>
<div class="export-panel-body">
<div class="progress-track"><div class="progress-fill" id="exportPanelFill"></div></div>
<div class="export-panel-msg" id="exportPanelMessage">准备开始导出...</div>
<div class="export-meta" id="exportPanelMeta"></div>
<div class="export-panel-actions" id="exportPanelActions"></div>
</div>
</div>
<div id="resultsArea" style="display:none">
<div class="card" style="padding:0;overflow:hidden">
<div class="stats-bar" id="statsBar" style="border:none;margin:0"></div>
<div class="aggregate-errors" id="aggregateErrors" role="status" aria-live="polite" hidden></div>
<div class="table-container" style="border:none"><div class="empty-state" id="emptyState" style="display:none"></div><table id="resultsTable"><thead></thead><tbody></tbody></table></div>
</div>
</div>
<div class="query-loading" id="queryLoading" role="status" aria-live="polite" hidden><span id="queryLoadingText"></span><button type="button" class="mini-btn" id="cancelPreviewBtn" onclick="cancelInstantSearch()" hidden>停止查询</button></div>
</div>
<div class="overlay" id="cancelOverlay">
<div class="overlay-content" style="text-align:center">
<h3>确认取消</h3>
<p style="font-size:13px;color:var(--text-secondary);margin:0 0 24px;line-height:1.7">已查询到的数据是否保留？<br>保留后可继续下载 CSV / JSON / TXT 文件。</p>
<div style="display:flex;gap:8px;justify-content:center">
<button class="btn btn-primary" onclick="confirmCancel(1)">保存并取消</button>
<button class="btn btn-danger" onclick="confirmCancel(0)">直接取消</button>
<button class="btn btn-secondary" onclick="hideCancelConfirm()">返回</button>
</div>
</div>
</div>
<div class="overlay" id="iconOverlay">
<div class="overlay-content" style="text-align:center">
<h3 id="iconModalTitle">提取 Icon Hash</h3>
<input type="text" class="icon-modal-input" id="iconTargetInput" placeholder="网站地址，如 https://example.com" spellcheck="false" autocomplete="off">
<div class="icon-modal-error" id="iconModalError"></div>
<div style="display:flex;gap:8px;justify-content:center">
<button class="btn btn-primary" id="iconExtractBtn" onclick="submitIconExtract()">提取并填入</button>
<button class="btn btn-secondary" onclick="closeIconModal()">取消</button>
</div>
</div>
</div>
<script>
var fieldCategories=__FIELD_CATEGORIES_JSON__;
var selectedFields=__DEFAULT_FIELDS_JSON__;
var searchForms={
  fofa:{categories:fieldCategories,fields:selectedFields,draft:"",inputSyntax:"",sizeInputId:"instantSize"},
  hunter:{categories:__HUNTER_FIELD_CATEGORIES_JSON__,fields:__HUNTER_DEFAULT_FIELDS_JSON__,draft:"",inputSyntax:"",sizeInputId:"instantHunterSize"},
  aggregate:{categories:__AGGREGATE_FIELD_CATEGORIES_JSON__,fields:__AGGREGATE_DEFAULT_FIELDS_JSON__,inputSyntax:"",sizeInputId:"instantAggregateSize"}
};
var WEB_RULES=__WEB_RULES_JSON__;
var QUERY_FIELDS=__WEB_QUERY_FIELDS_JSON__;
var QUERY_BOOL_FIELDS=new Set(QUERY_FIELDS.booleans);
var COUNTRY_ZH_TO_CODE=__COUNTRY_ZH_TO_CODE_JSON__;
var REGION_ZH_TO_EN=__REGION_ZH_TO_EN_JSON__;
var CITY_ZH_TO_EN=__CITY_ZH_TO_EN_JSON__;
function createIconPairs(rules){
  var pairs=new Map(),storageKey="fofa_icon_pairs";
  var hashPattern=new RegExp("^(?:"+rules.hashPattern+")$");
  var md5Pattern=new RegExp("^(?:"+rules.md5Pattern+")$");
  function add(hash,md5,refresh){
    var fh=String(hash||"").trim(),hm=String(md5||"").trim().toLowerCase();
    if(!hashPattern.test(fh)||!md5Pattern.test(hm))return false;
    if(refresh)pairs.delete(fh);
    pairs.set(fh,hm);
    return true;
  }
  function trim(){
    while(pairs.size>rules.limit)pairs.delete(pairs.keys().next().value);
  }
  try{
    var raw=JSON.parse(localStorage.getItem(storageKey)||"[]");
    if(Array.isArray(raw))raw.forEach(function(item){
      if(Array.isArray(item)&&item.length===2)add(item[0],item[1],false);
    });
    trim();
  }catch(e){}
  function remember(hash,md5){
    if(!add(hash,md5,true))return;
    trim();
    try{localStorage.setItem(storageKey,JSON.stringify(Array.from(pairs)))}catch(e){}
  }
  function active(query){
    if(!pairs.size||!query)return null;
    var lower=query.toLowerCase(),out=null;
    pairs.forEach(function(md5,hash){
      if(query.includes(hash)||lower.includes(md5)){
        if(!out)out={};
        out[hash]=md5;
      }
    });
    return out;
  }
  return {remember,active};
}
var iconPairs=createIconPairs(WEB_RULES.iconPairs);
var instantProvider="fofa",searchFormProvider="fofa",queryEditorSyntax="fofa";
var currentMode="instant",historyActiveIndex=-1,historyVisibleItems=[];
var activeExport=null,downloadTaskId=null;
// 配置复核可能晚于清表，待确认响应与已展示的表格分开管理。
var previewRequest={id:0,pending:null,controller:null,usesHunter:false,multiPageHunter:false,dispatched:false};
function invalidatePreviewRequest(keepPending=false){
  previewRequest.id++;
  if(previewRequest.controller){previewRequest.controller.abort();previewRequest.controller=null}
  previewRequest.usesHunter=false;
  previewRequest.multiPageHunter=false;
  previewRequest.dispatched=false;
  if(!keepPending)previewRequest.pending=null;
}
function cancelInstantSearch(){
  var hadHunter=previewRequest.usesHunter&&previewRequest.dispatched;
  var hadMultiPage=hadHunter&&previewRequest.multiPageHunter;
  invalidatePreviewRequest();
  showMessage("feedback",hadMultiPage?"已取消查询，已停止后续分页拉取":"已取消查询");
  if(hadHunter&&accountSession.hunter.scope)accountSession.loadInfo(accountSession.hunter);
}
function createPreviewState(data=null,cached=false){
  // 排序只修改行引用的副本，原始响应仍可用于缓存和重绘统计。
  var rows=data?.results?.slice()||[];
  return {
    data:data,cached:cached,rows:rows,view:rows,
    columns:data?.columns?.length?data.columns:Object.keys(rows[0]||{}),
    excluded:[],sourceFilter:null,sortColumn:null,sortAsc:true
  };
}
var preview=createPreviewState();
function normalizeCacheQuery(query,syntax){
  var text=String(query||"").trim();
  if(!text)return "";
  var parts=[],i=0,n=text.length,needsCond=true,depth=0;
  var fofaBools=syntax==="fofa"?new Set(["is_ipv6","is_domain","cert.is_expired","cert.is_valid","cert.is_equal","cert.is_match","is_cloud","is_fraud","is_honeypot"]):null;
  var hunterBools=syntax==="hunter"?new Set(["is_ipv6","is_domain","cert.is_expired","cert.is_trust","is_web","icp.is_exception","has_cname","has_mx","web.is_vul"]):null;
  while(i<n){
    while(i<n&&/\s/.test(text[i]))i++;
    if(i>=n)break;
    if(needsCond){
      if(text[i]==="("){parts.push("(");depth++;i++;continue}
      var fm=text.slice(i).match(/^([A-Za-z_][A-Za-z0-9_.-]*)\s*(!==|==|!=|=)\s*/);
      if(!fm)return text;
      var field=fm[1].toLowerCase(),op=fm[2];
      i+=fm[0].length;
      if(i>=n)return text;
      var val="";
      if(text[i]==='"'){
        var start=i,closed=false;
        i++;
        while(i<n){
          if(text[i]==="\\"){if(i+1>=n||(text[i+1]!=='"'&&text[i+1]!=="\\"))return text;i+=2;continue}
          if(text[i]==='"'){closed=true;i++;break}
          if(text.charCodeAt(i)<32)return text;
          i++;
        }
        if(!closed)return text;
        try{val=JSON.parse(text.slice(start,i))}catch(_){return text}
      }else{
        var bm=text.slice(i).match(/^[\w./:@%+\p{L}\p{N}\p{M}-]+/u);
        if(!bm)return text;
        val=bm[0];i+=val.length;
      }
      var literal;
      if(fofaBools&&fofaBools.has(field)&&op==="="&&/^(?:true|false)$/i.test(val)){
        literal=val.toLowerCase();
      }else if(hunterBools&&hunterBools.has(field)&&op==="="&&/^(?:true|false)$/i.test(val)){
        literal=JSON.stringify(val.toLowerCase());
      }else{
        literal=JSON.stringify(val);
      }
      parts.push(field+op+literal);
      needsCond=false;
    }else{
      if(text[i]===")"){if(depth<=0)return text;depth--;parts.push(")");i++;continue}
      var logic=text.slice(i,i+2);
      if(logic!=="&&"&&logic!=="||")return text;
      parts.push(" "+logic+" ");
      i+=2;needsCond=true;
    }
  }
  if(needsCond||depth!==0)return text;
  return parts.join("");
}
async function convertQueryForCache(query,source,target,matchedPairs){
  var payload={query:query,source:source,target:target};
  if(matchedPairs)payload.icon_pairs=matchedPairs;
  try{
    var resp=await fetch("/api/query/convert",{
      method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)
    });
    var res=await resp.json();
    return res&&res.success&&res.data&&typeof res.data.query==="string"?res.data.query:"";
  }catch(_){return ""}
}
async function resolvePreviewCacheKey(provider,scope,params,requestId){
  if(!scope)return "";
  var syntax=params.syntax||(provider==="aggregate"?"fofa":provider);
  if(provider!=="aggregate"){
    var targetQuery=params.query;
    if(syntax!==provider){
      var converted=await convertQueryForCache(params.query,syntax,provider,params.icon_pairs);
      if(requestId!==previewRequest.id)return "";
      if(!converted)return previewCacheKey(scope,params);
      targetQuery=converted;
    }
    return previewCacheKey(scope,{
      query:normalizeCacheQuery(targetQuery,provider),
      fields:params.fields,size:params.size,full:params.full,
      hunter_time_range:params.hunter_time_range
    });
  }
  var other=syntax==="fofa"?"hunter":"fofa";
  var convertedOther=await convertQueryForCache(params.query,syntax,other,params.icon_pairs);
  if(requestId!==previewRequest.id)return "";
  if(!convertedOther)return previewCacheKey(scope,params);
  var fofaQuery=syntax==="fofa"?params.query:convertedOther;
  var hunterQuery=syntax==="hunter"?params.query:convertedOther;
  return previewCacheKey(scope,{
    canonicalQueries:[normalizeCacheQuery(fofaQuery,"fofa"),normalizeCacheQuery(hunterQuery,"hunter")],
    fields:params.fields,size:params.size,full:params.full,
    hunter_time_range:params.hunter_time_range
  });
}
function previewCacheKey(scope,params){
  if(!scope)return "";
  var hunterRange=params.hunter_time_range&&params.hunter_time_range!==WEB_RULES.hunterTimeRangeDefault?params.hunter_time_range:"";
  if(Array.isArray(params.canonicalQueries)){
    if(hunterRange)return JSON.stringify([5,scope,params.canonicalQueries,params.fields,params.size,params.full,hunterRange]);
    return JSON.stringify([4,scope,params.canonicalQueries,params.fields,params.size,params.full]);
  }
  var pairList=params.icon_pairs?Object.entries(params.icon_pairs).sort():null;
  if(hunterRange)return JSON.stringify([6,scope,params.query,params.fields,params.size,params.full,hunterRange,params.syntax||"",pairList]);
  var ver=pairList?3:(params.syntax?2:1);
  var key=[ver,scope,params.query,params.fields,params.size,params.full];
  if(params.syntax)key.push(params.syntax);
  if(pairList)key.push(pairList);
  return JSON.stringify(key);
}
function canCachePreview(data,fofaValidated){
  if(!data||data.partial||!Array.isArray(data.results))return false;
  function complete(provider,total,returned){
    // 旧版可能把缺少 size 或 results 的响应缓存成零结果，只跳过无法核实的条目。
    if(provider==="fofa"&&!fofaValidated&&!(total>0&&returned>0))return false;
    return returned>0||total===0;
  }
  if(data.provider!=="aggregate")return complete(data.provider,data.total,data.results.length);
  return ["fofa","hunter"].every(function(provider){
    var source=data.sources?.[provider];
    return source&&!source.error&&complete(provider,source.total,source.returned);
  });
}
function createPreviewCache(){
  var dbPromise=null,enabled=true,generation=0,cleanupTimer=null;
  var totals={hits:0,lookups:0};
  var ttl=24*60*60*1000,maxEntries=50,maxBytes=50*1024*1024,entryBytes=5*1024*1024;

  function active(token){return enabled&&token===generation}
  function loadStats(){
    try{
      var saved=JSON.parse(localStorage.getItem("fofa_preview_cache_stats")||"null");
      if(saved)totals={hits:Number(saved.hits)||0,lookups:Number(saved.lookups)||0};
    }catch(e){}
  }
  function hitRate(){
    return (totals.lookups?Math.round(totals.hits*1000/totals.lookups)/10:0)+"%";
  }
  function showStats(){
    var el=document.getElementById("previewCacheStats");
    if(el)el.textContent="缓存命中 "+totals.hits+" 次，命中率 "+hitRate();
  }
  function noteLookup(hit){
    loadStats();
    totals.lookups++;
    if(hit)totals.hits++;
    try{localStorage.setItem("fofa_preview_cache_stats",JSON.stringify(totals))}catch(e){}
    showStats();
  }
  function open(){
    if(typeof indexedDB==="undefined")return Promise.resolve(null);
    if(!dbPromise)dbPromise=new Promise(function(resolve){
      var request;try{request=indexedDB.open("fofatoto_preview_cache",1)}catch(e){resolve(null);return}
      request.onupgradeneeded=function(){var store=request.result.createObjectStore("queries",{keyPath:"key"});store.createIndex("by_lru",["last_used","bytes","expires_at"])};
      request.onsuccess=function(){var db=request.result;db.onversionchange=function(){db.close();dbPromise=null};resolve(db)};
      request.onerror=function(){resolve(null)};
    });
    return dbPromise;
  }
  function transaction(action){
    return open().then(function(db){
      if(!db)return null;
      return new Promise(function(resolve,reject){
        var tx=db.transaction("queries","readwrite"),result=null;
        tx.oncomplete=function(){resolve(result)};
        tx.onabort=tx.onerror=function(){reject(tx.error)};
        action(tx.objectStore("queries"),function(value){result=value});
      });
    }).catch(function(){return null});
  }
  function planEviction(entries,now,incoming){
    var remove=[],keep=[];
    entries.forEach(function(entry){if(entry.expires_at<=now||(incoming&&entry.key===incoming.key))remove.push(entry.key);else keep.push(entry)});
    if(incoming)keep.push({key:incoming.key,last_used:incoming.last_used,bytes:incoming.bytes,expires_at:incoming.expires_at});
    keep.sort(function(a,b){return a.last_used-b.last_used});
    var bytes=keep.reduce(function(sum,entry){return sum+entry.bytes},0);
    while(keep.length>maxEntries||bytes>maxBytes){var old=keep.shift();bytes-=old.bytes;remove.push(old.key)}
    return {remove:remove,count:keep.length,bytes:bytes,stored:!!incoming&&keep.some(function(entry){return entry.key===incoming.key})};
  }
  function prune(store,incoming,finish,token){
    var entries=[],cursor=store.index("by_lru").openKeyCursor();
    cursor.onsuccess=function(){
      var item=cursor.result;
      if(item){entries.push({key:item.primaryKey,last_used:item.key[0],bytes:item.key[1],expires_at:item.key[2]});item.continue();return}
      if(incoming&&!active(token)){finish({skipped:true});return}
      var plan=planEviction(entries,Date.now(),incoming);
      plan.remove.forEach(function(key){store.delete(key)});
      if(incoming&&plan.stored)store.put(incoming);
      finish(plan);
    };
  }
  function showSummary(stats){
    var el=document.getElementById("previewCacheSummary");
    if(el)el.textContent=stats?("缓存 "+stats.count+" 条 · 数据 "+(stats.bytes/1024/1024).toFixed(1)+" / 50 MiB"):"浏览器缓存不可用";
  }
  function clean(){return transaction(function(store,finish){prune(store,null,finish)}).then(showSummary)}
  function read(key){
    if(!enabled||!key)return Promise.resolve(null);
    return transaction(function(store,finish){
      var request=store.get(key);
      request.onsuccess=function(){
        var entry=request.result;
        if(!entry)return;
        if(entry.expires_at<=Date.now()){store.delete(key);return}
        entry.last_used=Date.now();store.put(entry);finish(entry);
      };
    }).then(async function(entry){
      if(!entry)return null;
      var data=JSON.parse(await entry.body.text());
      return canCachePreview(data,entry.fofaValidated)?{data:data,created_at:entry.created_at}:null;
    }).catch(function(){return null});
  }
  function remove(key){return transaction(function(store,finish){store.delete(key);finish(true)})}
  function write(key,data,token){
    if(!key||!active(token)||!canCachePreview(data,true))return Promise.resolve("disabled");
    var body;try{body=new Blob([JSON.stringify(data)],{type:"application/json"})}catch(e){return Promise.resolve("unavailable")}
    var bytes=body.size+new Blob([key]).size;
    if(bytes>entryBytes)return remove(key).then(function(){return "too_large"});
    var now=Date.now(),entry={key:key,body:body,bytes:bytes,created_at:now,last_used:now,expires_at:now+ttl,fofaValidated:true};
    return transaction(function(store,finish){
      if(!active(token)){finish({skipped:true});return}
      prune(store,entry,finish,token);
    }).then(function(stats){
      if(!active(token)||stats?.skipped)return "disabled";
      showSummary(stats);
      return stats&&stats.stored?"stored":"unavailable";
    });
  }
  function toggle(checked){
    enabled=checked;generation++;
    if(!enabled)setPreviewCacheSource("");
    try{localStorage.setItem("fofa_preview_cache_enabled",enabled?"1":"0")}catch(e){}
  }
  function clear(){
    generation++;
    return transaction(function(store,finish){
      store.clear();finish({count:0,bytes:0});
    }).then(function(stats){
      if(stats)setPreviewCacheSource("");
      showSummary(stats);
    });
  }
  function refresh(){
    loadStats();showStats();return clean();
  }
  function init(){
    try{enabled=localStorage.getItem("fofa_preview_cache_enabled")!=="0"}catch(e){}
    var el=document.getElementById("previewCacheEnabled");if(el)el.checked=enabled;
    refresh();
    if(cleanupTimer===null)cleanupTimer=setInterval(clean,60000);
  }
  return {
    init,refresh,clear,toggle,active,read,write,remove,noteLookup,hitRate,
    get enabled(){return enabled},
    get generation(){return generation}
  };
}
var previewCache=createPreviewCache();
function setPreviewCacheSource(text,cacheHit){
  var el=document.getElementById("previewCacheSource"),btn=document.getElementById("refreshPreviewBtn");
  var msg=text||"";
  el.textContent=msg;
  if(msg)el.title=msg;else el.removeAttribute("title");
  el.parentElement.hidden=!msg;
  btn.style.display=cacheHit?"":"none";
  fitResultsHeight();
}
function initFieldSelector(){renderChips();renderFieldPanel();var ctrl=document.getElementById("fieldControl");var trig=document.createElement("div");trig.className="field-trigger";trig.id="fieldTrigger";trig.textContent="+";trig.addEventListener("click",function(e){e.stopPropagation();toggleFieldPanel()});ctrl.appendChild(trig);document.getElementById("fpSearch").addEventListener("input",filterFields);var fieldRowDown=false;document.addEventListener("mousedown",function(e){fieldRowDown=!!(e.target.closest&&e.target.closest(".field-row"))},true);document.addEventListener("click",function(){var p=document.getElementById("fieldPanel");if(p.classList.contains("open")&&!fieldRowDown)p.classList.remove("open")});document.addEventListener("keydown",function(e){if(e.key==="Escape")document.getElementById("fieldPanel").classList.remove("open")})}
var dragField=null,dragFromPanel=false;
function clearChipDropClasses(){document.querySelectorAll("#fieldControl .chip").forEach(function(el){el.classList.remove("drop-before","drop-after")})}
function unsupportedDragFieldMessage(field){
  if(field==="updated_at"||field==="lastupdatetime"||field==="country_name"||field==="latitude"||field==="longitude"||field==="version"||field==="is_risk_protocol"){
    return "字段 "+field+" 不支持直接作为查询条件";
  }
  if(searchFormProvider==="aggregate"){
    if(field==="company")return "字段 company 仅 Hunter 支持（icp.name），聚合查询不支持跨平台拖入";
    if(field==="component")return "字段 component 两平台指纹命名不同，聚合查询不支持直接拖入";
    return "字段 "+field+" 暂不支持跨平台拖入查询";
  }
  return "字段 "+field+" 在当前"+(queryEditorSyntax==="hunter"?" Hunter ":" FOFA ")+"语法下暂不支持拖入查询";
}
function boolFieldLiteral(fieldName){
  return (queryEditorSyntax==="fofa"||fieldName==="is_web"||fieldName==="icp.is_exception")?"=true":'="true"';
}
function fieldDragTooltip(field,fromPanel){
  var qf=mapQueryField(field),prefix=fromPanel?"点击切换显示，":"可拖动排序，";
  if(qf)return prefix+"拖入输入框拼接 "+qf+(QUERY_BOOL_FIELDS.has(qf)?boolFieldLiteral(qf):'=""');
  return fromPanel?"点击切换显示（"+unsupportedDragFieldMessage(field)+"）":"可拖动排序（"+unsupportedDragFieldMessage(field)+"）";
}
function updateFieldDragTooltips(){
  document.querySelectorAll("#fieldControl .chip").forEach(function(el){el.title=fieldDragTooltip(el.dataset.field,false)});
  document.querySelectorAll("#fpBody .fp-field").forEach(function(el){el.title=fieldDragTooltip(el.dataset.field,true)});
}
function bindFieldDragSource(el,field,fromPanel){
  el.draggable=true;
  el.title=fieldDragTooltip(field,fromPanel);
  el.addEventListener("dragstart",function(e){
    dragField=field;
    dragFromPanel=fromPanel;
    el.classList.add("dragging");
    e.dataTransfer.effectAllowed="copyMove";
    try{e.dataTransfer.setData("text/plain",mapQueryField(field)||field)}catch(_){}
  });
  el.addEventListener("dragend",function(){
    dragField=null;
    dragFromPanel=false;
    el.classList.remove("dragging");
    clearChipDropClasses();
    var input=document.getElementById("queryInput");
    if(input)input.classList.remove("drop-target");
  });
}
function renderChips(){var c=document.getElementById("fieldControl");c.querySelectorAll(".chip").forEach(function(el){el.remove()});var trig=document.getElementById("fieldTrigger");selectedFields.forEach(function(f){var ch=document.createElement("span");ch.className="chip";ch.dataset.field=f;ch.innerHTML='<span class="chip-label">'+escHtml(f)+'</span><span class="chip-remove">&times;</span>';ch.querySelector(".chip-remove").addEventListener("click",function(e){e.stopPropagation();removeField(f)});bindFieldDragSource(ch,f,false);ch.addEventListener("dragover",function(e){if(dragField===null||dragFromPanel||dragField===f)return;e.preventDefault();e.dataTransfer.dropEffect="move";var r=ch.getBoundingClientRect();clearChipDropClasses();ch.classList.add((e.clientX-r.left)<r.width/2?"drop-before":"drop-after")});ch.addEventListener("dragleave",function(){ch.classList.remove("drop-before","drop-after")});ch.addEventListener("drop",function(e){if(dragField===null||dragFromPanel||dragField===f)return;e.preventDefault();e.stopPropagation();var r=ch.getBoundingClientRect(),before=(e.clientX-r.left)<r.width/2;var from=selectedFields.indexOf(dragField);if(from<0)return;selectedFields.splice(from,1);var to=selectedFields.indexOf(f);if(!before)to++;selectedFields.splice(to,0,dragField);dragField=null;dragFromPanel=false;clearChipDropClasses();renderChips()});c.insertBefore(ch,trig)})}
function renderFieldPanel(){var body=document.getElementById("fpBody");body.innerHTML="";fieldCategories.forEach(function(cat){var div=document.createElement("div");div.className="fp-category";var hdr=document.createElement("div");hdr.className="fp-cat-name";hdr.textContent=cat.name;div.appendChild(hdr);var fd=document.createElement("div");fd.className="fp-cat-fields";cat.fields.forEach(function(f){var btn=document.createElement("span");btn.setAttribute("role","button");btn.tabIndex=0;btn.className="fp-field"+(selectedFields.indexOf(f)>-1?" selected":"");btn.dataset.field=f;btn.textContent=f;btn.addEventListener("click",function(){toggleField(f)});btn.addEventListener("keydown",function(e){if(e.key==="Enter"||e.key===" "){e.preventDefault();toggleField(f)}});bindFieldDragSource(btn,f,true);fd.appendChild(btn)});div.appendChild(fd);body.appendChild(div)})}
function toggleFieldPanel(){var p=document.getElementById("fieldPanel");p.classList.toggle("open");if(p.classList.contains("open")){document.getElementById("fpSearch").value="";filterFields();document.getElementById("fpSearch").focus()}}
function toggleField(f){var i=selectedFields.indexOf(f);if(i>-1)selectedFields.splice(i,1);else selectedFields.push(f);renderChips();renderFieldPanel()}
function removeField(f){var i=selectedFields.indexOf(f);if(i>-1){selectedFields.splice(i,1);renderChips();renderFieldPanel()}}
function filterFields(){var q=document.getElementById("fpSearch").value.trim().toLowerCase();var total=0;document.querySelectorAll("#fpBody .fp-category").forEach(function(cat){var v=0;cat.querySelectorAll(".fp-field").forEach(function(b){var m=!q||b.dataset.field.indexOf(q)>-1;b.classList.toggle("hidden",!m);if(m){v++;total++}});cat.style.display=v>0?"":"none"});var old=document.getElementById("fpEmpty");if(total===0&&q){if(!old){var el=document.createElement("div");el.id="fpEmpty";el.className="fp-empty";el.textContent="无匹配字段";document.getElementById("fpBody").appendChild(el)}}else if(old)old.remove()}
function getSelectedFields(){return selectedFields.join(",")}
document.addEventListener("DOMContentLoaded",function(){
  checkUpdate();initFieldSelector();previewCache.init();accountSession.init();
  setupModeTabs();setupSearchShortcut();setupQueryDropTarget();setupTableCopy();
  var sh=document.getElementById("showHistory");if(sh)sh.checked=getShowHistory();
  updateLayout();
  window.addEventListener("resize",function(){
    autoResizeQueryInput();updateLayout();previewTable.resize();
  });
});
function setupModeTabs(){document.querySelectorAll(".mode-tab").forEach(function(t){t.addEventListener("click",function(){switchMode(this.dataset.mode)})})}
function modeButtonText(){return currentMode==="instant"?"搜索":(currentMode==="export"?"导出":"批量查询")}
function refreshModeButton(){var btn=document.getElementById("searchBtn");btn.textContent=modeButtonText();btn.className="btn btn-primary"}
function searchProvider(){return currentMode==="instant"?instantProvider:"fofa"}
function inputQuerySyntax(){
  if(currentMode!=="instant")return "fofa";
  return searchForms[instantProvider].inputSyntax||(instantProvider==="aggregate"?"fofa":instantProvider);
}
function canInsertNativeIcon(){return searchFormProvider==="aggregate"||searchFormProvider===queryEditorSyntax}
function canPickQuery(){return searchFormProvider==="aggregate"||searchFormProvider===queryEditorSyntax}
function mapQueryField(field,forPick=false){
  if(forPick&&QUERY_FIELDS.pick?.[searchFormProvider]?.[field]){
    return QUERY_FIELDS.pick[searchFormProvider][field][queryEditorSyntax]||"";
  }
  return QUERY_FIELDS[searchFormProvider][field]?.[queryEditorSyntax]||"";
}
function syncSearchForm(keepInput=false){
  var provider=searchProvider(),syntax=inputQuerySyntax(),aggregate=provider==="aggregate";
  var providerChanged=provider!==searchFormProvider,syntaxChanged=syntax!==queryEditorSyntax;
  var syntaxPicker=document.getElementById("instantSyntax");
  syntaxPicker.options[0].hidden=syntaxPicker.options[0].disabled=instantProvider==="aggregate";
  syntaxPicker.value=searchForms[instantProvider].inputSyntax;
  var convertBtn=document.getElementById("convertQueryBtn");
  if(aggregate){
    var targetLabel=syntax==="fofa"?"Hunter":"FOFA";
    convertBtn.hidden=false;
    convertBtn.textContent="转为 "+targetLabel;
    convertBtn.title="预览并转换为 "+targetLabel+" 语法（不消耗额度）";
  }else{
    convertBtn.hidden=syntax===provider;
    convertBtn.textContent="转换语法";
    convertBtn.title="将输入转换为当前来源的原生语法";
  }
  if(providerChanged){
    var form=searchForms[provider],usingFofa=provider==="fofa",usesHunter=provider==="hunter"||aggregate;
    searchFormProvider=provider;
    fieldCategories=form.categories;
    selectedFields=form.fields;
    document.querySelectorAll("[data-fofa-preview]").forEach(function(el){el.hidden=!usingFofa});
    document.querySelectorAll("[data-hunter-preview]").forEach(function(el){el.hidden=!usesHunter});
    document.getElementById("hunterPreviewSize").hidden=provider!=="hunter";
    document.getElementById("aggregatePreviewSize").hidden=!aggregate;
    document.getElementById("fieldPanel").classList.remove("open");
    renderChips();
    renderFieldPanel();
  }
  if(syntaxChanged){
    var input=document.getElementById("queryInput");
    searchForms[queryEditorSyntax].draft=input.value;
    queryEditorSyntax=syntax;
    if(!keepInput)input.value=searchForms[syntax].draft;
    input.placeholder=syntax==="hunter"?'Hunter 查询语法，如 domain.suffix="example.com"':"FOFA 查询语法，如 domain=baidu.com";
  }
  var allowIcon=canInsertNativeIcon(),allowPick=canPickQuery();
  document.querySelectorAll("[data-icon-extract]").forEach(function(el){el.hidden=!allowIcon});
  document.querySelectorAll("[data-pick-query]").forEach(function(el){el.hidden=!allowPick});
  if(providerChanged||syntaxChanged){
    updateFieldDragTooltips();
    closeHistorySuggestions();
    autoResizeQueryInput();
  }
}
function setInstantProvider(provider){
  if(provider===instantProvider)return;
  if(provider==="aggregate"&&!searchForms.aggregate.inputSyntax)searchForms.aggregate.inputSyntax=queryEditorSyntax;
  instantProvider=provider;
  document.getElementById("instantProvider").value=provider;
  invalidatePreviewRequest();
  clearResults();
  if(currentMode==="instant")clearMessage();
  syncSearchForm();
}
function setInstantSyntax(syntax){
  if(instantProvider==="aggregate"&&!syntax)syntax=queryEditorSyntax;
  var previous=inputQuerySyntax();
  searchForms[instantProvider].inputSyntax=syntax;
  if(inputQuerySyntax()!==previous){
    invalidatePreviewRequest();
    clearResults();
    clearMessage();
  }
  syncSearchForm(true);
}
async function convertPreviewQuery(){
  var input=document.getElementById("queryInput"),query=input.value,source=queryEditorSyntax,aggregate=instantProvider==="aggregate";
  var target=aggregate?(source==="fofa"?"hunter":"fofa"):instantProvider;
  if(currentMode!=="instant"||source===target)return;
  if(!query.trim()){showMessage("error","请先输入查询语句");return}
  var requestId=previewRequest.id,payload={query:query,source:source,target:target,allow_empty:true};
  var pairs=iconPairs.active(query);
  if(pairs)payload.icon_pairs=pairs;
  function stillEditing(){
    return currentMode==="instant"&&requestId===previewRequest.id&&input.value===query;
  }
  try{
    var response=await fetch("/api/query/convert",{
      method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)
    });
    var result=await response.json();
    if(!stillEditing())return;
    if(!result.success){showMessage("error",formatApiError(result,"语法转换失败"));return}
    clearMessage();
    setInstantSyntax(aggregate?target:"");
    input.value=result.data.query;
    input.focus();
    var emptyAt=input.value.indexOf('=""');
    if(emptyAt>-1)input.setSelectionRange(emptyAt+2,emptyAt+2);
    closeHistorySuggestions();
    autoResizeQueryInput();
  }catch(e){if(stillEditing())showMessage("error","语法转换失败，"+e.message)}
}
function switchMode(mode){
  if(activeExport&&currentMode!==mode){showMessage("error","已有导出任务正在运行，请先取消或等待完成");return}
  if(currentMode==="instant"&&mode!=="instant")invalidatePreviewRequest();
  currentMode=mode;
  document.querySelectorAll(".mode-tab").forEach(function(t){t.classList.toggle("active",t.dataset.mode===mode)});
  document.getElementById("instantOptions").style.display=mode==="instant"?"":"none";
  document.getElementById("exportOptions").style.display=mode==="export"?"":"none";
  document.getElementById("batchOptions").style.display=mode==="batch"?"":"none";
  if(!document.getElementById("searchBtn").disabled)refreshModeButton();
  syncSearchForm();
  clearMessage();
  if(mode==="instant"&&preview.view.length)previewTable.resize();
}
function syncModeContent(){var results=document.getElementById("resultsArea"),panel=document.getElementById("exportPanel");if(results)results.style.display=currentMode==="instant"&&preview.data?"block":"none";if(panel)panel.style.display=(currentMode==="export"||currentMode==="batch")&&panel.classList.contains("show")?"":"none"}
function autoResizeQueryInput(){var el=document.getElementById("queryInput");if(!el)return;el.style.height="auto";var h=el.scrollHeight;var maxH=el===document.activeElement?Math.floor(window.innerHeight-160):200;el.style.height=Math.max(34,Math.min(h,maxH))+"px";var dd=document.getElementById("historyDropdown");if(dd&&dd.classList.contains("show")){dd.style.top=el.getBoundingClientRect().height+4+"px";fitHistoryDropdown()}updateLayout()}
function setupSearchShortcut(){var input=document.getElementById("queryInput");input.addEventListener("focus",function(){renderHistorySuggestions(true);autoResizeQueryInput()});input.addEventListener("input",function(){renderHistorySuggestions(false);autoResizeQueryInput()});input.addEventListener("blur",function(){input.style.height="calc(1.5em + 18px)";var dd=document.getElementById("historyDropdown");if(dd)dd.style.top="";updateLayout()});input.addEventListener("keydown",function(e){var dd=document.getElementById("historyDropdown"),open=dd&&dd.classList.contains("show");if(e.key==="ArrowDown"){e.preventDefault();if(!open)renderHistorySuggestions(true);moveHistorySelection(1)}else if(e.key==="ArrowUp"){e.preventDefault();if(!open)renderHistorySuggestions(true);moveHistorySelection(-1)}else if(e.key==="Escape"){closeHistorySuggestions()}else if(e.key==="Enter"&&!e.shiftKey){e.preventDefault();if(open&&historyActiveIndex>-1&&pickActiveHistory()){return}closeHistorySuggestions();executeSearch()}})}
function hasTopLevelOr(query){
  var depth=0,inQuote=false;
  for(var i=0;i<query.length;i++){
    var ch=query[i];
    if(inQuote){
      if(ch==="\\"){i++;continue}
      if(ch==='"')inQuote=false;
      continue;
    }
    if(ch==='"'){inQuote=true;continue}
    if(ch==="(")depth++;
    else if(ch===")"&&depth>0)depth--;
    else if(depth===0&&query.slice(i,i+2)==="||")return true;
  }
  return false;
}
function dropFieldToQuery(fieldName){
  var input=document.getElementById("queryInput"),base=input.value.replace(/\s+$/,"");
  var isBool=QUERY_BOOL_FIELDS.has(fieldName);
  var frag=fieldName+(isBool?boolFieldLiteral(fieldName):'=""');
  var sep="";
  if(base){
    if(/\($/.test(base))sep="";
    else if(/(&&|\|\|)\s*$/.test(base))sep=" ";
    else{
      var lastFieldMatch=base.match(/([A-Za-z_][A-Za-z0-9_.-]*)\s*(?:!==|==|!=|=)\s*(?:"(?:\\.|[^"\\])*"|[^\s()]+)\s*$/);
      var sameField=lastFieldMatch&&lastFieldMatch[1].toLowerCase()===fieldName.toLowerCase();
      var hasAnd=/&&/.test(base),hasOr=/\|\|/.test(base);
      sep=(sameField&&!hasAnd)||(hasOr&&!hasAnd)?" || ":" && ";
    }
  }
  if(sep===" && "&&hasTopLevelOr(base))base="("+base+")";
  input.value=base+sep+frag;
  var endPos=frag.endsWith('"')?input.value.length-1:input.value.length;
  var startPos=isBool?(endPos-4):endPos;
  clearMessage();
  input.focus();
  closeHistorySuggestions();
  input.setSelectionRange(startPos,endPos);
  autoResizeQueryInput();
}
function setupQueryDropTarget(){
  var input=document.getElementById("queryInput");
  input.addEventListener("dragover",function(e){
    if(dragField===null)return;
    e.preventDefault();
    if(mapQueryField(dragField)){
      e.dataTransfer.dropEffect="copy";
      input.classList.add("drop-target");
    }else{
      e.dataTransfer.dropEffect="none";
      input.classList.remove("drop-target");
    }
  });
  input.addEventListener("dragleave",function(){input.classList.remove("drop-target")});
  input.addEventListener("drop",function(e){
    if(dragField===null)return;
    e.preventDefault();
    e.stopPropagation();
    input.classList.remove("drop-target");
    var field=dragField;
    dragField=null;
    dragFromPanel=false;
    clearChipDropClasses();
    var qf=mapQueryField(field);
    if(qf){
      document.getElementById("fieldPanel").classList.remove("open");
      dropFieldToQuery(qf);
    }else{
      showMessage("error",unsupportedDragFieldMessage(field));
    }
  });
}
function showConfigNotice(d){
  var issues=d.config_issues||[],list=document.getElementById("configIssues");
  document.getElementById("configAlertTitle").textContent=(d.accounts||[]).length?"请检查账号配置":"没有可用账号";
  document.getElementById("configAlertText").textContent=issues.length?"修改下方文件，保存后点击「重新读取配置」。":"请参照示例填写账号和 API Key，保存后点击「重新读取配置」。";
  list.replaceChildren(...issues.map(function(message){var item=document.createElement("li");item.textContent=message;return item}));
  list.hidden=!issues.length;
  document.getElementById("configPath").textContent=d.config_path||"";
  document.getElementById("configExampleTitle").textContent="查看 "+d.config_format+" 配置示例";
  document.getElementById("configTemplate").textContent=d.config_template||"";
  document.getElementById("configAlert").classList.add("show");
}
function hideConfigNotice(){document.getElementById("configAlert").classList.remove("show")}
function formatApiError(data,fallback){var msg=(data&&data.error)||fallback||"请求失败";if(data&&data.data&&data.data.configured===false&&data.data.config_path){msg+="。配置文件（"+data.data.config_format+"）"+data.data.config_path}return msg}
function accountValueText(value){var text=value==null?"":String(value).trim();return text===""||text==="-1"||text.toUpperCase()==="N/A"?"—":text}
function accountAmountText(value){return typeof value==="number"&&value>=0?value.toLocaleString("zh-CN"):accountValueText(value)}
function renderAccountOptions(state){
  var section=document.getElementById(state.provider+"Accounts"),select=state.view.select;
  var accounts=state.accounts,id=state.scope?state.id:"";
  var labels=accounts.map(function(account){
    if(state===accountSession.fofa&&!account.use_profile_name)return account.name;
    return accountSession.profileName(account.cache_scope)||account.name;
  });
  var counts=new Map(),displayName="";
  var usedLabels=new Set(labels);
  labels.forEach(function(text){counts.set(text,(counts.get(text)||0)+1)});
  section.hidden=!accounts.length;
  state.view.detail.hidden=!id;
  var options=Array.from(select.options).slice(1);
  if(!select.options.length||options.length!==accounts.length||options.some(function(option,i){return option.value!==accounts[i].id})){
    var empty=new Option("请选择 "+state.label+" 账号","");
    empty.disabled=true;empty.hidden=true;
    options=accounts.map(function(account){return new Option("",account.id)});
    var children=[empty,...options],trigger=select.firstElementChild;
    if(trigger&&trigger.tagName==="BUTTON")children.unshift(trigger);
    select.replaceChildren(...children);
  }
  options.forEach(function(option,i){
    var text=labels[i];
    if((accounts[i].use_profile_name||state.provider==="hunter")&&counts.get(text)>1){
      var base=text,number=i+1;
      do{
        text=base+"（"+number+"）";
        number++;
      }while(usedLabels.has(text));
      usedLabels.add(text);
    }
    if(option.textContent!==text)option.textContent=text;
    if(option.value===id)displayName=text;
  });
  if(select.value!==id)select.value=id;
  select.title=displayName;
  state.displayName=displayName;
  var content=select.querySelector("selectedcontent"),text=select.selectedOptions[0]?.textContent||"";
  if(content&&content.textContent!==text)content.textContent=text;
}
function renderFofaAvatar(d){
  var avatar=document.getElementById("accountAvatar"),url=String(d.avatar||"").trim();
  if(url&&avatar.getAttribute("src")!==url){
    avatar.hidden=false;
    avatar.src=url;
  }else if(!url){
    avatar.hidden=true;
    avatar.removeAttribute("src");
  }
}
function createAccountFact(label,value,wide=false,tone=""){
  var item=document.createElement("div"),term=document.createElement("dt"),description=document.createElement("dd");
  item.className=wide?"account-fact account-fact-wide":"account-fact";
  term.textContent=label;
  description.textContent=accountAmountText(value);
  description.title=description.textContent;
  if(tone)description.className="server-status "+tone;
  item.append(term,description);
  return item;
}
function fofaVipText(d){
  return d.isvip==null||d.isvip===""?"":(d.isvip?("VIP "+(d.vip_level||"")).trim():"未激活");
}
function renderAccountFacts(state,d,username){
  var facts=[];
  if(username!=="—"&&username!==state.view.select.title){
    facts.push([state===accountSession.fofa?"接口用户名":"账号名称",username,true]);
  }
  facts.push(["服务地址",d.service_url,true],["服务器",d.server_ok?"正常":"异常",false,d.server_ok?"ok":"fail"]);
  if(state!==accountSession.fofa){
    facts.push(["账号类型",d.hunter_account_type],["剩余权益积分",d.rest_equity_point]);
    if("rest_free_point" in d||"day_free_point" in d){
      facts.push(["今日免费积分",accountValueText(d.rest_free_point)+" / "+accountValueText(d.day_free_point)]);
    }
    if(d.hunter_account_type==="企业账号"||d.hunter_account_type==="企业子账号"){
      facts.push(["订单开始时间",d.hunter_order_start],["订单结束时间",d.hunter_order_end]);
    }else if(d.hunter_account_type==="个人账号"){
      var charge=typeof d.hunter_is_charge==="boolean"?(d.hunter_is_charge?"是":"否"):"—";
      facts.push(["手机号",d.hunter_phone],["充值用户",charge]);
    }
  }else{
    if(d.relay){
      facts.push(["Key 状态",d.isvip?"有效":"无效"],["剩余查询",d.remain_api_query]);
      if(d.today_remaining!=null)facts.push(["今日剩余",d.today_remaining]);
    }else{
      var vip=fofaVipText(d);
      if(d.official&&vip)facts.push(["会员状态",vip]);
      facts.push(["剩余查询次数",d.remain_api_query],["剩余查询数量",d.remain_api_data]);
    }
    facts.push(["过期时间",d.expiration]);
  }
  state.view.facts.replaceChildren(...facts.map(function(fact){return createAccountFact(...fact)}));
}
function accountQuotaHtml(d,dual){
  var fields=[["remain_api_query","剩余查询次数"]];
  if(!dual)fields.push(["remain_api_data","剩余查询数量"]);
  return fields.map(function(item){return item[1]+": <strong>"+escHtml(accountValueText(d[item[0]]))+"</strong>"}).join(" | ");
}
function accountStatusHtml(d,dual){
  var serverText=d.server_ok?"正常":"异常",serverClass=d.server_ok?"ok":"fail";
  var serverStatus='服务器: <span class="server-status '+serverClass+'">'+serverText+'</span>';
  var relayBadge=d.official?"":'<span class="vip-badge relay">中转站</span> ';
  var expiration=dual?"":" | 过期: "+escHtml(accountValueText(d.expiration));
  if(d.relay){
    var valid=d.isvip?"有效":"无效",badge=d.isvip?"active":"inactive";
    var total=dual?"":' 剩余查询: <strong>'+escHtml(accountValueText(d.remain_api_query))+'</strong>';
    var today=d.today_remaining==null?"":' | 今日剩余: <strong>'+escHtml(accountValueText(d.today_remaining))+'</strong>';
    return relayBadge+'<span class="vip-badge '+badge+'">'+valid+'</span>'+total+today+expiration;
  }
  var vipClass=d.isvip?"active":"inactive",vipText=fofaVipText(d);
  var vipBadge=d.official&&vipText?'<span class="vip-badge '+vipClass+'">'+escHtml(vipText)+'</span> ':"";
  return relayBadge+vipBadge+serverStatus+' | '+accountQuotaHtml(d,dual)+expiration;
}
function primaryHeaderAccount(){return accountSession.fofa.accounts.length?accountSession.fofa:(accountSession.hunter.accounts.length?accountSession.hunter:accountSession.fofa)}
function dualAccountSelected(){return !!(accountSession.fofa.scope&&accountSession.hunter.scope)}
function renderAccountHeader(){
  var primary=primaryHeaderAccount(),label=document.getElementById("accountName");
  label.textContent=primary.displayName||"选择账号";
  label.title=primary.displayName||"";
  var status=document.getElementById("accountStatus");
  status.hidden=false;
  if(!primary.scope){
    var message=accountSession.config.accounts.length?missingAccountMessage(primary):"没有可用账号";
    if(status.textContent!==message)status.textContent=message;
    return;
  }
  var info=primary.info,html;
  if(primary===accountSession.hunter){
    if(info&&info.server_ok!==null){
      var serverText=info.server_ok?"正常":"异常",serverClass=info.server_ok?"ok":"fail";
      html='服务器: <span class="server-status '+serverClass+'">'+serverText+'</span> | <span>Hunter 权益积分: <strong>'+escHtml(accountAmountText(info.rest_equity_point))+'</strong></span>';
      if("rest_free_point" in info||"day_free_point" in info){
        html+=' | <span>今日免费积分: <strong>'+escHtml(accountValueText(info.rest_free_point)+" / "+accountValueText(info.day_free_point))+'</strong></span>';
      }
    }else html=info?.error?"账户信息不可用":"加载账号信息...";
  }else{
    var dual=dualAccountSelected();
    html=info&&info.server_ok!==null?accountStatusHtml(info,dual):
      info?.error?"账户信息不可用":"加载账号信息...";
    if(dual){
      html+=' | <span>Hunter 权益积分: <strong>'+escHtml(accountAmountText(accountSession.hunter.info?.rest_equity_point))+'</strong></span>';
    }
  }
  if(status.innerHTML!==html)status.innerHTML=html;
}
function makeAccountSelection(provider,label){
  return {provider:provider,label:label,id:"",scope:"",displayName:"",accounts:[],storageKey:"fofatoto_web_account_id_"+provider,
    view:null,info:null,infoRequestId:0,lastRefresh:0,repoll:null};
}
function accountUrl(path,id=accountSession.fofa.id){return id?path+(path.includes("?")?"&":"?")+"account_id="+encodeURIComponent(id):path}
function missingAccountMessage(state){
  return state.accounts.length?"所选 "+state.label+" 账号不可用，请重新选择":"请先配置 "+state.label+" 账号";
}
// 每个标签页独立维护选择、配置版本和刷新计时，资料按凭据范围复用。
function createAccountSession(){
  var ACCOUNT_CONFIG_INTERVAL=5000,ACCOUNT_REFRESH_INTERVAL=180000;
  var accountRefreshTimer=null,accountConfig=null,legacyAccountId="";
  var accountSelections={fofa:makeAccountSelection("fofa","FOFA"),hunter:makeAccountSelection("hunter","Hunter")};
  var fofaAccount=accountSelections.fofa,hunterAccount=accountSelections.hunter;
  var popup={provider:"fofa",details:false};
  var accountProfileNames=new Map(),accountProfileRetryAt=new Map(),accountProfileLoading=false;
  function rememberAccountUsername(d){
    var username=typeof d.username==="string"?accountValueText(d.username):"—";
    if(username==="-")username="—";
    if((d.account_use_profile_name||d.provider==="hunter")&&d.server_ok===true){
      if(username!=="—"){
        accountProfileNames.set(d.cache_scope,username);
        accountProfileRetryAt.delete(d.cache_scope);
      }else{
        accountProfileNames.delete(d.cache_scope);
        accountProfileRetryAt.set(d.cache_scope,Date.now()+ACCOUNT_REFRESH_INTERVAL);
      }
    }
    return username;
  }
  async function loadAccountProfileNames(){
    if(accountProfileLoading||document.hidden||!accountConfig)return;
    accountProfileLoading=true;
    try{
      for(var account of accountConfig.accounts){
        if(document.hidden||!accountConfig)break;
        var id=account.id,scope=account.cache_scope,state=accountSelections[account.provider];
        if(!account.use_profile_name&&(state===fofaAccount||!document.getElementById("accountPicker").open))continue;
        if(accountProfileNames.has(scope)||(id===state.id&&accountInfoVisible(state)))continue;
        if(Date.now()<(accountProfileRetryAt.get(scope)||0))continue;
        accountProfileRetryAt.set(scope,Date.now()+ACCOUNT_REFRESH_INTERVAL);
        try{
          var result=await(await fetch(accountUrl("/api/info",id))).json(),d=result.data;
          if(!result.success||!d||d.account_id!==id||d.cache_scope!==scope||accountProfileNames.has(scope))continue;
          if(!state.accounts.some(function(a){return a.id===id&&a.cache_scope===scope}))continue;
          if(d.server_ok===true){
            rememberAccountUsername(d);
            renderAccountOptions(state);
            renderAccountHeader();
            updateLayout();
          }else if(d.pending_refresh){
            accountProfileRetryAt.set(scope,Date.now()+ACCOUNT_CONFIG_INTERVAL);
          }
        }catch(e){}
      }
    }finally{accountProfileLoading=false}
  }
  function rememberAccount(state,id){
    state.id=id;
    try{sessionStorage.setItem(state.storageKey,id)}catch(e){}
  }
  function showAccountDetailMessage(state,message){
    state.view.message.textContent=message;
    state.view.message.hidden=!message;
    state.view.facts.hidden=!!message;
  }
  function resetAccountProfile(state){
    state.infoRequestId++;state.lastRefresh=0;state.info=null;
    clearTimeout(state.repoll);state.repoll=null;
    state.view.facts.replaceChildren();
    showAccountDetailMessage(state,"");
    state.view.error.hidden=true;
    if(state===fofaAccount)renderFofaAvatar({});
  }
  function refreshAccountSelection(state){
    var account=state.accounts.find(function(entry){return entry.id===state.id});
    var scope=account?account.cache_scope:"";
    var changed=scope!==state.scope;
    if(changed){
      state.scope=scope;
      resetAccountProfile(state);
    }
    renderAccountOptions(state);
    return changed;
  }
  function clearAccountPreview(configChanged){
    invalidatePreviewRequest(configChanged);
    var pending=!document.getElementById("queryLoading").hidden||!!previewRequest.pending;
    clearResults();
    if(currentMode!=="instant")return;
    if(configChanged&&pending)showMessage("error","账号配置已更新，请重新查询");
    else clearMessage();
  }
  function accountInfoVisible(state){
    return state===primaryHeaderAccount()||dualAccountSelected()||document.getElementById("accountPicker").open;
  }
  function refreshAccountInfo(state){
    if(state.scope&&accountInfoVisible(state)&&Date.now()-state.lastRefresh>=ACCOUNT_REFRESH_INTERVAL){
      if(!state.lastRefresh){
        showAccountDetailMessage(state,"加载账号信息...");
      }
      return loadAccountInfo(state);
    }
  }
  function currentConfigInstance(){return accountConfig&&accountConfig.config_instance}
  function syncAccountConfig(d,requestInstance){
    if(!d||!Array.isArray(d.accounts)||!Number.isSafeInteger(d.config_revision))return false;
    // 各接口返回的是同一配置快照中的账号列表。只接受更新的快照，保留各服务的选择。
    if(accountConfig){
      var current=currentConfigInstance();
      // 版本只在同一服务实例内有序。跨越实例切换的在途响应交给新请求确认。
      if(d.config_instance!==current&&requestInstance!==current)return false;
      if(d.config_instance===current&&d.config_revision<=accountConfig.config_revision)return true;
    }
    var hadAccounts=!!accountConfig?.accounts.length,previewChanged=false;
    accountConfig=d;
    for(var state of Object.values(accountSelections)){
      state.accounts=d.accounts.filter(function(account){return account.provider===state.provider});
    }
    for(var state of Object.values(accountSelections)){
      if(!state.id&&state.accounts.length){
        var initial=state.accounts.find(function(account){return account.id===legacyAccountId})
          ||state.accounts.find(function(account){return account.id===d.default_account_id})||state.accounts[0];
        rememberAccount(state,initial.id);
      }
      if(refreshAccountSelection(state)&&(state.provider===instantProvider||instantProvider==="aggregate"))previewChanged=true;
    }
    if(previewChanged)clearAccountPreview(true);
    if(!hadAccounts&&instantProvider==="fofa"&&!fofaAccount.accounts.length&&hunterAccount.accounts.length)setInstantProvider("hunter");
    var picker=document.getElementById("accountPicker");
    picker.hidden=!d.accounts.length;
    if(picker.hidden)picker.open=false;
    if((d.config_issues||[]).length||!d.accounts.length)showConfigNotice(d);else hideConfigNotice();
    toggleLogoutItem(!!d.web_auth_enabled);
    renderAccountHeader();
    var refreshes=Object.values(accountSelections).map(refreshAccountInfo).filter(Boolean);
    if(refreshes.length)Promise.allSettled(refreshes).then(loadAccountProfileNames);
    else loadAccountProfileNames();
    updateLayout();
    return true;
  }
  function chooseAccount(state,id){
    if(id!==state.id&&state.accounts.some(function(account){return account.id===id})){
      rememberAccount(state,id);
      state.scope="";
      refreshAccountSelection(state);
      if(state.provider===instantProvider||instantProvider==="aggregate")clearAccountPreview(false);
      renderAccountHeader();
      refreshAccountInfo(state);
      updateLayout();
    }
  }
  function setupAccountPicker(){
    try{
      var previousName=sessionStorage.getItem("fofatoto_web_account_name");
      legacyAccountId=sessionStorage.getItem("fofatoto_web_account_id")||(previousName?"name:"+previousName:"");
    }catch(e){}
    for(const state of Object.values(accountSelections)){
      const prefix=state===fofaAccount?"account":"hunterAccount";
      state.view={
        detail:document.getElementById(prefix+"Detail"),
        select:document.getElementById(state.provider+"AccountSelect"),
        facts:document.getElementById(prefix+"Facts"),
        message:document.getElementById(prefix+"DetailMessage"),
        error:document.getElementById(prefix+"DetailError")
      };
      state.view.select.addEventListener("change",function(){chooseAccount(state,state.view.select.value)});
      try{state.id=sessionStorage.getItem(state.storageKey)||""}catch(e){}
    }
    var picker=document.getElementById("accountPicker");
    picker.addEventListener("toggle",function(){if(picker.open){positionAccountPopup();reloadAccountConfig(true)}});
    picker.addEventListener("keydown",function(e){
      if(e.key==="Escape"&&picker.open){picker.open=false;picker.querySelector("summary").focus()}
    });
    reloadAccountConfig();
    startAccountRefresh();
    document.addEventListener("visibilitychange",onVisibilityChange);
  }
  async function reloadAccountConfig(silent,force=false){
    try{await readAccountConfig(force)}catch(e){if(!silent)showMessage("error",e.message)}
  }
  async function loadAccountInfo(state=fofaAccount){
    if(!state.id||!state.scope)return;
    clearTimeout(state.repoll);state.repoll=null;
    if(!accountInfoVisible(state)){state.lastRefresh=0;return}
    var id=state.id,requestId=++state.infoRequestId,instance=currentConfigInstance();
    var error=state.view.error;
    state.lastRefresh=Date.now();
    try{
      var data=await(await fetch(accountUrl("/api/info",id))).json();
      if(data.success&&!syncAccountConfig(data.data,instance))return;
      if(requestId!==state.infoRequestId)return;
      if(!data.success)throw new Error(formatApiError(data,"账户信息不可用"));
      var d=data.data;
      if(d.provider!==state.provider||d.cache_scope!==state.scope||d.account_id!==state.id)return;
      state.info=d;
      if(d.pending_refresh)state.repoll=setTimeout(function(){loadAccountInfo(state)},2000);
      var username=rememberAccountUsername(d);
      if(state===fofaAccount)renderFofaAvatar(d);
      renderAccountOptions(state);
      if(d.server_ok===null){
        showAccountDetailMessage(state,"加载账号信息...");
      }else{
        renderAccountFacts(state,d,username);
        showAccountDetailMessage(state,"");
      }
      error.textContent=d.error||"";error.title=error.textContent;error.hidden=!d.error;
      renderAccountHeader();
    }catch(e){
      if(requestId===state.infoRequestId){
        state.info={server_ok:null,error:true};
        showAccountDetailMessage(state,"账户信息不可用");
        error.textContent=e.message;error.title=e.message;error.hidden=false;
        renderAccountHeader();
      }
    }finally{
      if(requestId===state.infoRequestId)updateLayout();
    }
  }
  async function readAccountConfig(force=false){
    var pending=previewRequest.pending;
    var url=force?"/api/config?reload=1":"/api/config";
    for(var attempt=0;attempt<2;attempt++){
      var instance=currentConfigInstance();
      var result=await(await fetch(url)).json();
      if(!result.success)throw new Error(formatApiError(result,"无法读取配置"));
      if(syncAccountConfig(result.data,instance)){
        // 只有在收到查询结果后发起的配置请求才能确认这份结果。
        if(pending&&pending===previewRequest.pending)finishPendingPreview(pending);
        return;
      }
    }
    throw new Error("配置已变化，请重新读取账号配置");
  }

  function startAccountRefresh(){
    if(accountRefreshTimer!==null||document.hidden)return;
    accountRefreshTimer=setInterval(function(){reloadAccountConfig(true)},ACCOUNT_CONFIG_INTERVAL);
  }
  function onVisibilityChange(){
    if(document.hidden){
      clearInterval(accountRefreshTimer);
      accountRefreshTimer=null;
    }else{
      reloadAccountConfig(true);
      startAccountRefresh();
    }
  }
  return {
    selections:accountSelections,fofa:fofaAccount,hunter:hunterAccount,popup,
    init:setupAccountPicker,read:readAccountConfig,reload:reloadAccountConfig,
    sync:syncAccountConfig,instance:currentConfigInstance,loadInfo:loadAccountInfo,
    profileName(scope){return accountProfileNames.get(scope)},
    get config(){return accountConfig}
  };
}
var accountSession=createAccountSession();
function executeSearch(forceRefresh){
  var q=document.getElementById("queryInput").value.trim(),provider=searchProvider(),account=accountSession.selections[provider];
  if(!q||document.getElementById("searchBtn").disabled)return;
  if(!accountSession.config||(account&&(!account.id||(!account.scope&&currentMode!=="instant")))){
    showMessage("error",accountSession.config?missingAccountMessage(account):"正在读取账号配置，请稍候");
    accountSession.reload(true);return;
  }
  closeHistorySuggestions();addToHistory(q);
  if(currentMode==="instant")doInstantSearch(q,!!forceRefresh,provider);
  else if(currentMode==="export")doDeepExport(q);
  else doBatchSearch(q);
}
var iconExtractRequestId=0,iconExtractPending=false;
function resetIconExtractBtn(){var btn=document.getElementById("iconExtractBtn");if(btn){btn.disabled=false;btn.textContent="提取并填入"}}
function openIconModal(){iconExtractRequestId++;iconExtractPending=false;resetIconExtractBtn();var ov=document.getElementById("iconOverlay"),inp=document.getElementById("iconTargetInput"),title=document.getElementById("iconModalTitle");if(title)title.textContent=searchFormProvider==="aggregate"?"提取 Icon 指纹（FOFA / Hunter 配对）":(queryEditorSyntax==="hunter"?"提取 Icon MD5（Hunter）":"提取 Icon Hash");document.getElementById("iconModalError").style.display="none";inp.value="";inp.onkeydown=function(e){if(e.key==="Enter"){e.preventDefault();submitIconExtract()}else if(e.key==="Escape"){closeIconModal()}};ov.classList.add("show");setTimeout(function(){inp.focus()},50)}
function closeIconModal(){iconExtractRequestId++;iconExtractPending=false;resetIconExtractBtn();document.getElementById("iconOverlay").classList.remove("show")}
function iconModalError(msg){var el=document.getElementById("iconModalError");el.textContent=msg;el.style.display="block"}
function submitIconExtract(){var btn=document.getElementById("iconExtractBtn");if(iconExtractPending||(btn&&btn.disabled))return;var inp=document.getElementById("iconTargetInput"),target=inp.value.trim(),syntax=queryEditorSyntax;if(!target){iconModalError("请输入网站地址");return}var requestId=++iconExtractRequestId;iconExtractPending=true;btn.disabled=true;btn.textContent="提取中...";fetch("/api/icon",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({target:target})}).then(function(r){return r.json()}).then(function(data){if(requestId!==iconExtractRequestId)return;if(!data.success){iconModalError(formatApiError(data,"icon 提取失败"));return}var info=data.data||{},q="";iconPairs.remember(info.icon_hash,info.icon_md5);if(syntax==="hunter"){var md5=info.icon_md5;if(!md5){iconModalError("请输入网站地址以提取 Hunter 图标 MD5");return}q='web.icon="'+md5+'"'}else{var hash=info.icon_hash;if(!hash){iconModalError("服务器返回数据缺少 icon_hash，请重试");return}q='icon_hash="'+hash+'"'}if(queryEditorSyntax!==syntax||(searchFormProvider!=="aggregate"&&searchFormProvider!==syntax)){searchForms[syntax].draft=q;closeIconModal();return}var qin=document.getElementById("queryInput");qin.value=q;autoResizeQueryInput();closeIconModal();qin.focus()}).catch(function(e){if(requestId!==iconExtractRequestId)return;iconModalError("网络错误: "+e.message)}).finally(function(){if(requestId!==iconExtractRequestId)return;iconExtractPending=false;resetIconExtractBtn()})}
function applyInstantResults(data,fromCache){
  clearMessage();
  preview=createPreviewState(data,fromCache);
  var box=getScrollBox();if(box)box.scrollTop=0;
  renderCurrentView();
}
function formatHunterQuota(source,prefix){
  if(!source||(source.error&&!source.returned))return "";
  var parts=[];
  if(typeof source.consume_quota==="number")parts.push("消耗 "+source.consume_quota.toLocaleString()+" 积分");
  else if(source.consume_quota_text)parts.push(source.consume_quota_text);
  if(source.rest_quota_text){
    parts.push(/^\d+$/.test(source.rest_quota_text)?"剩余积分 "+Number(source.rest_quota_text).toLocaleString():source.rest_quota_text);
  }
  if(!parts.length)return "";
  return (prefix?prefix+" ":"")+parts.join("，");
}
function formatHunterQuotaNote(data){
  if(!data)return "";
  if(data.provider==="aggregate")return formatHunterQuota(data.sources?.hunter,"Hunter");
  if(data.provider==="hunter")return formatHunterQuota(data,"");
  return "";
}
function getHunterTimeRange(){
  var el=document.getElementById("instantHunterTimeRange");
  return (el&&el.value)||WEB_RULES.hunterTimeRangeDefault;
}
function pendingPreviewRequestKey(provider,accounts,params){
  return JSON.stringify([provider,accounts.map(function(account){return [account.id,account.scope]}),params.query,params.size,params.fields,params.full,params.hunter_time_range||"",params.syntax||"",params.icon_pairs||null]);
}
function finishPendingPreview(pending){
  previewRequest.pending=null;
  pending.finished=true;
  var data=pending.result,provider=pending.provider,accounts=pending.accounts,aggregate=provider==="aggregate";
  if(!aggregate&&!previewAccountScope(provider,accounts)){
    showMessage("error",missingAccountMessage(accounts[0]));return;
  }
  if(data.data.provider!==provider||!accounts.every(function(account){return previewSourceForAccount(data.data,account)})){
    showMessage("error","账号配置已更新，请重新查询");return;
  }
  if(data.success)refreshPreviewAccounts(data.data,accounts);
  applyInstantResults(data.data,false);
  var quotaNote=formatHunterQuotaNote(data.data);
  var liveLabel=quotaNote?"实时查询 · "+quotaNote:"实时查询";
  if(!data.success)return;
  if(!canCachePreview(data.data,true)){
    if(data.data.provider!=="aggregate"&&data.data.partial){
      var partialMsg=data.data.partial_error?"部分结果（"+data.data.partial_error+"），未缓存":"部分结果，未缓存";
      setPreviewCacheSource(liveLabel+" · "+partialMsg);
      if(provider==="fofa"&&data.data.partial_error)showMessage("error",data.data.partial_error);
    }else setPreviewCacheSource(liveLabel+" · 未缓存");
    return;
  }
  setPreviewCacheSource(liveLabel);
  var responseScope=previewAccountScope(provider,accounts);
  if(!responseScope||!previewCache.active(pending.generation))return;
  var requestId=previewRequest.id,writeKey=pending.resolvedCacheKey;
  if(data.data.provider==="aggregate"&&data.data.sources?.fofa?.query&&data.data.sources?.hunter?.query){
    writeKey=previewCacheKey(responseScope,{
      canonicalQueries:[
        normalizeCacheQuery(data.data.sources.fofa.query,"fofa"),
        normalizeCacheQuery(data.data.sources.hunter.query,"hunter")
      ],
      fields:pending.params.fields,size:pending.params.size,full:pending.params.full,
      hunter_time_range:pending.params.hunter_time_range
    });
  }else if(!writeKey||responseScope!==pending.scope){
    writeKey=resolvePreviewCacheKey(provider,responseScope,pending.params,requestId);
  }
  Promise.resolve(writeKey).then(function(key){
    if(!key||requestId!==previewRequest.id||!preview.data||previewAccountScope(provider,accounts)!==responseScope)return;
    return previewCache.write(key,data.data,pending.generation);
  }).then(function(status){
    if(status&&previewCache.active(pending.generation)&&requestId===previewRequest.id&&preview.data&&previewAccountScope(provider,accounts)===responseScope){
      setPreviewCacheSource(status==="stored"?liveLabel+" · 已缓存":status==="too_large"?liveLabel+" · 结果超过 5 MiB，未缓存":status==="unavailable"?liveLabel+" · 浏览器缓存不可用":liveLabel);
    }
  });
}
function previewAccountScope(provider,accounts){
  if(provider!=="aggregate")return accounts[0].scope;
  if(accounts.some(function(account){return !account.scope}))return "";
  // 升级聚合缓存版本，刷新字段口径归一化与分源查询语句元数据。
  return JSON.stringify([provider,4,...accounts.map(function(account){return [account.id,account.scope]})]);
}
function previewSourceForAccount(data,account){
  var source=data.provider==="aggregate"?data.sources?.[account.provider]:data;
  return source&&source.account_id===account.id&&source.cache_scope===account.scope?source:null;
}
function refreshPreviewAccounts(data,accounts){
  accounts.forEach(function(account){
    var source=previewSourceForAccount(data,account);
    if(source&&source.cache_scope&&(!source.error||source.returned>0))accountSession.loadInfo(account);
  });
}
async function doInstantSearch(query,forceRefresh,provider){
  var requestId=++previewRequest.id,generation=previewCache.generation;
  if(previewRequest.controller){previewRequest.controller.abort();previewRequest.controller=null}
  var aggregate=provider==="aggregate",usingFofa=provider==="fofa",usesHunter=provider==="hunter"||aggregate;
  var accounts=aggregate?[accountSession.fofa,accountSession.hunter]:[accountSession.selections[provider]];
  var sizeInput=document.getElementById(searchForms[provider].sizeInputId);
  var params={query:query,size:parseInt(sizeInput.value,10),fields:getSelectedFields(),full:usingFofa&&document.getElementById("instantFull").checked};
  if(usesHunter)params.hunter_time_range=getHunterTimeRange();
  if(queryEditorSyntax!==provider)params.syntax=queryEditorSyntax;
  var matchedPairs=iconPairs.active(query);
  if(matchedPairs&&(aggregate||queryEditorSyntax!==provider))params.icon_pairs=matchedPairs;
  var currentScope=previewAccountScope(provider,accounts);
  var requestKey=pendingPreviewRequestKey(provider,accounts,params);
  var pending=previewRequest.pending;
  if(pending&&(forceRefresh||pending.requestKey!==requestKey||pending.scope!==currentScope)){
    pending=previewRequest.pending=null;
  }
  var multiPageHunter=provider!=="fofa"&&params.size>WEB_RULES.hunterPageSize;
  var controller=typeof AbortController==="function"?new AbortController():null;
  previewRequest.controller=controller;
  previewRequest.usesHunter=usesHunter;
  previewRequest.multiPageHunter=multiPageHunter;
  previewRequest.dispatched=false;
  var loadingText=multiPageHunter
    ?"查询中...（Hunter 最多分页拉取 "+Math.ceil(params.size/WEB_RULES.hunterPageSize)+" 页，请稍候）"
    :"查询中...";
  clearResults();showMessage("info",loadingText,true);
  try{
    await accountSession.read();
    if(requestId!==previewRequest.id||pending)return;
    var scope=previewAccountScope(provider,accounts);
    if(!aggregate&&!scope){showMessage("error",missingAccountMessage(accounts[0]));return}
    if(aggregate){
      params.accounts={fofa:accountSession.fofa.id,hunter:accountSession.hunter.id};
      params.account_scopes={fofa:accountSession.fofa.scope,hunter:accountSession.hunter.scope};
    }else params.account_scope=scope;
    var endpoint=aggregate?"/api/search/aggregate":accountUrl("/api/search",accounts[0].id);
    var resolvedCacheKey="";
    if(previewCache.enabled&&scope){
      resolvedCacheKey=await resolvePreviewCacheKey(provider,scope,params,requestId);
      if(requestId!==previewRequest.id)return;
      if(forceRefresh)await previewCache.remove(resolvedCacheKey);
      else{
        var cached=await previewCache.read(resolvedCacheKey);
        if(requestId!==previewRequest.id)return;
        if(cached&&previewCache.active(generation)){
          await accountSession.read();
          if(requestId!==previewRequest.id)return;
          if(previewAccountScope(provider,accounts)!==scope){showMessage("error","账号配置已更新，请重新查询");return}
        }
        if(previewCache.active(generation)){
          previewCache.noteLookup(!!cached);
          if(cached){applyInstantResults(cached.data,true);setPreviewCacheSource("缓存已命中，命中率 "+previewCache.hitRate(),true);return}
        }
      }
    }
    if(requestId!==previewRequest.id)return;
    var instance=accountSession.instance();
    previewRequest.dispatched=true;
    var data=await(await fetch(endpoint,{
      method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(params),
      signal:controller?controller.signal:undefined
    })).json();
    if(!data.success)accountSession.sync(data.data,instance);
    if(requestId!==previewRequest.id){
      if(data.success)refreshPreviewAccounts(data.data,accounts);
      return;
    }
    var aggregateReport=aggregate&&data.data?.provider==="aggregate";
    if(data.success||aggregateReport){
      pending={result:data,provider:provider,accounts:accounts,params:params,scope:scope,resolvedCacheKey:resolvedCacheKey,generation:generation,requestKey:requestKey};
      previewRequest.pending=pending;
    }
    await accountSession.read();
    if(requestId!==previewRequest.id){
      if(data.success&&(!pending||!pending.finished))refreshPreviewAccounts(data.data,accounts);
      return;
    }
    if(pending)return;
    if(!aggregate&&!previewAccountScope(provider,accounts)){showMessage("error",missingAccountMessage(accounts[0]));return}
    if(previewAccountScope(provider,accounts)!==scope){showMessage("error","账号配置已更新，请重新查询");return}
    showMessage("error",formatApiError(data,"搜索失败"));
  }catch(e){
    if(requestId!==previewRequest.id)return;
    if(!pending)showMessage("error","请求失败: "+e.message);
    else if(pending===previewRequest.pending){
      showMessage("error","已收到查询结果，等待重新核对账号配置："+e.message);
    }
  }finally{
    if(previewRequest.controller===controller){
      previewRequest.controller=null;
      previewRequest.usesHunter=false;
      previewRequest.multiPageHunter=false;
      previewRequest.dispatched=false;
    }
  }
}
function readExportLimit(id){
  var value=document.getElementById(id).valueAsNumber;
  if(!Number.isSafeInteger(value)||value<0){
    showMessage("error","请输入正整数作为上限，或填 0 表示不限制");
    return null;
  }
  return value;
}
function doDeepExport(query){
  var maxSize=readExportLimit("exportMaxSize");
  if(maxSize===null)return;
  return submitExport("export",{
    query:query,max_size:maxSize,fields:getSelectedFields(),full:document.getElementById("exportFull").checked
  });
}
function doBatchSearch(baseQuery){
  var ph=document.getElementById("batchPlaceholder").value||"{}";
  var targets=document.getElementById("batchTargets").value.trim();
  if(!targets){showMessage("error","请输入批量目标");return}
  if(baseQuery.indexOf(ph)===-1){showMessage("error","基础查询必须包含占位符: "+ph);return}
  var maxSize=readExportLimit("batchMaxSize");
  if(maxSize===null)return;
  var targetLines=targets.replace(/\r/g,"").split("\n").map(function(l){return l.trim()}).filter(function(l){return l&&l.charAt(0)!=="#"});
  if(!targetLines.length){showMessage("error","请输入批量目标");return}
  return submitExport("batch",{
    base_query:baseQuery,targets:targetLines,placeholder:ph,max_size:maxSize,fields:getSelectedFields()
  });
}
async function submitExport(kind,params){
  if(activeExport){showMessage("error","已有导出任务正在运行，请先取消或等待完成");return}
  var batch=kind==="batch",job={id:null,cancelling:false};
  activeExport=job;
  downloadTaskId=null;
  try{
    clearMessage();
    showExportPanelStart(kind,params);
    setSearchBusy(true,batch?"批量查询中...":"导出中...");
    var response=await fetch(accountUrl(batch?"/api/batch":"/api/export"),{
      method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(params)
    });
    var data=await response.json();
    if(activeExport!==job)return;
    if(!data.success||!data.task_id){
      if(data.data?.configured===false)accountSession.reload();
      showExportPanelError(formatApiError(data,batch?"批量导出失败":"导出失败"));
      return;
    }
    job.id=data.task_id;
    showCancelAction();
    await pollProgress(job);
  }catch(e){
    if(activeExport===job)showExportPanelError("网络错误: "+e.message);
  }finally{
    if(activeExport===job){
      activeExport=null;
      hideCancelConfirm();
      setSearchBusy(false);
    }
  }
}
function exportMetaItem(label,value){return '<div class="export-meta-item"><span class="export-meta-label">'+escHtml(label)+'</span><span class="export-meta-value">'+escHtml(value)+'</span></div>'}
function exportTarget(d){return d.target_count||d.total_estimated||0}
function exportPanelTitle(kind){var name=accountSession.fofa.displayName||"";return (kind==="batch"?"批量查询":"深度导出")+(name?" · "+name:"")}
function showExportPanelStart(kind,params){
  var batch=kind==="batch",limit=params.max_size>0?params.max_size.toLocaleString():"不限制";
  document.getElementById("exportPanel").classList.add("show");
  document.getElementById("exportPanelTitle").textContent=exportPanelTitle(kind);
  document.getElementById("exportPanelState").textContent="启动中";
  document.getElementById("exportPanelFill").style.width="0%";
  document.getElementById("exportPanelMessage").textContent="正在创建"+(batch?"批量查询":"导出")+"任务，完成后可下载 CSV / JSON / TXT。";
  document.getElementById("exportPanelMeta").innerHTML=batch?
    exportMetaItem("基础查询",params.base_query)+exportMetaItem("占位符",params.placeholder)+
      exportMetaItem("目标数",params.targets.length.toLocaleString())+exportMetaItem("每目标上限",limit):
    exportMetaItem("查询",params.query)+exportMetaItem("数量上限",limit)+exportMetaItem("数据范围",params.full?"全部数据":"默认时间范围");
  document.getElementById("exportPanelActions").innerHTML="";
  updateLayout();
}
function showExportPanelError(message){
  document.getElementById("exportPanel").classList.add("show");
  document.getElementById("exportPanelState").textContent="失败";
  document.getElementById("exportPanelMessage").innerHTML='<span style="color:#dc2626">'+escHtml(message)+"</span>";
  document.getElementById("exportPanelActions").innerHTML='<button class="btn btn-secondary" onclick="hideExportPanel()">关闭</button>';
  updateLayout();
}
function updateExportPanel(d){
  var target=exportTarget(d),fetched=d.fetched||0,elapsed=d.elapsed_seconds?d.elapsed_seconds+" 秒":"刚开始";
  var pct=(Math.max(0,Math.min(d.progress||0,1))*100).toFixed(1)+"%";
  document.getElementById("exportPanel").classList.add("show");
  document.getElementById("exportPanelFill").style.width=pct;
  document.getElementById("exportPanelMeta").innerHTML=d.kind==="batch"?
    exportMetaItem("目标",(d.current_target||0)+" / "+(d.total_targets||0))+
    exportMetaItem("当前",(d.current_fetched||0).toLocaleString()+" / ~"+(d.current_target_count||d.current_total_estimated||0).toLocaleString())+
    exportMetaItem("累计",fetched.toLocaleString())+exportMetaItem("失败",(d.failed_count||0).toLocaleString())+exportMetaItem("耗时",elapsed):
    exportMetaItem("已获取",fetched.toLocaleString())+exportMetaItem("目标",target?("~"+target.toLocaleString()):(d.status==="done"?"0":"估算中"))+
    exportMetaItem("总匹配",(d.total_estimated||0).toLocaleString())+
    exportMetaItem("实际获取比例",d.total_estimated>0?(fetched/d.total_estimated*100).toFixed(2)+"%":"—")+
    exportMetaItem("独立 IP",(d.unique_ips||0).toLocaleString())+
    exportMetaItem("配额",(d.total_quota_used||0).toLocaleString())+exportMetaItem("耗时",elapsed);
  if(d.status==="error"){showExportPanelError(d.error||"未知错误");return}
  var state=document.getElementById("exportPanelState"),message=document.getElementById("exportPanelMessage");
  if(d.status==="done"){
    state.textContent=d.partial?"部分完成":"完成";
    message.textContent=d.partial?"部分导出完成，已保留 "+fetched.toLocaleString()+" 条可用结果。":"导出文件已生成，可选择格式下载。";
    if(d.partial&&d.message)message.textContent+=" "+d.message;
    document.getElementById("exportPanelActions").innerHTML=
      '<button class="btn btn-primary" onclick="downloadExport(&quot;csv&quot;)">下载 CSV</button>'+
      '<button class="btn btn-secondary" onclick="downloadExport(&quot;json&quot;)">下载 JSON</button>'+
      '<button class="btn btn-secondary" onclick="downloadExport(&quot;txt&quot;)">下载 TXT</button>'+
      '<button class="btn btn-secondary" onclick="hideExportPanel()">收起</button>';
  }else{
    state.textContent=pct;
    message.textContent=d.message||(d.kind==="batch"?"正在批量查询...":"正在按时间游标分批拉取 FOFA 数据...");
  }
  updateLayout();
}
function hideExportPanel(){document.getElementById("exportPanel").classList.remove("show");updateLayout()}
function setSearchBusy(busy,label){var btn=document.getElementById("searchBtn");btn.disabled=!!busy;if(busy)btn.textContent=label||"处理中...";else refreshModeButton()}
async function pollProgress(job){
  // 上一次响应处理完才安排下一次请求，旧任务不能改写当前面板。
  while(activeExport===job){
    await new Promise(function(resolve){setTimeout(resolve,800)});
    if(activeExport!==job)return;
    var response=await fetch("/api/progress?task_id="+encodeURIComponent(job.id));
    var data=await response.json();
    if(activeExport!==job)return;
    var d=data.data;
    if(!data.success||!d||!["running","done","error"].includes(d.status)){
      showExportPanelError(formatApiError(data,"任务状态不可用"));
      return;
    }
    if(job.cancelling&&d.status==="running")continue;
    if(d.status==="done")downloadTaskId=job.id;
    updateExportPanel(d);
    if(d.status!=="running"){accountSession.loadInfo();return}
  }
}
function showCancelAction(){
  document.getElementById("exportPanelActions").innerHTML='<button class="btn btn-secondary" onclick="cancelExport()">取消</button>';
}
function cancelExport(){
  if(activeExport?.id&&!activeExport.cancelling)document.getElementById("cancelOverlay").classList.add("show");
}
async function confirmCancel(save){
  var job=activeExport;
  hideCancelConfirm();
  if(!job?.id||job.cancelling)return;
  job.cancelling=true;
  document.getElementById("exportPanelState").textContent="取消中";
  document.getElementById("exportPanelActions").innerHTML="";
  document.getElementById("exportPanelMessage").textContent="取消请求已发送，正在等待当前请求结束...";
  try{
    var response=await fetch("/api/progress/cancel?task_id="+encodeURIComponent(job.id)+"&discard="+(save?"0":"1"),{method:"POST"});
    var data=await response.json();
    if(!data.success)throw new Error(formatApiError(data,"取消失败"));
  }catch(e){
    if(activeExport!==job)return;
    job.cancelling=false;
    document.getElementById("exportPanelState").textContent="运行中";
    document.getElementById("exportPanelMessage").textContent="取消请求失败: "+e.message;
    showCancelAction();
  }
}
function hideCancelConfirm(){document.getElementById("cancelOverlay").classList.remove("show")}
function downloadExport(format){if(!downloadTaskId)return;fetch("/api/export/download?task_id="+encodeURIComponent(downloadTaskId)+"&format="+format).then(function(r){if(!r.ok)return r.json().then(function(j){throw new Error(j.error||("HTTP "+r.status))});var cd=r.headers.get("Content-Disposition")||"",m=cd.match(/filename="([^"]*)"/),name=m&&m[1]?m[1]:("fofa_export."+format);return r.blob().then(function(b){var u=URL.createObjectURL(b),a=document.createElement("a");a.href=u;a.download=name;document.body.appendChild(a);a.click();a.remove();setTimeout(function(){URL.revokeObjectURL(u)},1000)})}).catch(function(e){showMessage("error","下载失败: "+e.message)})}
function displayColName(col){return col==="status_code"?"status":col}
var SOURCE_BADGES={"FOFA":["fofa","FOFA"],"Hunter":["hunter","Hunter"],"FOFA / Hunter":["both","双源"]};
function sourceCellHtml(val){
  var b=SOURCE_BADGES[val];
  return b?'<span class="src-badge '+b[0]+'">'+b[1]+'</span>':escHtml(val);
}
function sourceStatColor(name){return name==="fofa"?"src-fofa":(name==="hunter"?"src-hunter":"accent")}
function sourceFilterLabel(filter){return filter==="fofa"?"FOFA":(filter==="hunter"?"Hunter":(filter==="both"?"双源":""))}
function matchesSourceFilter(row,filter){
  if(!filter)return true;
  var src=previewValue(row.source);
  if(filter==="both")return src==="FOFA / Hunter";
  var target=filter==="fofa"?"FOFA":"Hunter";
  return src===target||src==="FOFA / Hunter";
}
function hasActiveFilters(){return preview.excluded.length>0||!!preview.sourceFilter}
function activeFilterStatusText(visibleCount){
  var parts=[];
  if(preview.sourceFilter)parts.push("仅看 "+sourceFilterLabel(preview.sourceFilter));
  if(preview.excluded.length)parts.push("已排除 "+preview.excluded.length+" 项");
  if(!parts.length)return "";
  return parts.join(" · ")+"，显示 "+visibleCount+"/"+preview.rows.length;
}
function toggleSourceFilter(filter){
  if(!preview.data?.sources||!preview.rows.length)return;
  exitPickMode();
  preview.sourceFilter=preview.sourceFilter===filter?null:filter;
  var box=getScrollBox();if(box)box.scrollTop=0;
  renderCurrentView();
}
function previewStat(label,value,color,title,filterKey){
  var tip=title?' title="'+escAttr(title)+'"':"";
  var body='<span class="stat-dot" style="background:var(--'+color+')"></span>'+escHtml(label)+': <span class="stat-value">'+escHtml(value==null?"—":value.toLocaleString())+'</span>';
  if(filterKey){
    var active=preview.sourceFilter===filterKey;
    return '<button type="button" class="stat-item stat-filter'+(active?" active":"")+'" data-source-filter="'+escAttr(filterKey)+'" aria-pressed="'+(active?"true":"false")+'" onclick="toggleSourceFilter(&quot;'+escAttr(filterKey)+'&quot;)"'+tip+'>'+body+'</button>';
  }
  return '<span class="stat-item"'+tip+'>'+body+'</span>';
}
function renderAggregateErrors(sources){
  var panel=document.getElementById("aggregateErrors");
  var issues=Object.entries(sources||{}).filter(function(entry){return entry[1].error});
  panel.replaceChildren(...issues.map(function(entry){
    var item=document.createElement("div"),label=accountSession.selections[entry[0]].label,error=entry[1].error;
    item.textContent=error.startsWith(label+" ")?error:label+" · "+error;
    return item;
  }));
  panel.hidden=!issues.length;
  return issues.length;
}
function previewIpCount(rows,columns,reported){
  if(!rows.length)return 0;
  if(reported>0)return reported;
  if(!columns.includes("ip")&&!rows.some(function(row){return "ip" in row}))return null;
  return new Set(rows.map(function(row){return row.ip}).filter(Boolean)).size;
}
function renderResults(){
  var data=preview.data,rows=preview.view,cols=preview.columns;
  var reportedIps=hasActiveFilters()?null:data.unique_ips;
  var table=document.getElementById("resultsTable"),empty=document.getElementById("emptyState");
  var sources=data.sources,issueCount=renderAggregateErrors(sources);
  syncModeContent();
  var pickBtns='<button class="mini-btn" id="pickFilterBtn" onclick="enterPickMode(\'filter\')">不看</button>';
  if(canPickQuery())pickBtns+='<button class="mini-btn" id="pickQueryBtn" onclick="enterPickMode(\'query\')">选取查询</button>';
  var actions=rows.length>0?'<div class="stats-actions"><span class="preview-status" id="previewStatus"></span>'+pickBtns+'<button class="mini-btn" onclick="exportPreview(&quot;csv&quot;)">导出 CSV</button><button class="mini-btn" onclick="exportPreview(&quot;json&quot;)">JSON</button><button class="mini-btn" onclick="exportPreview(&quot;txt&quot;)">TXT</button></div>':(hasActiveFilters()?'<div class="stats-actions"><span class="preview-status" id="previewStatus"></span></div>':"");
  var canFilterSource=!!(sources&&preview.rows.length>0);
  var totals=sources?Object.entries(sources).map(function(entry){
    var key=entry[0],info=entry[1];
    var tip=(info.error&&!info.returned)?"":"本次返回 "+(info.returned||0).toLocaleString()+" 条";
    if(!preview.cached&&key==="hunter"){
      var hq=formatHunterQuota(info,"");
      if(hq)tip=tip?tip+" · "+hq:hq;
    }
    if(info.query)tip=(tip?tip+"\n":"")+"实际查询: "+info.query;
    if(canFilterSource){
      var actionHint=preview.sourceFilter===key?"点击取消来源筛选":"点击仅看 "+accountSession.selections[key].label+" 返回的结果";
      tip=(tip?tip+"\n":"")+actionHint;
    }
    return previewStat(accountSession.selections[key].label+" 命中",info.total,sourceStatColor(key),tip,canFilterSource?key:"");
  }).join(""):previewStat("总计",data.total||0,"accent",!preview.cached&&data.provider==="hunter"?formatHunterQuota(data,""):"");
  var overlap=sources?rows.filter(function(r){return r.source==="FOFA / Hunter"}).length:0;
  var overlapTip="FOFA 与 Hunter 均返回的结果"+(canFilterSource?("\n"+(preview.sourceFilter==="both"?"点击取消来源筛选":"点击仅看双源结果")):"");
  var overlapStat=(overlap>0||preview.sourceFilter==="both")?previewStat("双源",overlap,"src-both",overlapTip,canFilterSource?"both":""):"";
  document.getElementById("statsBar").innerHTML='<div class="stats-metrics">'+totals+overlapStat+previewStat("独立IP",previewIpCount(rows,cols,reportedIps),"success")+previewStat("结果",rows.length,"warning")+'</div>'+actions;
  if(rows.length===0){
    previewTable.reset();
    table.style.display="none";
    empty.style.display="block";
    var hasMatches=sources?Object.values(sources).some(function(source){return source.total>0}):data.total>0;
    if(preview.sourceFilter&&preview.excluded.length)empty.textContent="当前来源筛选和「不看」条件下没有可显示的结果，点击统计栏筛选项或移除排除项可恢复显示。";
    else if(preview.sourceFilter)empty.textContent="当前来源筛选（"+sourceFilterLabel(preview.sourceFilter)+"）下没有可显示的结果，再次点击统计栏筛选项可取消。";
    else if(preview.excluded.length)empty.textContent="所有结果已被「不看」排除，移除排除项可恢复显示。";
    else if(sources&&issueCount===Object.keys(sources).length)empty.textContent="两个来源均未能完成查询。";
    else if(hasMatches)empty.textContent=instantProvider==="hunter"?"当前预览没有返回记录，可能受账号积分或权限限制，也可调整条件后重试。":"当前预览没有返回记录，可调大数量或更换字段后重试。";
    else empty.textContent=issueCount?"可用来源没有匹配结果。":"没有匹配结果。";
    table.tHead.innerHTML="";
    table.tBodies[0].innerHTML="";
    updateLayout();
    return;
  }
  table.style.display="table";
  empty.style.display="none";
  var headerRow=document.createElement("tr");
  cols.forEach(function(col){
    var th=document.createElement("th"),sorted=preview.sortColumn===col,label=displayColName(col);
    th.classList.toggle("sorted",sorted);
    th.classList.toggle("src-cell",col==="source"&&!!sources);
    th.textContent=(sorted?(preview.sortAsc?"▲ ":"▼ "):"")+label;
    if(label!==col)th.title=col;
    th.addEventListener("click",function(){sortBy(col)});
    headerRow.appendChild(th);
  });
  table.tHead.replaceChildren(headerRow);
  previewTable.render();
}
function buildUrl(host,protocol,port){host=host==null?"":String(host);if(!host)return"";if(/^https?:\/\//i.test(host))return host;var hasPort=false,rb=host.lastIndexOf("]"),tail=rb>=0?host.slice(rb+1):host,colon=tail.lastIndexOf(":");if(colon>=0&&(rb>=0||host.indexOf(":")===colon)){var ps=tail.slice(colon+1),n=+ps;hasPort=/^\d+$/.test(ps)&&n<=65535}port=port==null||port===""?"":String(port);protocol=protocol?String(protocol).toLowerCase():(WEB_RULES.httpsPorts.includes(port)?"https":"http");if(protocol.indexOf(",")>-1)protocol=protocol.split(",")[0];if(!hasPort&&port){if(WEB_RULES.defaultPorts[protocol]===port)return protocol+"://"+host;return protocol+"://"+host+":"+port}return protocol+"://"+host}
function buildRowsHtml(pageRows,cols){var html="";pageRows.forEach(function(row){html+="<tr>";cols.forEach(function(col){var val=previewValue(row[col]),isSource=col==="source"&&preview.data?.sources,cls=isSource?"src-cell":((col==="ip"||col==="port"||col==="host")?" mono":"");var linkUrl="";if(!isSource&&(col==="host"||col==="url")&&val){var candidate=instantProvider==="fofa"?buildUrl(val,row.protocol,row.port):val;if(/^https?:\/\//i.test(candidate))linkUrl=candidate}if(isSource){html+='<td class="src-cell" title="'+escAttr(val)+'">'+sourceCellHtml(val)+"</td>"}else if(linkUrl){html+='<td class="'+escAttr(cls)+'" title="'+escAttr(val)+'"><a href="'+escAttr(linkUrl)+'" target="_blank" rel="noopener">'+escHtml(val)+"</a></td>"}else html+='<td class="'+escAttr(cls)+'" title="'+escAttr(val)+'">'+escHtml(val)+"</td>"});html+="</tr>"});return html}
function getScrollBox(){return document.getElementById("resultsTable").parentElement}
function createPreviewTable(){
  var rowHeight=0,overscan=10,lastWindow=null,colWidthsRef=null,lastTableAvail=0;
  var fitToWindow=true,bound=false,frame=null,scrollTimer=null;
  function isResultsTableVisible(){var area=document.getElementById("resultsArea"),table=document.getElementById("resultsTable"),box=getScrollBox();return !!(area&&area.style.display!=="none"&&table&&table.style.display!=="none"&&box&&box.clientWidth>0)}
  function measureRowHeight(){
    var tbody=document.querySelector("#resultsTable tbody");
    var n=Math.min(8,preview.view.length||1);
    var rows=Array(n).fill(preview.view[0]||{});
    tbody.innerHTML=buildRowsHtml(rows,preview.columns);
    lastWindow=null;
    var h=tbody.offsetHeight;
    return h>0?h/n:31;
  }
  var COMPACT_COL_FLOOR={port:70,protocol:96,status_code:82,country:90,ip:128};
  function stabilizeColumnWidths(){
    var table=document.getElementById("resultsTable"),oldCg=table.querySelector("colgroup");
    if(!isResultsTableVisible()){colWidthsRef=null;return}
    var availBox=getScrollBox(),availWidth=Math.max(availBox&&availBox.clientWidth?availBox.clientWidth:0,760);
    if(colWidthsRef===preview.rows&&oldCg&&(!fitToWindow||availWidth===lastTableAvail))return;
    colWidthsRef=preview.rows;
    var cols=preview.columns;
    if(oldCg)oldCg.remove();
    if(!cols.length||!preview.rows.length){table.style.tableLayout="";table.style.width="";lastTableAvail=0;return}
    var tbody=document.querySelector("#resultsTable tbody");
    var probeRows=preview.rows.slice(0,Math.min(100,preview.rows.length));
    tbody.innerHTML=buildRowsHtml(probeRows,cols);
    var firstRow=tbody.querySelector("tr");
    if(!firstRow){table.style.tableLayout="";table.style.width="";lastTableAvail=0;return}
    table.style.width="max-content";table.style.tableLayout="auto";
    var stackH=tbody.offsetHeight;
    if(stackH>0&&probeRows.length>1){var eff=stackH/probeRows.length;if(eff>0)rowHeight=eff}
    else{var h=firstRow.offsetHeight;if(h>0)rowHeight=h}
    var widths=[];
    firstRow.querySelectorAll("td").forEach(function(td){widths.push(Math.ceil(td.getBoundingClientRect().width)+1)});
    table.style.width="";
    var sourceFloor=0,sourceIdx=-1;
    if(preview.data?.sources&&cols.includes("source")){
      sourceFloor=80;
      sourceIdx=cols.indexOf("source");
      if(sourceIdx>=0&&widths[sourceIdx]<sourceFloor)widths[sourceIdx]=sourceFloor;
    }
    var cg=document.createElement("colgroup");
    if(fitToWindow){
      var total=widths.reduce(function(sum,w){return sum+w},0);
      var box=getScrollBox(),avail=Math.max(box&&box.clientWidth?box.clientWidth:0,760);
      lastTableAvail=avail;
      var allocated=widths.slice();
      var srcW=sourceIdx>=0?Math.max(widths[sourceIdx]+2,sourceFloor):0;
      if(total>avail){
        var floors=cols.map(function(col,i){
          var w=widths[i]||100;
          if(i===sourceIdx)return srcW;
          if(col==="ip")return Math.min(Math.max(w+2,124),COMPACT_COL_FLOOR.ip);
          return Math.min(w+2,COMPACT_COL_FLOOR[col]||64);
        });
        var floorSum=floors.reduce(function(sum,w){return sum+w},0);
        if(floorSum<avail){
          var spare=avail-floorSum;
          var flex=cols.map(function(col,i){return i===sourceIdx?0:Math.max(0,(widths[i]||100)-floors[i])});
          var flexSum=flex.reduce(function(sum,w){return sum+w},0);
          allocated=cols.map(function(col,i){return floors[i]+(flexSum>0?spare*flex[i]/flexSum:0)});
        }else if(sourceIdx>=0){
          var otherSum=floorSum-srcW,otherAvail=Math.max(avail-srcW,1);
          allocated=cols.map(function(col,i){return i===sourceIdx?srcW:floors[i]*otherAvail/Math.max(otherSum,1)});
        }else allocated=floors;
      }else if(sourceIdx>=0&&cols.length>1){
        var otherTotal=total-widths[sourceIdx],otherAvail=Math.max(avail-srcW,1);
        allocated=cols.map(function(col,i){
          if(i===sourceIdx)return srcW;
          return otherTotal>0?widths[i]*otherAvail/otherTotal:otherAvail/(cols.length-1);
        });
      }
      var sumAlloc=allocated.reduce(function(sum,w){return sum+w},0);
      cols.forEach(function(col,i){
        var el=document.createElement("col");
        el.style.width=sumAlloc>0?((allocated[i]/sumAlloc)*100).toFixed(3)+"%":(allocated[i]||100)+"px";
        cg.appendChild(el);
      });
    }else{
      lastTableAvail=0;
      cols.forEach(function(col,i){
        var el=document.createElement("col");
        el.style.width=(i===sourceIdx?Math.max(widths[i]+2,sourceFloor):(widths[i]||100))+"px";
        cg.appendChild(el);
      });
    }
    table.insertBefore(cg,table.firstChild);
    table.style.tableLayout="fixed";
    lastWindow=null;
  }
  function setSpacer(tr,count,columns){
    tr.className="vs-spacer";
    tr.style.display=count>0?"":"none";
    tr.style.height=(count*rowHeight)+"px";
    tr.style.padding="0";
    tr.style.border="0";
    var cell=tr.firstChild||tr.appendChild(document.createElement("td"));
    cell.colSpan=columns;
    cell.style.padding="0";
    cell.style.border="0";
  }
  function renderVirtual(){
    var box=getScrollBox();
    if(!box)return;
    var total=preview.view.length,tbody=document.querySelector("#resultsTable tbody");
    if(!total){tbody.replaceChildren();lastWindow=null;return}
    if(!rowHeight)rowHeight=measureRowHeight();
    var cols=preview.columns,vh=Math.max(box.clientHeight||0,parseFloat(box.style.maxHeight)||0);
    if(vh<=0)return;
    // 筛选后旧滚动位置可能超出新视图，先按新的行数计算有效窗口。
    var scroll=Math.min(box.scrollTop,Math.max(0,total*rowHeight-vh));
    var start=Math.max(0,Math.floor(scroll/rowHeight)-overscan);
    var end=Math.min(total,Math.ceil((scroll+vh)/rowHeight)+overscan);
    if(lastWindow&&lastWindow.start===start&&lastWindow.end===end)return;
    if(!lastWindow)tbody.replaceChildren(document.createElement("tr"),document.createElement("tr"));
    var topSpacer=tbody.firstChild,bottomSpacer=tbody.lastChild;
    setSpacer(topSpacer,start,cols.length);
    setSpacer(bottomSpacer,total-end,cols.length);

    // 留下仍在窗口中的行，移出窗口的节点优先复用。
    var visible=new Map(),spare=[];
    for(var tr=topSpacer.nextSibling;tr!==bottomSpacer;tr=tr.nextSibling){
      if(tr._idx>=start&&tr._idx<end)visible.set(tr._idx,tr);
      else spare.push(tr);
    }
    for(var i=start;i<end;i++){
      var row=visible.get(i);
      if(!row){
        row=spare.pop()||document.createElement("tr");
        updateRowNode(row,preview.view[i],cols,i);
        row._idx=i;
      }
      tbody.insertBefore(row,bottomSpacer);
    }
    spare.forEach(function(row){row.remove()});
    lastWindow={start,end};
  }
  function updateRowNode(tr,row,cols,rowIndex){if(tr.classList.contains("vs-spacer"))tr.classList.remove("vs-spacer");if(tr.style.height)tr.style.height="";if(tr.style.padding)tr.style.padding="";if(tr.style.border)tr.style.border="";var striped=rowIndex%2===1;if(tr._striped!==striped){tr.classList.toggle("vs-stripe",striped);tr._striped=striped}tr.classList.toggle("vs-last",rowIndex===preview.view.length-1);var need=cols.length,cells=tr.childNodes;while(cells.length>need)tr.removeChild(cells.lastChild);for(var c=0;c<need;c++){var col=cols[c],val=previewValue(row[col]),isSource=col==="source"&&!!preview.data?.sources,linkUrl="";if(!isSource&&(col==="host"||col==="url")&&val){var candidate=instantProvider==="fofa"?buildUrl(val,row.protocol,row.port):val;if(/^https?:\/\//i.test(candidate))linkUrl=candidate}var cls=isSource?"src-cell":((col==="ip"||col==="port"||col==="host")?" mono":""),td=cells[c];if(!td){td=document.createElement("td");tr.appendChild(td)}else{if(td.style.padding)td.style.padding="";if(td.style.border)td.style.border="";if(td.style.height)td.style.height="";if(td.colSpan&&td.colSpan!==1)td.colSpan=1}if(td.className!==cls)td.className=cls;if(isSource){if(td.dataset.source!==val){td.innerHTML=sourceCellHtml(val);td.dataset.source=val}if(td.getAttribute("title")!==val)td.setAttribute("title",val)}else if(linkUrl){delete td.dataset.source;var url=linkUrl;var a=td.firstChild;if(!a||a.tagName!=="A"){td.innerHTML="";a=document.createElement("a");a.target="_blank";a.rel="noopener";td.appendChild(a)}if(a.getAttribute("href")!==url)a.setAttribute("href",url);if(a.textContent!==val)a.textContent=val;if(td.getAttribute("title")!==val)td.setAttribute("title",val)}else{delete td.dataset.source;var n=td.firstChild;if(td.childNodes.length!==1||n.nodeType!==3){td.innerHTML="";td.appendChild(document.createTextNode(val))}else if(n.nodeValue!==val){n.nodeValue=val}if(td.getAttribute("title")!==val)td.setAttribute("title",val)}}}
  function setupVirtualScroll(){
    if(bound)return;
    var box=getScrollBox(),table=document.getElementById("resultsTable");
    if(!box)return;
    bound=true;
    box.addEventListener("scroll",function(){
      table.classList.add("scrolling");
      clearTimeout(scrollTimer);
      scrollTimer=setTimeout(function(){scrollTimer=null;table.classList.remove("scrolling")},180);
      if(frame===null)frame=requestAnimationFrame(function(){frame=null;renderVirtual()});
    });
  }
  function reset(){
    if(frame!==null)cancelAnimationFrame(frame);
    clearTimeout(scrollTimer);
    frame=null;scrollTimer=null;
    document.getElementById("resultsTable").classList.remove("scrolling");
    rowHeight=0;lastWindow=null;colWidthsRef=null;lastTableAvail=0;
  }
  function render(){
    lastWindow=null;
    stabilizeColumnWidths();
    setupVirtualScroll();
    updateLayout();
    renderVirtual();
  }
  function resize(){
    if(!preview.view.length)return;
    if(!isResultsTableVisible()){colWidthsRef=null;return}
    stabilizeColumnWidths();
    renderVirtual();
  }
  function setFit(checked){
    fitToWindow=checked;
    colWidthsRef=null;
    resize();
  }
  return {render,resize,reset,setFit};
}
var previewTable=createPreviewTable();
function previewTimestamp(){return new Date().toISOString().replace(/[-:]/g,"").replace(/\..+/,"").replace("T","_")}
function previewValue(value){
  if(value==null)return "";
  if(Array.isArray(value)){
    return value.map(function(item){
      if(item==null)return "";
      if(typeof item==="object"&&!Array.isArray(item)){
        var keys=Object.keys(item);
        if(typeof item.name==="string"&&keys.every(function(k){return k==="name"||k==="version"})){
          var name=item.name.trim(),ver=item.version==null?"":String(item.version).trim();
          return ver?(name?name+" "+ver:ver):name;
        }
        return JSON.stringify(item);
      }
      return String(item);
    }).filter(Boolean).join(", ");
  }
  return typeof value==="object"?JSON.stringify(value):String(value);
}
function filteredPreviewRows(){
  if(!hasActiveFilters())return preview.rows;
  return preview.rows.filter(function(row){
    if(preview.sourceFilter&&!matchesSourceFilter(row,preview.sourceFilter))return false;
    return !preview.excluded.some(function(filter){return previewValue(row[filter.field]).trim()===filter.value});
  });
}
function previewRows(src){var cols=preview.columns;return src.map(function(row){var out={};cols.forEach(function(col){out[col]=row[col]!==undefined&&row[col]!==null?row[col]:""});return out})}
function csvCell(v){var s=previewValue(v);return /[",\r\n]/.test(s)?'"'+s.replace(/"/g,'""')+'"':s}
function previewUrl(row){var val=row.url||row.link||row.host||"";if(!val&&row.ip)val=row.ip;if(val&&row.host&&!/^https?:\/\//i.test(String(val)))val=buildUrl(val,row.protocol,row.port);return val}
function downloadPreviewBlob(content,filename,type){var blob=new Blob([content],{type:type}),url=URL.createObjectURL(blob),a=document.createElement("a");a.href=url;a.download=filename;document.body.appendChild(a);a.click();a.remove();setTimeout(function(){URL.revokeObjectURL(url)},1000)}
var copyStatusTimer=null;
function showPreviewStatus(text,title){
  if(copyStatusTimer){clearTimeout(copyStatusTimer);copyStatusTimer=null}
  var el=document.getElementById("previewStatus");
  if(el){
    var msg=text||"",tip=title!==undefined?(title||""):msg;
    el.textContent=msg;
    if(tip)el.title=tip;else el.removeAttribute("title");
    updateLayout();
  }
}
function fallbackCopyText(text){
  var ta=document.createElement("textarea");
  ta.value=text;
  ta.setAttribute("readonly","");
  ta.style.position="fixed";
  ta.style.left="-9999px";
  ta.style.top="0";
  ta.style.opacity="0";
  document.body.appendChild(ta);
  var active=document.activeElement;
  try{ta.focus({preventScroll:true})}catch(_){ta.focus()}
  ta.select();
  ta.setSelectionRange(0,text.length);
  var ok=false;
  try{ok=document.execCommand("copy")}catch(_){ok=false}
  ta.remove();
  if(active&&typeof active.focus==="function"){try{active.focus({preventScroll:true})}catch(_){}}
  return ok;
}
function copyTextToClipboard(text){
  if(navigator.clipboard&&window.isSecureContext){
    return navigator.clipboard.writeText(text).then(function(){return true},function(){return fallbackCopyText(text)});
  }
  return Promise.resolve(fallbackCopyText(text));
}
function cellCopyText(td){
  if(!td)return "";
  var tr=td.parentElement;
  if(!tr||typeof tr._idx!=="number")return "";
  var idx=td.cellIndex;
  if(idx<0||idx>=preview.columns.length)return "";
  var row=preview.view[tr._idx];
  if(!row)return "";
  return previewValue(row[preview.columns[idx]]);
}
function flashCopiedCell(td){
  if(!td)return;
  if(td._copyFlashTimer)clearTimeout(td._copyFlashTimer);
  td.classList.remove("cell-copied");
  void td.offsetWidth;
  td.classList.add("cell-copied");
  td._copyFlashTimer=setTimeout(function(){
    td._copyFlashTimer=null;
    td.classList.remove("cell-copied");
  },650);
}
function copyTableCell(td){
  var text=cellCopyText(td);
  if(!text)return false;
  var requestId=previewRequest.id;
  copyTextToClipboard(text).then(function(ok){
    if(requestId!==previewRequest.id||!preview.data)return;
    if(ok){
      flashCopiedCell(td);
      var brief=text.replace(/\s+/g," ").trim();
      if(brief.length>28)brief=brief.slice(0,28)+"…";
      showPreviewStatus("已复制: "+brief,"已复制: "+text);
    }else{
      showPreviewStatus("复制失败，请手动复制");
    }
    copyStatusTimer=setTimeout(function(){
      copyStatusTimer=null;
      if(!pickModeActive&&preview.data)showPreviewStatus(activeFilterStatusText(preview.view.length));
    },2000);
  });
  return true;
}
function setupTableCopy(){
  var tbody=document.querySelector("#resultsTable tbody");
  if(!tbody||tbody._copyBound)return;
  tbody._copyBound=true;
  tbody.addEventListener("dblclick",function(e){
    if(pickModeActive)return;
    var td=e.target.closest?e.target.closest("td"):null;
    if(!td||!tbody.contains(td))return;
    if(copyTableCell(td)){
      try{var sel=window.getSelection();if(sel)sel.removeAllRanges()}catch(_){}
    }
  });
  tbody.addEventListener("contextmenu",function(e){
    if(pickModeActive||e.shiftKey)return;
    var td=e.target.closest?e.target.closest("td"):null;
    if(!td||!tbody.contains(td))return;
    var sel=window.getSelection?window.getSelection():null;
    if(sel&&!sel.isCollapsed&&sel.toString()){
      if(tbody.contains(sel.anchorNode)&&tbody.contains(sel.focusNode))return;
    }
    if(copyTableCell(td)){
      e.preventDefault();
    }
  });
}
function exportPreview(format){
  if(!preview.rows.length){showMessage("error","当前预览没有可导出的结果");return}
  var src=preview.view,cols=preview.columns,rows=previewRows(src);
  var ts=previewTimestamp(),filename="fofatoto_preview_"+ts+"."+format;
  var content,type="text/plain;charset=utf-8",exportedCount=rows.length;
  if(format==="csv"){
    content="\ufeff"+[cols.map(csvCell).join(",")].concat(rows.map(function(row){
      return cols.map(function(col){return csvCell(row[col])}).join(",");
    })).join("\r\n")+"\r\n";
    type="text/csv;charset=utf-8";
  }else if(format==="json"){
    content=JSON.stringify(rows,null,2)+"\n";
    type="application/json;charset=utf-8";
  }else{
    var fields=preview.data?.sources?cols.filter(function(col){return col!=="source"}):cols;
    var values;
    if(fields.length===1&&(fields[0]==="ip"||fields[0]==="domain")){
      values=src.map(function(row){
        var v=row[fields[0]];
        return typeof v==="string"?v.trim():(v==null?"":String(v));
      }).filter(function(v){return v&&v!=="-"&&v!=="—"});
    }else values=src.map(previewUrl).filter(Boolean);
    if(!values.length){showPreviewStatus("所选字段没有可导出的地址");return}
    exportedCount=values.length;
    content=values.join("\n")+"\n";
  }
  downloadPreviewBlob(content,filename,type);
  clearMessage();
  showPreviewStatus("已导出 "+exportedCount.toLocaleString()+" 条");
}
function sortValueCompare(a,b){var na=Number(a),nb=Number(b);if(a!==""&&b!==""&&!isNaN(na)&&!isNaN(nb))return na<nb?-1:(na>nb?1:0);return a<b?-1:(a>b?1:0)}
function sortBy(col){
  exitPickMode();
  preview.sortAsc=preview.sortColumn!==col||!preview.sortAsc;
  preview.sortColumn=col;
  preview.rows.sort(function(a,b){
    var r=sortValueCompare(previewValue(a[col]),previewValue(b[col]));
    return preview.sortAsc?r:-r;
  });
  renderCurrentView();
}
var pickModeActive=false,pickModeAction="query";
function enterPickMode(mode){if(!preview.rows.length){showMessage("error","当前预览没有可选取的结果");return}if(pickModeActive)return;pickModeActive=true;pickModeAction=mode;var t=document.getElementById("resultsTable");t.classList.add("picking");var bId=mode==="filter"?"pickFilterBtn":"pickQueryBtn",b=document.getElementById(bId);if(b)b.classList.add("pick-active");t.addEventListener("click",pickTableClick,true);document.addEventListener("keydown",pickKeyHandler);showPreviewStatus(mode==="filter"?"不看：点击单元格排除该值，Esc 取消":"加入查询：点击单元格选取值加入查询，Esc 取消")}
function exitPickMode(){if(!pickModeActive)return;pickModeActive=false;var t=document.getElementById("resultsTable");if(t){t.classList.remove("picking");t.removeEventListener("click",pickTableClick,true)}["pickFilterBtn","pickQueryBtn"].forEach(function(id){var b=document.getElementById(id);if(b)b.classList.remove("pick-active")});document.removeEventListener("keydown",pickKeyHandler);showPreviewStatus(activeFilterStatusText(preview.view.length))}
function pickTableClick(e){if(!pickModeActive)return;var td=e.target.closest?e.target.closest("td"):null;if(!td)return;e.preventDefault();e.stopPropagation();var idx=td.cellIndex;if(idx<0||idx>=preview.columns.length)return;var field=preview.columns[idx],value=(field==="source"&&td.classList.contains("src-cell")?(td.getAttribute("title")||""):(td.textContent||"")).trim();exitPickMode();if(pickModeAction==="filter")addExclusion(field,value);else applyQueryPick(field,value)}
function pickKeyHandler(e){if(e.key==="Escape"){e.preventDefault();exitPickMode()}}
function applyQueryPick(field,value){
  var frag="",qf=mapQueryField(field,true);
  if(!qf){showPreviewStatus("该列不支持直接加入查询");return}
  if(searchFormProvider==="hunter"&&queryEditorSyntax==="hunter"&&QUERY_BOOL_FIELDS.has(qf)&&(value==="是"||value==="否"||value==="true"||value==="false")){
    var boolVal=(value==="是"||value==="true")?"true":"false";
    frag=(qf==="is_web"||qf==="icp.is_exception")?(qf+"="+boolVal):(qf+'="'+boolVal+'"');
  }else{
    if(searchFormProvider==="aggregate"&&!value){
      showPreviewStatus("该单元格为空，无法加入跨平台查询");return;
    }
    if(/[\r\n]/.test(value)){
      value=value.split(/\r?\n/).map(function(line){return line.trim()}).find(Boolean)||"";
    }
    value=value.replace(/[\x00-\x1f]+/g," ").trim();
    if(searchFormProvider==="aggregate"&&!value){
      showPreviewStatus("该单元格为空，无法加入跨平台查询");return;
    }
    if((field==="url"||field==="link")&&value){
      try{
        var parsedHost=new URL(/^[a-z][a-z0-9+.-]*:\/\//i.test(value)?value:("https://"+value)).hostname.replace(/^\[|\]$/g,"");
        if(parsedHost){
          value=parsedHost;
          if(/^(?:\d{1,3}\.){3}\d{1,3}$/.test(parsedHost)||parsedHost.indexOf(":")>-1)qf="ip";
        }
      }catch(_){}
    }
    if(searchFormProvider==="hunter"&&queryEditorSyntax==="hunter"&&(field==="component"||field==="ip_tag"||field==="asset_tag")&&value.indexOf(",")>-1){
      value=value.split(",")[0].trim();
    }
    if(searchFormProvider==="aggregate"&&(field==="domain"||(field==="url"&&qf!=="ip"))&&!/\.[A-Za-z]|[A-Za-z]\./.test(value)){
      showPreviewStatus("该域名值不支持跨平台 host 转换");return;
    }
    if(searchFormProvider==="aggregate"&&field==="country"){
      var code=COUNTRY_ZH_TO_CODE[value];
      if(code)value=code;
      else if(!/^[A-Za-z]{2}$/.test(value)){showPreviewStatus("该国家/地区暂无跨平台代码映射");return}
    }else if(searchFormProvider==="aggregate"&&field==="region"&&queryEditorSyntax==="fofa"){
      var enRegion=REGION_ZH_TO_EN[value];
      if(enRegion)value=enRegion;
      else if(/[\u4e00-\u9fff]/.test(value)){showPreviewStatus("该地区暂无 FOFA 英文名映射，可切换 Hunter 语法");return}
    }else if(searchFormProvider==="aggregate"&&field==="city"&&queryEditorSyntax==="fofa"){
      var enCity=CITY_ZH_TO_EN[value];
      if(enCity)value=enCity;
      else if(/[\u4e00-\u9fff]/.test(value)){showPreviewStatus("该城市暂无 FOFA 英文名映射，可切换 Hunter 语法");return}
    }
    frag=qf+"="+JSON.stringify(value);
  }
  var input=document.getElementById("queryInput"),cur=input.value.trim();
  if(!cur)input.value=frag;
  else if(/(&&|\|\|)\s*$/.test(cur))input.value=cur+" "+frag;
  else if(/\($/.test(cur))input.value=cur+frag;
  else input.value=(hasTopLevelOr(cur)?"("+cur+")":cur)+" && "+frag;
  autoResizeQueryInput();input.focus();
  if(document.getElementById("instantAutoQuery").checked)executeSearch();
}
function addExclusion(field,value){for(var i=0;i<preview.excluded.length;i++){if(preview.excluded[i].field===field&&preview.excluded[i].value===value)return}preview.excluded.push({field:field,value:value});renderCurrentView()}
function removeExclusion(index){exitPickMode();if(index<0||index>=preview.excluded.length)return;preview.excluded.splice(index,1);renderCurrentView()}
function renderExclusionChips(){var c=document.getElementById("exclusionChips");if(!c)return;var h="";preview.excluded.forEach(function(f,i){h+='<span class="exc-chip">不看 '+escHtml(displayColName(f.field))+'="'+escHtml(f.value)+'"<span class="exc-x" onclick="removeExclusion('+i+')">&times;</span></span>'});c.innerHTML=h}
function renderCurrentView(){
  preview.view=filteredPreviewRows();
  renderResults();
  renderExclusionChips();
  showPreviewStatus(activeFilterStatusText(preview.view.length));
}
function toggleSettings(e){if(e)e.stopPropagation();var p=document.getElementById("settingsPopup");p.classList.toggle("show");if(p.classList.contains("show")){previewCache.refresh()}}
function toggleLogoutItem(show){var b=document.getElementById("logoutBtn");if(b)b.style.display=show?"inline-flex":"none"}
function logoutWebAuth(){fetch("/api/auth/logout",{method:"POST"}).then(function(r){return r.json()}).then(function(){location.href="/"}).catch(function(){location.href="/"})}
function clearResults(){
  if(copyStatusTimer){clearTimeout(copyStatusTimer);copyStatusTimer=null}
  exitPickMode();
  preview=createPreviewState();
  previewTable.reset();
  renderExclusionChips();
  document.getElementById("resultsArea").style.display="none";
  document.getElementById("resultsTable").style.display="table";
  document.getElementById("emptyState").style.display="none";
  document.querySelector("#resultsTable thead").innerHTML="";
  document.querySelector("#resultsTable tbody").innerHTML="";
  renderAggregateErrors(null);
  setPreviewCacheSource("");
  updateLayout();
}
function updateShellHeight(){var header=document.querySelector(".header");if(header)document.documentElement.style.setProperty("--header-height",Math.ceil(header.getBoundingClientRect().height)+"px")}
function showAccountPane(provider){accountSession.popup.provider=provider;positionAccountPopup()}
function toggleAccountPopupDetails(){accountSession.popup.details=!accountSession.popup.details;positionAccountPopup()}
function positionAccountPopup(){
  var picker=document.getElementById("accountPicker");
  if(!picker.open)return;
  var popup=picker.querySelector(".account-popup"),trigger=picker.querySelector("summary");
  var viewport=document.documentElement,margin=14;
  var headerBottom=Math.ceil(document.querySelector(".header").getBoundingClientRect().bottom);
  var top=headerBottom+8,compact=viewport.clientHeight-top-margin<260;
  var both=accountSession.fofa.accounts.length&&accountSession.hunter.accounts.length;
  var layout=both?(viewport.clientWidth<552+2*margin?"tabs":"columns"):"single";
  if(!accountSession.selections[accountSession.popup.provider].accounts.length)accountSession.popup.provider=accountSession.fofa.accounts.length?"fofa":"hunter";
  popup.dataset.layout=layout;
  popup.dataset.provider=accountSession.popup.provider;
  popup.dataset.compact=String(compact);
  for(const state of Object.values(accountSession.selections)){
    document.getElementById(state.provider+"AccountTab").setAttribute("aria-pressed",String(state.provider===accountSession.popup.provider));
  }
  var hasDetails=layout==="tabs"?!!accountSession.selections[accountSession.popup.provider].scope:Object.values(accountSession.selections).some(function(state){return state.scope});
  var details=compact&&hasDetails&&accountSession.popup.details;
  popup.dataset.view=details?"details":"accounts";
  var toggle=document.getElementById("accountDetailsToggle");
  toggle.hidden=!compact||!hasDetails;
  toggle.textContent=details?"返回账号选择":"查看详情";
  var box=popup.getBoundingClientRect();
  popup.style.left=Math.max(margin,Math.min(trigger.getBoundingClientRect().left,viewport.clientWidth-box.width-margin))+"px";
  popup.style.top=Math.max(margin,Math.min(top,viewport.clientHeight-box.height-margin))+"px";
}
function updateLayout(){syncModeContent();updateShellHeight();positionAccountPopup();fitHistoryDropdown();fitResultsHeight()}
function shellBottom(){var shell=document.querySelector(".container");return shell?shell.getBoundingClientRect().bottom:window.innerHeight}
function fitResultsHeight(){var area=document.getElementById("resultsArea"),box=document.querySelector("#resultsArea .table-container");if(!area||!box||area.style.display==="none")return;var rect=box.getBoundingClientRect(),pad=window.innerWidth<=760?12:24,minH=window.innerHeight<560?120:180,loading=document.getElementById("queryLoading"),loadingH=loading&&!loading.hidden?loading.offsetHeight+12:0,available=shellBottom()-rect.top-pad-2-loadingH;box.style.maxHeight=Math.max(minH,available)+"px"}
function showMessage(type,text,showCancel){var info=type==="info",loading=document.getElementById("queryLoading"),feedback=document.getElementById("queryFeedback"),loadingText=document.getElementById("queryLoadingText"),cancelBtn=document.getElementById("cancelPreviewBtn");if(info){feedback.textContent="";feedback.hidden=true;loadingText.textContent=text;if(cancelBtn)cancelBtn.hidden=!showCancel;loading.hidden=false}else{loadingText.textContent="";if(cancelBtn)cancelBtn.hidden=true;loading.hidden=true;feedback.textContent=text;feedback.classList.toggle("error",type==="error");feedback.hidden=false}updateLayout()}
function clearMessage(){var loading=document.getElementById("queryLoading"),feedback=document.getElementById("queryFeedback"),loadingText=document.getElementById("queryLoadingText"),cancelBtn=document.getElementById("cancelPreviewBtn");loadingText.textContent="";if(cancelBtn)cancelBtn.hidden=true;loading.hidden=true;feedback.textContent="";feedback.hidden=true;updateLayout()}
function getHistory(){try{return JSON.parse(localStorage.getItem("fofa_query_history")||"[]")}catch(e){return[]}}
function saveHistory(history){localStorage.setItem("fofa_query_history",JSON.stringify(history))}
function getShowHistory(){try{return localStorage.getItem("fofa_show_history")!=="0"}catch(e){return true}}
function setShowHistory(v){try{localStorage.setItem("fofa_show_history",v?"1":"0")}catch(e){}}
function toggleShowHistory(el){setShowHistory(el.checked);if(!el.checked)closeHistorySuggestions()}
function historyMatchesQueryForm(item){
  var provider=item.provider||"fofa";
  return provider===searchFormProvider&&(item.syntax||provider)===queryEditorSyntax;
}
function addToHistory(query){try{var history=getHistory();history=history.filter(function(h){return h.query!==query||!historyMatchesQueryForm(h)});history.unshift({query:query,mode:currentMode,provider:searchFormProvider,syntax:queryEditorSyntax});if(history.length>50)history=history.slice(0,50);saveHistory(history)}catch(e){}}
function fitHistoryDropdown(){var dd=document.getElementById("historyDropdown");if(!dd||!dd.classList.contains("show"))return;var rect=dd.getBoundingClientRect(),minH=window.innerHeight<520?120:160,maxH=Math.max(minH,shellBottom()-rect.top-12);dd.style.maxHeight=Math.min(320,maxH)+"px"}
function renderHistorySuggestions(showAll){var dd=document.getElementById("historyDropdown"),input=document.getElementById("queryInput");if(!dd||!input)return false;if(!getShowHistory())return false;var q=showAll?"":input.value.trim().toLowerCase(),history=getHistory(),items=[];history.forEach(function(h,i){if(historyMatchesQueryForm(h)&&(!q||String(h.query||"").toLowerCase().indexOf(q)>-1))items.push({item:h,index:i})});historyVisibleItems=items.slice(0,20);historyActiveIndex=-1;if(!historyVisibleItems.length){closeHistorySuggestions();return false}var html="";historyVisibleItems.forEach(function(entry){var h=entry.item,ml=h.mode==="instant"?"即":(h.mode==="export"?"深":"批");html+='<div class="history-item" data-history-index="'+entry.index+'" onclick="insertHistory('+entry.index+')"><span class="query-text" title="'+escAttr(h.query)+'">['+ml+"] "+escHtml(h.query)+'</span><span class="history-actions"><button class="h-act del" onclick="event.stopPropagation();deleteHistory('+entry.index+')">删除</button></span></div>'});dd.innerHTML=html;dd.classList.add("show");fitHistoryDropdown();return true}
function closeHistorySuggestions(){var dd=document.getElementById("historyDropdown");if(dd){dd.classList.remove("show");dd.style.maxHeight="";dd.innerHTML=""}historyActiveIndex=-1;historyVisibleItems=[]}
function moveHistorySelection(step){if(!historyVisibleItems.length)return;historyActiveIndex=(historyActiveIndex+step+historyVisibleItems.length)%historyVisibleItems.length;document.querySelectorAll("#historyDropdown .history-item").forEach(function(el,i){el.classList.toggle("active",i===historyActiveIndex);if(i===historyActiveIndex)el.scrollIntoView({block:"nearest"})})}
function pickActiveHistory(){if(historyActiveIndex<0||!historyVisibleItems[historyActiveIndex])return false;insertHistory(historyVisibleItems[historyActiveIndex].index);return true}
function insertHistory(index){
  try{
    var entry=getHistory()[index];
    if(!entry)return;
    var mode=entry.mode||"instant";
    if(mode==="instant"&&!activeExport){
      var provider=entry.provider||"fofa",syntax=entry.syntax||(provider==="aggregate"?"fofa":provider);
      setInstantProvider(provider);
      setInstantSyntax(syntax===provider?"":syntax);
    }
    switchMode(mode);
    if(currentMode!==mode)return;
    var input=document.getElementById("queryInput");
    input.value=entry.query;
    autoResizeQueryInput();
    closeHistorySuggestions();
    input.focus();
  }catch(e){}
}
function deleteHistory(index){try{var history=getHistory();history.splice(index,1);saveHistory(history);renderHistorySuggestions()}catch(e){}}
document.addEventListener("click",function(e){
  if(!e.target.closest(".search-input-wrap"))closeHistorySuggestions();
  if(!e.target.closest(".settings-wrap"))document.getElementById("settingsPopup").classList.remove("show");
  if(!e.target.closest("#accountPicker"))document.getElementById("accountPicker").open=false;
});
var updatePolls=0;
function applyUpdateBadge(d){var el=document.getElementById("updateBadge");if(!el||!d||!d.update_available||!d.latest)return false;var url=String(d.url||"");if(url.indexOf("__GITHUB_URL__/releases/")!==0)return false;el.href=url;el.textContent="新版本 v"+d.latest;el.title="当前 v"+(d.current||"")+"，点击打开发布页";el.style.display="inline-block";updateLayout();return true}
function checkUpdate(){fetch("/api/update").then(function(r){return r.json()}).then(function(data){var d=(data&&data.data)||{};if(applyUpdateBadge(d))return;if(d.pending&&updatePolls<4){updatePolls++;setTimeout(checkUpdate,1500)}}).catch(function(){})}
function escHtml(str){var div=document.createElement("div");div.appendChild(document.createTextNode(str));return div.innerHTML}
function escAttr(str){return escHtml(str).replace(/"/g,'&quot;').replace(/'/g,'&#39;')}
</script>
</body>
</html>"""


def _preview_limits(provider: str) -> tuple[int, int]:
    """前端默认数量和服务端单源上限。聚合按两个来源中较小的上限取值。"""
    if provider == "fofa":
        return FOFA_PREVIEW_DEFAULT_SIZE, FOFA_PAGE_MAX_SIZE
    maximum = HUNTER_PREVIEW_MAX_SIZE
    if provider == "aggregate":
        maximum = min(maximum, FOFA_PAGE_MAX_SIZE)
    return HUNTER_PREVIEW_DEFAULT_SIZE, maximum


def _preview_size(value: object, provider: str) -> int:
    default, maximum = _preview_limits(provider)
    try:
        size = int(value)
    except (TypeError, ValueError, OverflowError):
        size = default
    return max(1, min(size, maximum))


def _preview_size_options(provider: str) -> str:
    default, maximum = _preview_limits(provider)
    sizes = {10, 20, 50, 100, 200, 500, 1000, 2000, 5000, default, maximum}
    return "".join(
        f'<option value="{size}"{" selected" if size == default else ""}>{size}</option>'
        for size in sorted(sizes) if size <= maximum
    )


def _hunter_time_range_options() -> str:
    return "".join(
        f'<option value="{html.escape(key, quote=True)}"'
        f'{" selected" if key == HUNTER_TIME_RANGE_DEFAULT else ""}>'
        f"{html.escape(label)}</option>"
        for key, label, _ in HUNTER_TIME_RANGES
    )


def render_web_html() -> str:
    return (
        WEB_HTML_TEMPLATE.replace("__APP_VERSION__", APP_VERSION)
        .replace("__GITHUB_URL__", GITHUB_URL)
        .replace(
            "__FIELD_CATEGORIES_JSON__",
            json.dumps(WEB_FIELD_CATEGORIES, ensure_ascii=False),
        )
        .replace(
            "__DEFAULT_FIELDS_JSON__",
            json.dumps(DEFAULT_FIELD_LIST, ensure_ascii=False),
        )
        .replace(
            "__HUNTER_FIELD_CATEGORIES_JSON__",
            json.dumps(HUNTER_FIELD_CATEGORIES, ensure_ascii=False),
        )
        .replace("__HUNTER_DEFAULT_FIELDS_JSON__", json.dumps(HUNTER_DEFAULT_FIELD_LIST))
        .replace(
            "__AGGREGATE_FIELD_CATEGORIES_JSON__",
            json.dumps(AGGREGATE_FIELD_CATEGORIES, ensure_ascii=False),
        )
        .replace("__AGGREGATE_DEFAULT_FIELDS_JSON__", json.dumps(AGGREGATE_DEFAULT_FIELD_LIST))
        .replace("__FOFA_PREVIEW_OPTIONS__", _preview_size_options("fofa"))
        .replace("__HUNTER_PREVIEW_OPTIONS__", _preview_size_options("hunter"))
        .replace("__AGGREGATE_PREVIEW_OPTIONS__", _preview_size_options("aggregate"))
        .replace("__HUNTER_TIME_RANGE_OPTIONS__", _hunter_time_range_options())
        .replace("__WEB_RULES_JSON__", json.dumps({
            "hunterPageSize": HUNTER_PAGE_MAX_SIZE,
            "hunterTimeRangeDefault": HUNTER_TIME_RANGE_DEFAULT,
            "httpsPorts": _URL_HTTPS_PORTS,
            "defaultPorts": _URL_DEFAULT_PORTS,
            "iconPairs": {
                "limit": _ICON_PAIR_LIMIT,
                "hashPattern": _ICON_HASH_RE.pattern,
                "md5Pattern": _ICON_MD5_RE.pattern,
            },
        }))
        .replace("__WEB_QUERY_FIELDS_JSON__", json.dumps(_web_query_fields(), separators=(",", ":")))
        .replace("__COUNTRY_ZH_TO_CODE_JSON__", json.dumps(_COUNTRY_ZH_TO_CODE, ensure_ascii=False))
        .replace("__REGION_ZH_TO_EN_JSON__", json.dumps(_REGION_ZH_TO_EN, ensure_ascii=False))
        .replace("__CITY_ZH_TO_EN_JSON__", json.dumps(_CITY_ZH_TO_EN, ensure_ascii=False))
    )


# ============ 配置相关 ============


def _app_config_dir() -> Path:
    """获取默认配置目录（账号配置与更新缓存所在）。

    Nuitka onefile 模式下，bootstrap 在子进程环境注入 `NUITKA_ONEFILE_DIRECTORY`，
    指向用户运行的原始可执行文件所在目录（解压出的临时目录不可用作配置目录，
    进程退出即清理）。优先使用它；普通 Python 脚本模式回退到 sys.argv[0]/__file__。

    注意：`NUITKA_ONEFILE_PARENT` 是 Nuitka 内部的进程 PID 标识
    （`GetCurrentProcessId()`/`getpid()`），不是路径，不可用作配置目录——
    v1.2.1 曾误用导致 config 被写入 `CWD\\<PID>\\config.json` 后丢失。
    """
    onefile_directory = os.environ.get("NUITKA_ONEFILE_DIRECTORY")
    if onefile_directory:
        return Path(onefile_directory).resolve()

    entry = Path(sys.argv[0] if sys.argv and sys.argv[0] else __file__).resolve()
    return entry.parent


def _is_official_fofa_url(url: str) -> bool:
    try:
        return urlparse(url).hostname in {"fofa.info", "en.fofa.info"}
    except ValueError:
        return False


def _preview_cache_scope(url: str, key: str, provider: str = "fofa") -> str:
    """浏览器缓存的账号标识；不向前端暴露 API Key。"""
    identity = [url.rstrip("/"), key]
    if provider != "fofa":
        identity.append(provider)
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()


def _config_text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


@dataclass(frozen=True)
class _ConfiguredAccount:
    name: str
    url: str
    key: str = field(repr=False)
    use_profile_name: bool
    provider: str = "fofa"

    @property
    def cache_scope(self) -> str:
        return _preview_cache_scope(self.url, self.key, self.provider)

    def make_client(self, account_id: str = "") -> FofaClient | HunterClient:
        if self.provider == "hunter":
            return HunterClient(self.url, self.key, account_name=self.name, account_id=account_id)
        return FofaClient(
            self.url,
            self.key,
            info_api=_detect_relay_info_api(self.url, self.key),
            account_name=self.name,
            account_id=account_id,
        )


def _parse_account(entry: dict, name: str, issues: list[str], prefix: str = "") -> Optional[_ConfiguredAccount]:
    """仅用字段位置报告凭据错误。"""
    provider = _config_text(entry.get("provider", "fofa")).lower()
    if provider not in {"fofa", "hunter"}:
        issues.append(f'{prefix}provider 需要填写 "fofa" 或 "hunter"')
        return None
    hunter = provider == "hunter"
    url = _config_text(entry.get("url", HUNTER_BASE_URL if hunter else ""))
    key = _config_text(entry.get("key"))
    try:
        parsed = urlparse(url)
        if (
            parsed.scheme not in {"https", "http"} or not parsed.hostname
            or any(char.isspace() for char in url) or any(char in url for char in "?#\\")
        ):
            example = HUNTER_BASE_URL if hunter else "https://fofa.info"
            issues.append(f"{prefix}url 需要填写完整的 HTTP 或 HTTPS 服务地址，例如 {example}")
            return None
        if parsed.port == 0:
            issues.append(f"{prefix}url 的端口需要在 1 到 65535 之间")
            return None
    except ValueError:
        issues.append(f"{prefix}url 的主机名或端口格式有误")
        return None
    if key in {"", _API_KEY_PLACEHOLDER, _HUNTER_KEY_PLACEHOLDER, "your-api-key", "your_fofa_api_key_here"}:
        service = "Hunter" if hunter else "FOFA"
        issues.append(f"{prefix}key 需要替换为你自己的 {service} API Key")
        return None
    use_profile_name = not name
    if use_profile_name:
        if hunter:
            name = "Hunter"
        else:
            name = "FOFA 官方" if _is_official_fofa_url(url) else parsed.hostname
    return _ConfiguredAccount(name, url, key, use_profile_name, provider)


def _parse_toml_accounts(data: dict, issues: list[str]) -> list[_ConfiguredAccount]:
    entries = data.get("accounts", [])
    if not isinstance(entries, list):
        issues.append("accounts 需要使用 [[accounts]] 配置账号")
        return []

    names = Counter(_config_text(entry.get("name")) for entry in entries if isinstance(entry, dict))
    accounts = []
    for index, entry in enumerate(entries):
        location = f"accounts[{index}]"
        if not isinstance(entry, dict):
            issues.append(f"{location} 需要使用 [[accounts]] 配置账号")
            continue
        if "enabled" in entry:
            issues.append(f"{location}.enabled：停用账号请注释整个 [[accounts]] 段")
            continue
        name = entry.get("name", "")
        if not isinstance(name, str):
            issues.append(f"{location}.name 需要填写文本")
            continue
        name = name.strip()
        if name and names[name] > 1:
            issues.append(f"{location}.name 重复，请为每个账号填写唯一的名称")
            continue
        account = _parse_account(entry, name, issues, f"{location}.")
        if account:
            accounts.append(account)
    return accounts


def _index_accounts(entries: list[_ConfiguredAccount]) -> dict[str, _ConfiguredAccount]:
    """有名账号按名称选择，无名账号按凭据选择，账号位置只区分重复的无名项。"""
    accounts = {}
    occurrences = Counter()
    for account in entries:
        if account.use_profile_name:
            scope = account.cache_scope
            occurrences[scope] += 1
            account_id = f"credentials:{scope}:{occurrences[scope]}"
        else:
            account_id = f"name:{account.name}"
        accounts[account_id] = account
    return accounts


def _config_error_location(error: ValueError, source: str) -> tuple[int, int]:
    if hasattr(error, "lineno"):
        return error.lineno, error.colno
    # Python 3.11–3.13 的 TOMLDecodeError 仅在消息末尾提供位置。
    match = re.search(r"\(at line (\d+), column (\d+)\)$", str(error))
    if match:
        return int(match[1]), int(match[2])
    return source.count("\n") + 1, len(source.rpartition("\n")[2]) + 1


@dataclass(frozen=True)
class _ConfigSnapshot:
    config_file: Path
    config_format: str
    config_template: str
    accounts: Mapping[str, _ConfiguredAccount]
    default_account_id: str
    issues: tuple[str, ...]
    web_auth_enabled: bool
    web_auth_secret: str = field(repr=False)
    web_auth_error: str
    instance_id: str
    revision: int
    icon_use_proxy: Optional[bool] = None
    icon_proxy: str = field(default="", repr=False)

    def web_auth_settings(self) -> tuple[bool, str, str]:
        return self.web_auth_enabled, self.web_auth_secret, self.web_auth_error

    def icon_settings(self) -> tuple[Optional[bool], str]:
        return self.icon_use_proxy, self.icon_proxy

    def account_status(
        self, account_name: Optional[str] = None, *, account_id: Optional[str] = None,
    ) -> tuple[Optional[_ConfiguredAccount], dict]:
        if account_name is not None and account_id is None:
            account_id = f"name:{account_name.strip()}"
        selected_id = self.default_account_id if account_id is None else account_id
        account = self.accounts.get(selected_id)
        service_url = ""
        if account:
            parsed = urlparse(account.url)
            service_url = parsed._replace(netloc=parsed.netloc.rsplit("@", 1)[-1]).geturl()
            service_url = _redact_sensitive(service_url, account.key, self.web_auth_secret)
        return account, {
            "configured": account is not None,
            "accounts": [
                {
                    "id": entry_id,
                    "name": entry.name,
                    "provider": entry.provider,
                    "use_profile_name": entry.use_profile_name,
                    "cache_scope": entry.cache_scope,
                }
                for entry_id, entry in self.accounts.items()
            ],
            "default_account": self.accounts[self.default_account_id].name if self.default_account_id else "",
            "default_account_id": self.default_account_id,
            "account_id": selected_id if account else "",
            "account_name": account.name if account else "",
            "account_use_profile_name": bool(account and account.use_profile_name),
            "account_missing": account_id is not None and account is None,
            "config_issues": list(self.issues),
            "provider": account.provider if account else "",
            "official": bool(account and account.provider == "fofa" and _is_official_fofa_url(account.url)),
            "service_url": service_url,
            "config_path": str(self.config_file),
            "config_format": self.config_format,
            "config_template": self.config_template,
            "config_instance": self.instance_id,
            "config_revision": self.revision,
            "web_auth_enabled": self.web_auth_enabled,
            "cache_scope": account.cache_scope if account else "",
        }


def _validate_icon_proxy_url(raw: str, *, allow_implicit_http: bool = False) -> str:
    """严格校验 HTTP(S) 代理地址，拒绝畸形端口、空白/控制字符与多余路径/参数。"""
    if any(ord(ch) < 32 or ch in "\r\n\t\x00" for ch in raw):
        raise ValueError("invalid proxy characters")
    candidate = raw.strip()
    if not candidate:
        return ""
    if any(ch.isspace() for ch in candidate) or any(ch in candidate for ch in "?#\\"):
        raise ValueError("invalid proxy characters")
    url_to_parse = candidate if ("://" in candidate or not allow_implicit_http) else f"http://{candidate}"
    parsed = urlparse(url_to_parse)
    port = parsed.port
    if (
        (parsed.scheme or "").lower() not in {"http", "https"}
        or not parsed.hostname
        or port == 0
        or parsed.params
        or parsed.query
        or parsed.fragment
        or parsed.path not in ("", "/")
    ):
        raise ValueError("invalid proxy url")
    return candidate


def _load_local_json(source: str) -> object:
    """旧版配置和 Web 请求共用显式嵌套限制，避免依赖各版本解码器的递归上限。"""
    def validate(value, depth=0):
        if depth > 64:
            raise ValueError("JSON nesting too deep")
        if isinstance(value, str):
            value.encode("utf-8")  # 拒绝转义序列产生的孤立代理码位
        elif isinstance(value, dict):
            for key, item in value.items():
                key.encode("utf-8")
                validate(item, depth + 1)
        elif isinstance(value, list):
            for item in value:
                validate(item, depth + 1)
        elif isinstance(value, float) and not math.isfinite(value):
            raise ValueError("Unexpected non-finite number")

    data = json.loads(source)
    validate(data)
    return data


class ConfigManager:

    def __init__(self, config_file: Optional[Path] = None):
        if config_file is None:
            config_dir = _app_config_dir()
            toml_path, json_path = config_dir / "config.toml", config_dir / "config.json"
            config_file = json_path if not os.path.lexists(toml_path) and os.path.lexists(json_path) else toml_path
        self.config_file = Path(os.path.abspath(Path(config_file).expanduser()))
        self._accounts: dict[str, _ConfiguredAccount] = {}
        self._default_account_id = ""
        self._account_issues: list[str] = []
        self._config_read_error = ""
        self.web_auth_enabled = False
        self.web_auth_secret = ""
        self._web_auth_error = ""
        self._icon_use_proxy: Optional[bool] = None
        self._icon_proxy: str = ""
        # None 表示尚未成功读取；文件身份也参与比较，识别原子替换。
        self._cache_key: Optional[tuple] = None
        self._load_lock = threading.Lock()
        self._instance_id = uuid.uuid4().hex
        self._snapshot_revision = 0

    @property
    def config_dir(self) -> Path:
        return self.config_file.parent

    @property
    def config_format(self) -> str:
        return "TOML" if self.config_file.suffix.lower() == ".toml" else "JSON"

    @property
    def config_template(self) -> str:
        return DEFAULT_CONFIG_TOML if self.config_format == "TOML" else LEGACY_CONFIG_JSON

    def ensure_exists(self) -> bool:
        try:
            # 新建时限制权限，不改动用户已有文件的访问权限。
            with open(self.config_file, "x", encoding="utf-8",
                      opener=lambda path, flags: os.open(path, flags, 0o600)) as file:
                file.write(self.config_template)
        except FileExistsError:
            return True
        except OSError:
            print(f"[!] 无法创建配置文件，请检查目录和权限：{self.config_file}", file=sys.stderr)
            return False
        print(f"[*] 已自动生成配置文件: {self.config_file}")
        print("[*] 请编辑配置文件，填入你的 FOFA API Key 后重试")
        return False

    def load(self, *, force: bool = False):
        with self._load_lock:
            self._reload(force)
        return self

    def snapshot(self, *, force: bool = False) -> _ConfigSnapshot:
        """在同一次加锁读取中绑定账号、诊断和鉴权。"""
        with self._load_lock:
            self._reload(force)
            # 同一实例内按加锁读取顺序编号；微秒可由 JavaScript 精确表示。
            self._snapshot_revision = max(self._snapshot_revision + 1, time.monotonic_ns() // 1000)
            auth_error = self._web_auth_error
            if self._cache_key is None:
                auth_error = self._config_read_error
            return _ConfigSnapshot(
                self.config_file,
                self.config_format,
                self.config_template,
                MappingProxyType(self._accounts),
                self._default_account_id,
                tuple(self.config_issues),
                self.web_auth_enabled,
                self.web_auth_secret,
                auth_error,
                self._instance_id,
                self._snapshot_revision,
                self._icon_use_proxy,
                self._icon_proxy,
            )

    def _reload(self, force: bool):
        """在锁内读取；缓存读盘前的状态，读盘期间的保存交给下次检查。"""
        source = ""
        try:
            st = self.config_file.stat()
            cache_key = (self.config_file, st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)
            if not force and cache_key == self._cache_key and not self._config_read_error:
                return
            source = self.config_file.read_text(encoding="utf-8-sig")
            data = tomllib.loads(source) if self.config_format == "TOML" else _load_local_json(source)
            if not isinstance(data, dict):
                self._report_read_error("配置文件顶层需要是 JSON 对象")
                return
        except (tomllib.TOMLDecodeError, json.JSONDecodeError) as error:
            line, column = _config_error_location(error, source)
            self._report_read_error(f"{self.config_format} 格式有误，请检查第 {line} 行、第 {column} 列")
            return
        except FileNotFoundError:
            self._report_read_error("配置文件不存在")
            return
        except OSError:
            self._report_read_error("无法读取配置文件，请检查路径和读取权限")
            return
        except UnicodeDecodeError:
            self._report_read_error("配置文件编码有误，请使用 UTF-8 保存")
            return
        except (ValueError, RecursionError):
            self._report_read_error(f"无法解析 {self.config_format} 配置，请检查字段值")
            return

        issues = []
        default_name = ""
        if self.config_format == "TOML":
            entries = _parse_toml_accounts(data, issues)
            if "accounts" not in data and ("url" in data or "key" in data):
                issues.append("url 和 key 需要写在 [[accounts]] 段内")
            default_name = _config_text(data.get("default_account"))
        else:
            entries = []
            if "accounts" in data and "url" not in data and "key" not in data:
                issues.append("JSON 只支持顶层 url 和 key，多账号请改用 config.toml")
            else:
                account = _parse_account(data, "", issues)
                if account:
                    entries.append(account)
        accounts = _index_accounts(entries)
        default_id = f"name:{default_name}"
        if default_id not in accounts:
            default_id = next(iter(accounts), "")
            if self.config_format == "TOML" and "default_account" in data:
                fallback = f"已使用「{accounts[default_id].name}」" if default_id else "当前没有可用账号"
                issues.append(f"default_account 指向的账号不可用，{fallback}")

        auth_issue = self._load_web_auth(data)
        self._web_auth_error = ""
        if auth_issue:
            message = f"{auth_issue}：{self.config_file}"
            if self.web_auth_enabled:
                message += "。当前沿用已生效的 Web 登录设置"
            else:
                self._web_auth_error = message
            issues.append(message)
        self._icon_use_proxy, self._icon_proxy = self._load_icon_config(data, issues)
        self._accounts = accounts
        self._default_account_id = default_id
        self._account_issues = issues
        self._config_read_error = ""
        self._cache_key = cache_key

    def _report_read_error(self, reason: str):
        message = f"{reason}：{self.config_file}"
        if self._cache_key is not None:
            message += "。当前沿用上一次成功读取的配置"
        if message != self._config_read_error:
            print(f"[警告] {message}", file=sys.stderr)
        self._config_read_error = message

    def _load_web_auth(self, data: dict) -> str:
        """校验鉴权设置；已启用的服务需要显式关闭。"""
        web_auth = data.get("web_auth", {})
        if not isinstance(web_auth, dict):
            return "web_auth 需要是配置表"
        enabled = web_auth.get("enabled", False)
        if not isinstance(enabled, bool):
            return "web_auth.enabled 需要填写布尔值 true 或 false"
        if self.web_auth_enabled and "enabled" not in web_auth:
            return "关闭 Web 登录请显式设置 web_auth.enabled = false"
        if self.web_auth_enabled and enabled and "secret" not in web_auth:
            return "已开启 Web 登录，缺少 web_auth.secret"
        secret = web_auth.get("secret", "")
        if not isinstance(secret, str):
            return "web_auth.secret 需要填写文本"
        if enabled and secret and secret.strip() in {"", "你的访问密钥", "请换成自己的访问密钥"}:
            return "web_auth.secret 不能只包含空白或使用示例密钥，请设置自己的密钥"
        self.web_auth_enabled = enabled
        self.web_auth_secret = secret
        return ""

    def _load_icon_config(self, data: dict, issues: list[str]) -> tuple[Optional[bool], str]:
        """校验可选 [icon] 代理配置；格式有误时记录提示并回退关闭（fail-closed）。"""
        icon_cfg = data.get("icon")
        if icon_cfg is None:
            return None, ""
        if not isinstance(icon_cfg, dict):
            issues.append("icon 需要是配置表")
            return False, ""
        use_proxy = icon_cfg.get("use_proxy")
        invalid = False
        if use_proxy is not None and not isinstance(use_proxy, bool):
            issues.append("icon.use_proxy 需要填写布尔值 true 或 false")
            invalid = True
        raw_proxy = icon_cfg.get("proxy", "")
        proxy_url = ""
        if not isinstance(raw_proxy, str):
            issues.append("icon.proxy 需要填写文本")
            invalid = True
        else:
            try:
                proxy_url = _validate_icon_proxy_url(raw_proxy)
            except ValueError:
                issues.append("icon.proxy 需要填写有效的 http:// 或 https:// 代理地址")
                invalid = True
        if invalid or use_proxy is False:
            return False, ""
        return use_proxy, proxy_url

    @property
    def config_issues(self) -> list[str]:
        return [self._config_read_error] if self._config_read_error else self._account_issues

    def is_valid(self) -> bool:
        return bool(self._accounts)

    def web_auth_settings(self) -> tuple[bool, str, str]:
        return self.snapshot().web_auth_settings()

    def icon_settings(self) -> tuple[Optional[bool], str]:
        return self.snapshot().icon_settings()

    def account_status(
        self, account_name: Optional[str] = None, *, account_id: Optional[str] = None,
    ) -> tuple[Optional[_ConfiguredAccount], dict]:
        return self.snapshot().account_status(account_name, account_id=account_id)

    def public_status(self, account_name: Optional[str] = None, *, account_id: Optional[str] = None) -> dict:
        return self.account_status(account_name, account_id=account_id)[1]

    def get_client(
        self, account_name: Optional[str] = None, *, account_id: Optional[str] = None,
    ) -> FofaClient | HunterClient | None:
        account, status = self.account_status(account_name, account_id=account_id)
        return account.make_client(status["account_id"]) if account else None


# ============ 更新检查 ============

# 启动时对照 GitHub Releases。失败（离线、超时、限流）静默跳过，不打断查询。
# 成功结果缓存 12 小时，失败缓存 1 小时，避免每次启动都访问网络。
UPDATE_CHECK_TIMEOUT = 3
UPDATE_CACHE_TTL = 12 * 60 * 60
UPDATE_FAIL_TTL = 60 * 60
UPDATE_RESPONSE_LIMIT = 256 * 1024
_UPDATE_CACHE_NAME = ".fofatoto_update.json"


@dataclass
class UpdateStatus:
    """一次版本检查的结果。ok=False 表示这次没拿到发布信息。"""

    current: str
    latest: Optional[str] = None
    url: Optional[str] = None
    update_available: bool = False
    checked_at: float = 0.0
    ok: bool = False

    def to_public(self) -> dict:
        show = self.update_available and bool(self.latest) and bool(self.url)
        return {
            "current": self.current,
            "latest": self.latest if show else None,
            "update_available": show,
            "url": self.url if show else None,
            "pending": False,
        }


def _empty_update_public(*, pending: bool = False) -> dict:
    return {
        "current": APP_VERSION,
        "latest": None,
        "update_available": False,
        "url": None,
        "pending": pending,
    }


def parse_version(value: str) -> Optional[tuple[int, ...]]:
    """解析 v1.2.3 / 1.2.3。预发布后缀与其他文本返回 None。"""
    if not isinstance(value, str):
        return None
    matched = re.fullmatch(r"[vV]?([0-9]{1,10}(?:\.[0-9]{1,10}){0,3})", value.strip())
    if not matched:
        return None
    return tuple(int(part) for part in matched.group(1).split("."))


def is_newer_version(latest: str, current: str) -> bool:
    new = parse_version(latest)
    old = parse_version(current)
    if new is None or old is None:
        return False
    width = max(len(new), len(old))
    new = new + (0,) * (width - len(new))
    old = old + (0,) * (width - len(old))
    return new > old


def _github_release_api() -> Optional[str]:
    parsed = urlparse(GITHUB_URL)
    if parsed.scheme != "https" or parsed.netloc.lower() != "github.com":
        return None
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) != 2:
        return None
    owner, repo = parts
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", owner):
        return None
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", repo):
        return None
    return f"https://api.github.com/repos/{owner}/{repo}/releases/latest"


def _trusted_release_url(tag: str, html_url: str) -> str:
    """只接受本仓库 releases 下的 https 链接，其余回退到 tag 页。"""
    base = GITHUB_URL.rstrip("/")
    prefix = base + "/releases/"
    candidate = html_url.strip() if isinstance(html_url, str) else ""
    if candidate.startswith(prefix) and not any(ch in candidate for ch in ' \t\r\n\\<>"\''):
        return candidate
    safe_tag = tag.strip()
    if parse_version(safe_tag) is not None:
        if not safe_tag.lower().startswith("v"):
            safe_tag = "v" + safe_tag
        return f"{base}/releases/tag/{safe_tag}"
    return f"{base}/releases"


def _read_limited(resp, limit: int) -> Optional[bytes]:
    chunks: list[bytes] = []
    total = 0
    while total <= limit:
        part = resp.read(min(65536, limit - total + 1))
        if not part:
            break
        chunks.append(part)
        total += len(part)
        if total > limit:
            return None
    return b"".join(chunks)


def fetch_latest_release(timeout: float = UPDATE_CHECK_TIMEOUT) -> Optional[tuple[str, str]]:
    """请求 GitHub latest release。返回 (version, url)；任何失败返回 None。"""
    api = _github_release_api()
    if not api:
        return None
    req = urllib.request.Request(
        api,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"fofatoto/{APP_VERSION}",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = _read_limited(resp, UPDATE_RESPONSE_LIMIT)
    except urllib.error.HTTPError as exc:
        try:
            exc.close()
        except Exception:
            pass
        return None
    except Exception:
        return None
    if not raw:
        return None
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("draft") or payload.get("prerelease"):
        return None
    tag = payload.get("tag_name")
    if not isinstance(tag, str):
        return None
    version = parse_version(tag.strip())
    if version is None:
        return None
    latest = ".".join(str(part) for part in version)
    html_url = payload.get("html_url")
    url = _trusted_release_url(tag.strip(), html_url if isinstance(html_url, str) else "")
    return latest, url


def _update_cache_file() -> Path:
    return _app_config_dir() / _UPDATE_CACHE_NAME


def _cache_ttl(ok: bool) -> float:
    return UPDATE_CACHE_TTL if ok else UPDATE_FAIL_TTL


def _update_cache_fresh(checked_at: float, ok: bool, now: float) -> bool:
    return -120 <= now - checked_at < _cache_ttl(ok)


def _status_from_mapping(data: dict, now: float) -> Optional[UpdateStatus]:
    if not isinstance(data, dict):
        return None
    try:
        checked_at = float(data.get("checked_at"))
    except (TypeError, ValueError, OverflowError):
        return None
    ok = bool(data.get("ok"))
    if not _update_cache_fresh(checked_at, ok, now):
        return None
    latest = data.get("latest") if ok else None
    url = data.get("url") if ok else None
    if ok and (not isinstance(latest, str) or parse_version(latest) is None):
        return None
    if url is not None and not isinstance(url, str):
        return None
    available = bool(latest) and is_newer_version(str(latest), APP_VERSION)
    if available:
        url = _trusted_release_url(f"v{latest}", url or "")
    else:
        url = None
    return UpdateStatus(
        current=APP_VERSION,
        latest=latest if available else None,
        url=url,
        update_available=available,
        checked_at=checked_at,
        ok=ok,
    )


def _read_disk_cache(now: float) -> Optional[UpdateStatus]:
    try:
        data = json.loads(_update_cache_file().read_text(encoding="utf-8"))
    except Exception:
        return None
    return _status_from_mapping(data, now)


def _write_disk_cache(status: UpdateStatus) -> None:
    payload = {
        "checked_at": status.checked_at,
        "ok": status.ok,
        "latest": status.latest,
        "url": status.url,
    }
    try:
        _update_cache_file().write_text(
            json.dumps(payload, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception:
        return


def _print_update_notice(status: UpdateStatus) -> None:
    if not status.update_available or not status.latest or not status.url:
        return
    print(
        f"{YELLOW}[*] 发现新版本 v{status.latest}（当前 v{status.current}）: {status.url}{RESET}"
    )


class _UpdateChecker:
    """进程内共用一次后台检查，磁盘、网络和终端输出均在锁外执行。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._status: UpdateStatus | None = None
        self._thread: threading.Thread | None = None
        self._announce = False
        self._forced_off = False

    def suppress(self) -> None:
        with self._lock:
            self._forced_off = True

    def disabled(self) -> bool:
        with self._lock:
            if self._forced_off:
                return True
        return os.environ.get("FOFATOTO_NO_UPDATE_CHECK", "").strip().lower() in {
            "1", "true", "yes", "on",
        }

    def _fresh_status(self) -> UpdateStatus | None:
        now = time.time()
        with self._lock:
            status = self._status
            if status and _update_cache_fresh(status.checked_at, status.ok, now):
                return status
        loaded = _read_disk_cache(now)
        with self._lock:
            # 读盘期间后台检查可能已写入新结果。
            if self._status is not status:
                return self._status
            if loaded is not None:
                self._status = loaded
            return loaded

    def _fetch_and_store(self) -> UpdateStatus:
        checked_at = time.time()
        found = fetch_latest_release(UPDATE_CHECK_TIMEOUT)
        if not found:
            status = UpdateStatus(current=APP_VERSION, checked_at=checked_at, ok=False)
        else:
            latest, url = found
            status = UpdateStatus(
                current=APP_VERSION,
                latest=latest,
                url=url,
                update_available=is_newer_version(latest, APP_VERSION),
                checked_at=checked_at,
                ok=True,
            )
        with self._lock:
            self._status = status
        _write_disk_cache(status)
        return status

    def _start_async(self, *, announce: bool) -> None:
        with self._lock:
            if self._thread is not None:
                self._announce |= announce
                return
            thread = threading.Thread(target=self._worker, name="fofatoto-update", daemon=True)
            self._thread = thread
            self._announce = announce
        try:
            thread.start()
        except Exception:
            self._finish_check()
            raise

    def _finish_check(self) -> bool:
        with self._lock:
            announce = self._announce
            self._thread = None
            self._announce = False
            return announce

    def _worker(self) -> None:
        try:
            status = self._fetch_and_store()
        finally:
            announce = self._finish_check()
        if announce:
            _print_update_notice(status)

    def announce(self, *, blocking: bool) -> None:
        """CLI 阻塞检查；Web 启动后后台检查并在有新版本时打印一行。"""
        try:
            if self.disabled():
                return
            cached = self._fresh_status()
            if cached is not None:
                _print_update_notice(cached)
                return
            if not blocking:
                self._start_async(announce=True)
                return
            _print_update_notice(self._fetch_and_store())
        except Exception:
            return

    def snapshot(self) -> dict:
        """Web `/api/update` 的载荷。缓存未命中时后台检查，并标记 pending。"""
        try:
            if self.disabled():
                return _empty_update_public()
            cached = self._fresh_status()
            if cached is not None:
                return cached.to_public()
            self._start_async(announce=False)
            return _empty_update_public(pending=True)
        except Exception:
            return _empty_update_public()


_update_checker = _UpdateChecker()


def suppress_update_check() -> None:
    _update_checker.suppress()


def update_check_disabled() -> bool:
    return _update_checker.disabled()


def announce_update(*, blocking: bool) -> None:
    _update_checker.announce(blocking=blocking)


def snapshot_update() -> dict:
    return _update_checker.snapshot()


# ============ FOFA API 相关 ============


@dataclass
class FofaResult:
    """单条查询结果"""

    host: str = ""
    ip: str = ""
    port: str = ""
    protocol: str = ""
    domain: str = ""
    title: str = ""
    server: str = ""
    country: str = ""
    city: str = ""
    lastupdatetime: str = ""
    asn: str = ""
    org: str = ""
    os: str = ""
    icp: str = ""
    jarm: str = ""
    header: str = ""
    banner: str = ""
    cert: str = ""
    product: str = ""
    product_category: str = ""
    version: str = ""
    cname: str = ""
    latitude: str = ""
    longitude: str = ""
    region: str = ""
    country_name: str = ""
    base_protocol: str = ""
    link: str = ""
    _extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        # 浅拷贝即可（字段均为 str/dict，后续不改写 _extra 本身），
        # 避免 asdict() 递归深拷贝拖慢大批量导出
        result = dict(self.__dict__)
        result.update(self._extra)
        for key in list(result.keys()):
            if key.startswith("_"):
                del result[key]
                continue
            if result[key] == "" and key not in self._extra:
                del result[key]
        return result


# ============ 字段清单（单一来源） ============

# 全部已知 FOFA 字段，顺序同 FofaResult 声明序（决定默认导出列序）。
# 新增 FOFA 字段时只需两处：FofaResult 加字段 + WEB_FIELD_CATEGORIES 归类，
# 模块加载时校验两份清单一致，其余引用方（API 解析/导出/Web UI）自动生效。
ALL_FIELD_NAMES: list[str] = [
    name for name in FofaResult.__dataclass_fields__ if name != "_extra"
]
# search() 解析 API 返回时的已知字段快速判断
KNOWN_FIELDS: frozenset[str] = frozenset(ALL_FIELD_NAMES)
# 本地自定义字段：FOFA API 不提供，url 由 host/ip/port/protocol 本地拼接
CUSTOM_FIELDS: frozenset[str] = frozenset({"url"})


def _validate_web_field_categories() -> None:
    """校验 Web 字段分组与字段全集一一对应，防止多处清单漂移。"""
    listed = [f for cat in WEB_FIELD_CATEGORIES for f in cat["fields"]]
    expected = KNOWN_FIELDS | CUSTOM_FIELDS
    if len(listed) != len(set(listed)) or set(listed) != expected:
        missing = sorted(expected - set(listed))
        extra = sorted(set(listed) - expected)
        duplicated = sorted({f for f in listed if listed.count(f) > 1})
        raise ValueError(
            "WEB_FIELD_CATEGORIES 与 FofaResult 字段全集不一致："
            f"缺失={missing} 多余={extra} 重复={duplicated}"
        )
    agg_listed = [f for cat in AGGREGATE_FIELD_CATEGORIES for f in cat["fields"]]
    agg_expected = set(AGGREGATE_FIELD_MAP)
    if len(agg_listed) != len(set(agg_listed)) or set(agg_listed) != agg_expected:
        raise ValueError("AGGREGATE_FIELD_CATEGORIES 与 AGGREGATE_FIELD_MAP 不一致")
    for column, (fofa_col, hunter_col) in AGGREGATE_FIELD_MAP.items():
        if not (fofa_col or hunter_col):
            raise ValueError(f"AGGREGATE_FIELD_MAP[{column!r}] 缺少平台字段映射")
        if (fofa_col and fofa_col not in KNOWN_FIELDS) or (hunter_col and hunter_col not in HUNTER_FIELD_NAMES):
            raise ValueError(f"AGGREGATE_FIELD_MAP[{column!r}] 包含未知平台字段: {(fofa_col, hunter_col)}")


_validate_web_field_categories()


# 进度事件协议：search_all_efficient 经 progress_callback 发出的 dict 的 event 名。
# 生产端（FofaClient）与消费端（CLI 控制台回调、Web 任务回调）共用同一份
# 协议，收敛为常量防止两端字符串拼写漂移。
EVENT_NO_MATCH = "no_match"
EVENT_INIT = "init"
EVENT_PROGRESS = "progress"
EVENT_TARGET_REACHED = "target_reached"
EVENT_RETRY = "retry"
EVENT_ERROR_PARTIAL = "error_partial"
EVENT_INTERRUPTED = "interrupted"
EVENT_DONE = "done"


class FofaAPIError(Exception):
    """保留原异常接口，供 FOFA 和 Hunter 客户端共同使用。"""


class FofaQueryBlocked(FofaAPIError):
    """费用或权限限制，当前任务不得重试或继续下一个批量目标。"""


class InvalidResponseError(FofaAPIError):
    """平台响应无法解析为约定的结果。"""


class QueryConversionError(ValueError):
    """输入语法有误或目标平台缺少等价条件。"""


class ErrorKind(StrEnum):
    BLOCKED = "blocked"
    PROVIDER = "provider"
    INVALID_RESPONSE = "invalid_response"
    CONVERSION = "conversion"
    ACCOUNT = "account"
    INVALID_INPUT = "invalid_input"
    INTERNAL = "internal"


@dataclass(frozen=True, slots=True)
class QueryError:
    """可传递的错误只保存类别与脱敏文案，不持有异常、客户端或配置。"""

    kind: ErrorKind
    message: str

    @classmethod
    def capture(cls, error: object, *secrets: str, kind: ErrorKind | None = None) -> QueryError:
        if isinstance(error, cls):
            kind, error = error.kind, error.message
        elif isinstance(error, FofaQueryBlocked):
            kind = ErrorKind.BLOCKED
        elif isinstance(error, InvalidResponseError):
            kind = ErrorKind.INVALID_RESPONSE
        elif isinstance(error, QueryConversionError):
            kind = ErrorKind.CONVERSION
        elif kind is None:
            if isinstance(error, FofaAPIError):
                kind = ErrorKind.PROVIDER
            elif isinstance(error, (ValueError, str)):
                kind = ErrorKind.INVALID_INPUT
            else:
                kind = ErrorKind.INTERNAL
        return cls(kind, _redact_sensitive(error, *secrets) or "查询失败")

    @property
    def stops_batch(self) -> bool:
        return self.kind is ErrorKind.BLOCKED

    def cli_message(self) -> str:
        api_errors = (ErrorKind.PROVIDER, ErrorKind.BLOCKED, ErrorKind.INVALID_RESPONSE)
        label = "API 错误" if self.kind in api_errors else "错误"
        return f"{label}: {self.message}"


_Row = TypeVar("_Row", FofaResult, dict)


@dataclass
class SearchStats(Generic[_Row]):
    """一次成功或部分成功的查询。零行仍是有效结果，失败由 QueryError 表达。"""

    total: int = 0
    unique_ips: int = 0
    results: list[_Row] = field(default_factory=list)
    total_quota_used: int = 0
    partial: bool = False
    partial_error: str = ""
    consume_quota: Optional[int] = None
    consume_quota_text: str = ""
    rest_quota_text: str = ""
    partial_kind: ErrorKind | None = None

    def mark_partial(self, issue: QueryError) -> None:
        self.partial = True
        self.partial_error = issue.message
        self.partial_kind = issue.kind

    def issue(self, provider: str, *secrets: str) -> QueryError | None:
        if not self.partial_error:
            return None
        # 兼容旧调用方只传 partial_error 的约定。部分完成也允许没有错误文案。
        kind = self.partial_kind or (ErrorKind.BLOCKED if provider == "fofa" else ErrorKind.PROVIDER)
        return QueryError.capture(self.partial_error, *secrets, kind=kind)

    def quota_payload(self) -> dict:
        fields = {}
        if self.consume_quota is not None:
            fields["consume_quota"] = self.consume_quota
        if self.consume_quota_text:
            fields["consume_quota_text"] = self.consume_quota_text
        if self.rest_quota_text:
            fields["rest_quota_text"] = self.rest_quota_text
        return fields


_BatchOutcome = SearchStats[FofaResult] | QueryError


@dataclass
class BatchResult:
    """CLI 与 Web 共用的 FOFA 批量统计。成功零行仍计作完成一个目标。"""

    results: list[FofaResult] = field(default_factory=list)
    completed_count: int = 0
    failed_count: int = 0
    total_quota_used: int = 0
    partial: bool = False
    blocked: QueryError | None = None

    def record(self, outcome: _BatchOutcome, *secrets: str) -> None:
        if isinstance(outcome, QueryError):
            self.failed_count += 1
            issue = outcome
        else:
            self.completed_count += 1
            self.results.extend(outcome.results)
            self.total_quota_used += outcome.total_quota_used
            self.partial = self.partial or outcome.partial
            issue = outcome.issue("fofa", *secrets)
        if issue and issue.stops_batch:
            self.blocked = issue
        if self.completed_count and self.failed_count:
            self.partial = True

    @property
    def all_failed(self) -> bool:
        return self.failed_count > 0 and self.completed_count == 0


# ============ 即时预览语法转换 ============

@dataclass(frozen=True)
class _QueryField:
    fofa: str
    hunter: str
    hunter_aliases: tuple[str, ...] = ()
    value_type: str = "text"


# 查询字段与 API 返回列各自独立。Hunter 旧语法作为输入别名，
# 转到 Hunter 时统一生成官方文档中的新写法。
_QUERY_FIELDS = (
    _QueryField("ip", "ip", value_type="ip"),
    _QueryField("port", "ip.port", ("port",), "port"),
    _QueryField("domain", "domain.suffix", ("domain_suffix",)),
    _QueryField("host", "domain", value_type="hostname_fragment"),
    _QueryField("is_domain", "is_domain", value_type="boolean"),
    _QueryField("title", "web.title", ("title",)),
    _QueryField("header", "header"),
    _QueryField("server", "header.server", ("server",)),
    _QueryField("status_code", "header.status_code", ("status_code",), "status"),
    _QueryField("protocol", "protocol"),
    _QueryField("base_protocol", "protocol.transport", ("base_protocol",)),
    _QueryField("banner", "protocol.banner"),
    _QueryField("os", "ip.os", ("os",)),
    _QueryField("asn", "as.number", ("asn",), "asn"),
    _QueryField("org", "as.org", ("as_org",)),
    _QueryField("country", "ip.country", ("country",), "country"),
    _QueryField("region", "ip.province", ("province",), "region"),
    _QueryField("city", "ip.city", ("city",), "city"),
    _QueryField("icp", "icp.number", ("icp", "icp_number")),
    _QueryField("cname", "cname_target"),
    _QueryField("jarm", "tls-jarm.hash"),
    _QueryField("cert", "cert"),
    _QueryField("cert.sn", "cert.serial_number"),
    _QueryField("cert.domain", "cert.subject.suffix"),
    _QueryField("cert.subject", "cert.subject"),
    _QueryField("cert.subject.org", "cert.subject_org", ("cert.subject.org",)),
    _QueryField("cert.issuer", "cert.issuer"),
    _QueryField("cert.issuer.org", "cert.issuer_org", ("cert.issuer.org",)),
    _QueryField("cert.is_expired", "cert.is_expired", value_type="boolean"),
    _QueryField("is_ipv6", "is_ipv6", value_type="boolean"),
    _QueryField("icon_hash", "web.icon", ("icon",), "icon"),
)
_QUERY_FIELDS_BY_SYNTAX = {
    "fofa": {field.fofa: field for field in _QUERY_FIELDS},
    "hunter": {name: field for field in _QUERY_FIELDS for name in (field.hunter, *field.hunter_aliases)},
}
_QUERY_SYNTAX_NAMES = {"fofa": "FOFA", "hunter": "Hunter"}
_QUERY_FIELD_NOTES = {
    ("fofa", "body"): "两个平台的网页正文采集口径不同，请使用平台原生正文语法",
    ("hunter", "body"): "两个平台的网页正文采集口径不同，请使用平台原生正文语法",
    ("hunter", "web.body"): "Hunter 的 web.body 使用渲染后的正文，请使用 Hunter 原生语法",
    ("hunter", "web.body_raw"): "Hunter 的 web.body_raw 匹配原始响应，请使用 Hunter 原生语法",
    ("fofa", "app"): "两个平台的组件指纹命名体系不同，请使用平台原生语法或拆分为 header/title 条件",
    ("fofa", "product"): "两个平台的组件指纹命名体系不同，请使用平台原生语法或拆分为 header/title 条件",
    ("fofa", "product.version"): "两个平台的组件版本命名体系不同，请使用平台原生语法",
    ("fofa", "category"): "FOFA 的 category 分类体系与 Hunter 不同，请使用平台原生查询",
    ("fofa", "fid"): "FOFA 站点指纹 fid 与 Hunter 指纹体系不同，请使用平台原生查询",
    ("fofa", "fidv2"): "FOFA 站点指纹 fidv2 与 Hunter 指纹体系不同，请使用平台原生查询",
    ("fofa", "cname_domain"): "Hunter 仅支持 cname_target（完整别名目标），不支持按 CNAME 根域名 cname_domain 查询",
    ("fofa", "type"): "Hunter 请改用 is_web=true 或 is_web=false 过滤资产类型",
    ("fofa", "cert.is_valid"): "FOFA 的 cert.is_valid（证书有效性）与 Hunter 的 cert.is_trust（证书可信）并不完全等价，请使用平台原生查询",
    ("fofa", "port_size"): "FOFA 独立 IP 端口数量语法 port_size 与 Hunter 的 ip.port_count 语义不同，请使用平台原生查询",
    ("fofa", "port_size_gt"): "FOFA 独立 IP 端口数量语法 port_size_gt 与 Hunter 的 ip.port_count 语义不同，请使用平台原生查询",
    ("fofa", "port_size_lt"): "FOFA 独立 IP 端口数量语法 port_size_lt 与 Hunter 的 ip.port_count 语义不同，请使用平台原生查询",
    ("fofa", "tls.ja3s"): "Hunter 暂无等价的 tls.ja3s 查询语法，请使用 FOFA 原生查询",
    ("fofa", "tls.version"): "Hunter 暂无等价的 tls.version 查询语法，请使用 FOFA 原生查询",
    ("hunter", "app"): "两个平台的组件指纹命名体系不同，请使用平台原生语法或拆分为 header/title 条件",
    ("hunter", "app.name"): "两个平台的组件指纹命名体系不同，请使用平台原生语法或拆分为 header/title 条件",
    ("hunter", "app.type"): "Hunter 组件分类 app.type 与 FOFA 的 category 分类体系不同，请使用平台原生查询",
    ("hunter", "app.vendor"): "FOFA 暂无等价的组件厂商 app.vendor 语法，请使用 Hunter 原生查询",
    ("hunter", "app.version"): "两个平台的组件版本命名体系不同，请使用平台原生语法",
    ("hunter", "icp.name"): "FOFA 不支持按备案企业名称查询，可改用 icp 备案号或仅查 Hunter",
    ("hunter", "ip.tag"): "FOFA 暂无完全等价的 ip.tag 标签体系，请使用 Hunter 原生查询",
    ("hunter", "web.tag"): "FOFA 暂无完全等价的 web.tag 标签体系，请使用 Hunter 原生查询",
    ("hunter", "ip.isp"): "FOFA 暂无独立的运营商字段（可尝试 org），请使用 Hunter 原生查询",
    ("hunter", "ip.port_count"): "Hunter 的 ip.port_count 与 FOFA 独立 IP 端口数语法语义不同，请使用平台原生查询",
    ("hunter", "port_count"): "Hunter 的 port_count 与 FOFA 独立 IP 端口数语法语义不同，请使用平台原生查询",
    ("hunter", "has_cname"): "FOFA 暂无等价的 has_cname 布尔条件，可用 cname!=\"\" 近似或仅查 Hunter",
    ("hunter", "has_mx"): "FOFA 暂无等价的 has_mx 条件，请使用 Hunter 原生查询",
    ("hunter", "mx_target"): "FOFA 暂无等价的 mx_target 条件，请使用 Hunter 原生查询",
    ("fofa", "after"): "Hunter 接口时间过滤使用 start_time/end_time 时间窗口（可在设置中切换），具体日期条件请使用平台原生查询",
    ("fofa", "before"): "Hunter 接口时间过滤使用 start_time/end_time 时间窗口（可在设置中切换），具体日期条件请使用平台原生查询",
    ("hunter", "after"): "Hunter 接口时间过滤使用 start_time/end_time 时间窗口（可在设置中切换），具体日期条件请使用平台原生查询",
    ("hunter", "before"): "Hunter 接口时间过滤使用 start_time/end_time 时间窗口（可在设置中切换），具体日期条件请使用平台原生查询",
    ("hunter", "cert.is_trust"): "Hunter 的 cert.is_trust（证书可信）与 FOFA 的 cert.is_valid 并不完全等价，请使用平台原生查询",
    ("hunter", "cert.sha-1"): "FOFA 暂无等价的 cert.sha-1 查询语法，请使用 Hunter 原生查询",
    ("hunter", "cert.sha-256"): "FOFA 暂无等价的 cert.sha-256 查询语法，请使用 Hunter 原生查询",
    ("hunter", "cert.sha256"): "FOFA 暂无等价的 cert.sha-256 查询语法，请使用 Hunter 原生查询",
    ("hunter", "cert.sha-md5"): "FOFA 暂无等价的 cert.sha-md5 查询语法，请使用 Hunter 原生查询",
    ("hunter", "is_web"): "FOFA 暂无完全等价的 is_web 条件，可改用 protocol 过滤或仅查 Hunter",
}
_ICON_PAIR_LIMIT = 32
# 浏览器用相同的 ASCII 模式构造整串匹配，保持 Python 和 JS 正则兼容。
_ICON_HASH_RE = re.compile(r"-?[0-9]{1,12}")
_ICON_MD5_RE = re.compile(r"[0-9a-fA-F]{32}")


def _web_query_fields() -> dict:
    """界面单独指定可用列和语义，目标语法只取转换器的规范字段名。"""
    def pair(name: str) -> dict[str, str]:
        rule = _QUERY_FIELDS_BY_SYNTAX["fofa"][name]
        return {"fofa": rule.fofa, "hunter": rule.hunter}

    # 拖入 domain 字段统一按主域名（FOFA domain / Hunter domain.suffix）拼接；
    # Hunter 与聚合结果的 domain 列保存完整站点域名，点选单元格加入查询时单独通过 pick 覆盖为主机名。
    common = (
        "ip", "port", "protocol", "base_protocol", "title", "server", "os",
        "header", "banner", "cert", "org", "icp", "country", "region", "city",
    )
    fofa = {name: pair(name) for name in (*common, "host", "domain", "asn", "jarm", "cname")}
    fofa["url"] = fofa["link"] = pair("host")
    fofa.update({"product": {"fofa": "product"}, "product_category": {"fofa": "category"}})

    aggregate = {name: pair(name) for name in (*common, "domain", "status_code")}
    aggregate["url"] = pair("host")

    hunter_columns = {
        "ip": "ip", "port": "port", "domain": "domain", "url": "host",
        "protocol": "protocol", "base_protocol": "base_protocol", "web_title": "title",
        "status_code": "status_code", "header_server": "server", "header": "header",
        "banner": "banner", "os": "os", "as_org": "org", "country": "country",
        "province": "region", "city": "city", "number": "icp", "ssl_certificate": "cert",
    }
    hunter = {column: pair(name) for column, name in hunter_columns.items()}
    native = {
        "is_web": "is_web", "component": "app.name", "ip_tag": "ip.tag",
        "asset_tag": "web.tag", "isp": "ip.isp",
        "company": "icp.name", "icp_exception": "icp.is_exception", "cert_sha256": "cert.sha-256",
    }
    hunter.update({column: {"hunter": name} for column, name in native.items()})
    pick = {
        "hunter": {"domain": pair("host")},
        "aggregate": {"domain": pair("host")},
    }
    booleans = {"is_web", "icp.is_exception"}
    for rule in _QUERY_FIELDS:
        if rule.value_type == "boolean":
            booleans.update((rule.fofa, rule.hunter))
    return {"fofa": fofa, "hunter": hunter, "aggregate": aggregate, "pick": pick, "booleans": sorted(booleans)}


def _normalize_icon_pairs(raw: object) -> tuple[dict[str, str], dict[str, str]]:
    if raw is None:
        return {}, {}
    if not isinstance(raw, dict):
        raise QueryConversionError("图标指纹映射格式无效")
    fofa_to_hunter: dict[str, str] = {}
    hunter_to_fofa: dict[str, str] = {}
    for idx, (fofa_hash, hunter_md5) in enumerate(raw.items()):
        if idx >= _ICON_PAIR_LIMIT:
            break
        if not isinstance(fofa_hash, str) or not isinstance(hunter_md5, str):
            continue
        fh, hm = fofa_hash.strip(), hunter_md5.strip().lower()
        if _ICON_HASH_RE.fullmatch(fh) and _ICON_MD5_RE.fullmatch(hm):
            fofa_to_hunter[fh] = hm
            hunter_to_fofa[hm] = fh
    return fofa_to_hunter, hunter_to_fofa
_QUERY_FIELD_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]*")
_QUERY_COMPARISON = re.compile(r"!==|==|!=|\*=|~=|>=|<=|[=<>]")
_QUERY_BARE_VALUE = re.compile(r"[\w./:@%+-]+")
_QUERY_HOSTNAME_FRAGMENT = re.compile(r"\.?[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.?")
_QUERY_NUMBER_RANGES = {"port": (0, 65535), "status": (100, 599), "asn": (0, 4294967295)}


class _QueryConverter:
    """按条件解析，保留用户显式括号，无递归地检查逻辑分组。"""

    def __init__(
        self,
        query: str,
        source: str,
        target: str,
        *,
        icon_pairs: Optional[dict[str, str]] = None,
        allow_empty_placeholders: bool = False,
    ):
        self.query = query
        self.source = source
        self.target = target
        self.position = 0
        self.allow_empty_placeholders = bool(allow_empty_placeholders)
        fofa_to_hunter, hunter_to_fofa = _normalize_icon_pairs(icon_pairs)
        self.icon_lookup = fofa_to_hunter if source == "fofa" else hunter_to_fofa

    def _error(self, message: str, position: Optional[int] = None) -> QueryConversionError:
        position = self.position if position is None else position
        line = self.query.count("\n", 0, position) + 1
        column = position - self.query.rfind("\n", 0, position)
        return QueryConversionError(f"第 {line} 行第 {column} 列，{message}")

    def _skip_spaces(self) -> None:
        while self.position < len(self.query) and self.query[self.position].isspace():
            self.position += 1

    def _read_value(self) -> str:
        start = self.position
        if not self.query.startswith('"', start):
            bare = _QUERY_BARE_VALUE.match(self.query, start)
            if not bare:
                raise self._error("请输入条件值，包含空格或其他标点时请使用英文双引号")
            self.position = bare.end()
            return bare.group()

        self.position += 1
        while self.position < len(self.query):
            char = self.query[self.position]
            if char == '"':
                self.position += 1
                return json.loads(self.query[start:self.position])
            if char == "\\":
                if self.position + 1 >= len(self.query):
                    raise self._error("引号内的转义未完成")
                if self.query[self.position + 1] not in ('"', "\\"):
                    raise self._error("跨平台转换只支持双引号和反斜杠的转义")
                self.position += 2
                continue
            if ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF:
                raise self._error("引号内含有控制字符，请使用平台原生语法")
            self.position += 1
        raise self._error("双引号未闭合", start)

    def _normalize_value(self, value_type: str, value: str, operator: str, start: int) -> str:
        if value_type == "hostname_fragment":
            # FOFA 的 host 也可能带有协议或端口。带点的域名片段
            # 可用于包含匹配，保持其边界与大小写交给平台处理。
            if (
                "." not in value or not re.search(r"[A-Za-z]", value)
                or not _QUERY_HOSTNAME_FRAGMENT.fullmatch(value)
            ):
                raise self._error("跨平台主机名包含查询需要带点的域名片段，例如 example.com", start)
            return value
        if value_type == "boolean":
            if operator != "=" or value.lower() not in {"true", "false"}:
                raise self._error('布尔字段需要用 = 比较 true 或 false', start)
            return value.lower()
        if value_type == "ip":
            address, slash, prefix = value.partition("/")
            try:
                if "%" in address or (slash and not re.fullmatch(r"[0-9]{1,3}", prefix)):
                    raise ValueError
                ip = ipaddress.ip_network(value, strict=False) if slash else ipaddress.ip_address(value)
            except ValueError:
                raise self._error("请输入有效的 IPv4、IPv6 地址或 CIDR 网段", start) from None
            if slash:
                if ip.version == 6:
                    raise self._error("IPv6 网段的跨平台匹配还未确认，请使用平台原生语法", start)
                if operator in {"==", "!=="}:
                    raise self._error("精确比较与网段匹配的含义不同，网段请使用 = 或 !=", start)
            return str(ip)
        if value_type == "country":
            if re.fullmatch(r"[A-Za-z]{2}", value):
                return value.upper()
            zh = _normalize_aggregate_country(value)
            code = _COUNTRY_ZH_TO_CODE.get(zh)
            if code:
                return code
            raise self._error("跨平台国家查询需要两位国家代码或已知国家名称，例如 CN / 中国", start)
        if value_type == "region":
            zh = _normalize_aggregate_region(value)
            if not zh:
                raise self._error("请输入有效的省份或地区名称", start)
            if self.target == "hunter":
                return zh
            if zh in _REGION_ZH_TO_EN:
                return _REGION_ZH_TO_EN[zh]
            if any("\u4e00" <= ch <= "\u9fff" for ch in value):
                raise self._error(f"地区 {value} 暂无对应的 FOFA 英文名映射，请使用英文名称或平台原生语法", start)
            return value
        if value_type == "city":
            zh = _normalize_aggregate_city(value)
            if not zh:
                raise self._error("请输入有效的城市名称", start)
            if self.target == "hunter":
                return zh
            if zh in _CITY_ZH_TO_EN:
                return _CITY_ZH_TO_EN[zh]
            if any("\u4e00" <= ch <= "\u9fff" for ch in value):
                raise self._error(f"城市 {value} 暂无对应的 FOFA 英文名映射，请使用英文名称或平台原生语法", start)
            return value
        if value_type == "icon":
            key = value.strip() if self.source == "fofa" else value.strip().lower()
            mapped = self.icon_lookup.get(key)
            if not mapped:
                raise self._error(
                    "图标指纹算法不同无法直接换算（FOFA 为 MurmurHash3，Hunter 为 MD5），"
                    "请用「Icon 提取」输入任一命中网址配对或单查原平台",
                    start,
                )
            return mapped
        if value_type in _QUERY_NUMBER_RANGES:
            lower, upper = _QUERY_NUMBER_RANGES[value_type]
            if not re.fullmatch(r"[0-9]+", value):
                raise self._error("该字段需要十进制整数", start)
            digits = value.lstrip("0") or "0"
            if len(digits) > len(str(upper)) or not lower <= int(digits) <= upper:
                raise self._error(f"该字段的取值范围为 {lower}–{upper}", start)
            return digits
        return value

    def _read_condition(self) -> str:
        start = self.position
        field_token = _QUERY_FIELD_TOKEN.match(self.query, start)
        if not field_token:
            raise self._error('需要字段条件，例如 ip="192.0.2.1"')
        field_name = field_token.group().lower()
        self.position = field_token.end()
        self._skip_spaces()
        operator_pos = self.position
        operator_token = _QUERY_COMPARISON.match(self.query, self.position)
        if not operator_token:
            if self.query.startswith("(", self.position):
                raise self._error(f"函数 {field_name}() 请使用平台原生语法", start)
            raise self._error(f"字段 {field_name} 后需要比较运算符")
        operator = operator_token.group()
        self.position = operator_token.end()
        if operator not in {"=", "==", "!=", "!=="} or (operator == "!==" and self.source == "fofa"):
            raise self._error(f"运算符 {operator} 无法等价转换，请使用平台原生语法", operator_pos)
        rule = _QUERY_FIELDS_BY_SYNTAX[self.source].get(field_name)
        if rule is None:
            reason = _QUERY_FIELD_NOTES.get(
                (self.source, field_name),
                f"字段 {field_name} 在 {_QUERY_SYNTAX_NAMES[self.target]} 中没有已确认的等价写法",
            )
            raise self._error(reason, start)
        if rule.value_type == "hostname_fragment" and operator not in {"=", "!="}:
            raise self._error(
                f"{field_name} 的 {operator} 运算符没有等价写法，域名包含查询可用 = 或 != 转换",
                operator_pos,
            )
        self._skip_spaces()
        value_start = self.position
        value = self._read_value()
        if not value:
            if self.allow_empty_placeholders and operator == "=" and rule.value_type not in {"icon", "boolean"}:
                target_field = rule.hunter if self.target == "hunter" else rule.fofa
                return f'{target_field}=""'
            if operator != "!=" or rule.value_type != "text":
                if self.source == "hunter" and field_name == "domain" and operator == "!=":
                    raise self._error('空值排除请直接使用 is_domain="true" 或使用平台原生语法', value_start)
                raise self._error("该空值条件没有已确认的等价写法，请填写条件值或使用平台原生语法", value_start)
        if operator == "!==" and rule.value_type == "text":
            raise self._error("FOFA 没有等价的文本精确排除运算符，请使用 Hunter 原生语法", operator_pos)
        value = self._normalize_value(rule.value_type, value, operator, value_start)
        if rule.value_type != "text":
            operator = {"==": "=", "!==": "!="}.get(operator, operator)
        target_field = rule.hunter if self.target == "hunter" else rule.fofa
        literal = value if rule.value_type == "boolean" and self.target == "fofa" else json.dumps(value, ensure_ascii=False)
        return f"{target_field}{operator}{literal}"

    def convert(self) -> str:
        parts = []
        # 两边文档只明确了括号优先。混用 && 和 || 时要求分组，
        # 避免按另一套求值顺序重写查询。
        groups: list[Optional[str]] = [None]
        needs_condition = True
        while True:
            self._skip_spaces()
            if self.position == len(self.query):
                break
            char = self.query[self.position]
            if needs_condition:
                if char == "(":
                    parts.append(char)
                    groups.append(None)
                    self.position += 1
                    continue
                parts.append(self._read_condition())
                needs_condition = False
                continue
            if char == ")":
                if len(groups) == 1:
                    raise self._error("右括号没有对应的左括号")
                groups.pop()
                parts.append(char)
                self.position += 1
                continue
            operator = self.query[self.position:self.position + 2]
            if operator not in {"&&", "||"}:
                raise self._error("条件之间请使用 && 或 ||")
            if groups[-1] not in (None, operator):
                raise self._error("同一层混用了 && 和 ||，请用括号明确查询顺序")
            groups[-1] = operator
            parts.append(f" {operator} ")
            self.position += 2
            needs_condition = True
        if needs_condition:
            raise self._error("查询缺少字段条件")
        if len(groups) != 1:
            raise self._error("左括号未闭合")
        return "".join(parts)


def convert_query_syntax(
    query: str,
    source: str,
    target: str,
    *,
    icon_pairs: Optional[dict[str, str]] = None,
    allow_empty_placeholders: bool = False,
) -> str:
    """跨平台转换已确认等价的条件，同平台语法原样返回。"""
    if not isinstance(query, str) or not query.strip():
        raise QueryConversionError("请输入查询语句")
    source, target = _config_text(source).lower(), _config_text(target).lower()
    if source not in _QUERY_FIELDS_BY_SYNTAX or target not in _QUERY_FIELDS_BY_SYNTAX:
        raise QueryConversionError("查询语法请选择 FOFA 或 Hunter")
    if source == target:
        return query
    return _QueryConverter(
        query, source, target, icon_pairs=icon_pairs, allow_empty_placeholders=allow_empty_placeholders,
    ).convert()


def _is_retryable_api_error(message: str) -> bool:
    text = str(message).lower()
    retryable_markers = (
        "[-501]",
        "服务错误",
        "稍候重试",
        "请求太多",
        "频繁",
        "rate limit",
        "too many",
        "timeout",
        "timed out",
        "temporar",
        "try again",
    )
    return any(marker in text for marker in retryable_markers)


def _retry_sleep_seconds(error: Exception, attempt: int) -> int:
    if _is_retryable_api_error(str(error)):
        return min(10 * attempt, 30)
    return min(2 * attempt, 8)


def _sleep_interruptible(
    seconds: float, cancel_check: Optional[Callable[[], bool]] = None
) -> None:
    """分片休眠并周期检查取消标志，取消时抛 KeyboardInterrupt 立即中断。

    FOFA 限流休眠最长 60s、重试退避最长 30s，整段 time.sleep 会让
    Web UI 的「取消导出」等到休眠结束才生效。
    """
    if cancel_check is None:
        time.sleep(seconds)
        return
    deadline = time.monotonic() + seconds
    while True:
        if cancel_check():
            raise KeyboardInterrupt()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(0.25, remaining))


def _field_names(fields: str) -> list[str]:
    return [f.strip() for f in fields.split(",") if f.strip()]


def _append_missing_fields(fields: str, required_fields: list[str]) -> str:
    requested = set(_field_names(fields))
    missing = [f for f in required_fields if f not in requested]
    if missing:
        fields = (fields + "," if fields else "") + ",".join(missing)
    return fields


def _api_fields(fields: str) -> str:
    """将用户请求字段转为 FOFA API 实际接受的字段列表。

    url 是本工具自定义字段（由 host/ip/port/protocol 本地拼接），
    FOFA API 并不提供，直接传入会返回 HTTP 400，必须剥离；
    同时确保拼接所需的 host,ip,port,protocol 字段存在。
    """
    requested = _field_names(fields)
    if "url" not in requested:
        return fields
    fields = ",".join(f for f in requested if f != "url")
    return _append_missing_fields(fields, ["host", "ip", "port", "protocol"])


def _infer_domain_from_host(host: str) -> str:
    """从 host 或 URL 中提取可用 domain，IP 字面量返回空字符串"""
    parsed = urlparse(host if re.match(r"^https?://", host, re.I) else f"//{host}")
    hostname = parsed.hostname or host
    try:
        ipaddress.ip_address(hostname)
        return ""
    except ValueError:
        return hostname


def _detect_relay_info_api(base_url: str, key: str) -> str:
    """根据 base_url 域名自动检测已知中转站，返回对应的账户信息 API URL。

    按 RELAY_INFO_APIS 表进行域名后缀匹配。匹配不到则返回
    空字符串，回退到标准 FOFA /api/v1/info/my 接口。
    """
    try:
        host = urlparse(base_url.rstrip("/")).hostname or ""
    except Exception:
        return ""
    for domain, template in RELAY_INFO_APIS.items():
        if host == domain or host.endswith("." + domain):
            return template.replace("{base_url}", base_url.rstrip("/")).replace(
                "{key}", quote(key, safe="")
            )
    return ""


# ============ Icon 提取与 icon_hash ============

class IconExtractError(Exception):
    """favicon 提取 / icon_hash 计算失败"""

    pass


_FETCH_TIMEOUT = 10
_MAX_HTML_BYTES = 2 * 1024 * 1024
_MAX_ICON_BYTES = 5 * 1024 * 1024
_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


def _murmur3_32(data: bytes, seed: int = 0) -> int:
    """MurmurHash3 x86_32（纯 Python 实现），返回有符号 32 位整数。

    Shodan/FOFA 的 icon_hash 即 mmh3.hash() 的输出格式（负数很常见），
    标准库无 mmh3，故自实现以保持零依赖。
    """
    c1, c2 = 0xCC9E2D51, 0x1B873593
    h = seed & 0xFFFFFFFF
    nblocks = len(data) & ~3
    for i in range(0, nblocks, 4):
        k = int.from_bytes(data[i : i + 4], "little")
        k = (k * c1) & 0xFFFFFFFF
        k = ((k << 15) | (k >> 17)) & 0xFFFFFFFF
        k = (k * c2) & 0xFFFFFFFF
        h ^= k
        h = ((h << 13) | (h >> 19)) & 0xFFFFFFFF
        h = (h * 5 + 0xE6546B64) & 0xFFFFFFFF
    tail = data[nblocks:]
    k = 0
    if len(tail) >= 3:
        k ^= tail[2] << 16
    if len(tail) >= 2:
        k ^= tail[1] << 8
    if tail:
        k ^= tail[0]
        k = (k * c1) & 0xFFFFFFFF
        k = ((k << 15) | (k >> 17)) & 0xFFFFFFFF
        k = (k * c2) & 0xFFFFFFFF
        h ^= k
    h ^= len(data)
    h ^= h >> 16
    h = (h * 0x85EBCA6B) & 0xFFFFFFFF
    h ^= h >> 13
    h = (h * 0xC2B2AE35) & 0xFFFFFFFF
    h ^= h >> 16
    return h - 0x100000000 if h & 0x80000000 else h


def favicon_hash(icon_bytes: bytes) -> str:
    """计算 FOFA/Shodan 约定的 icon_hash。

    编码用 base64.encodebytes（76 列换行 + 结尾换行），编码结果整体参与
    哈希，与 mmh3.hash(base64.encodebytes(icon)) 对齐。
    """
    return str(_murmur3_32(base64.encodebytes(icon_bytes)))


def build_icon_query(icon_hash: str, extra: str = "") -> str:
    """拼接 icon_hash 查询；extra 为附加过滤条件，自动加括号防外溢"""
    query = f'icon_hash="{icon_hash}"'
    extra = (extra or "").strip()
    if extra:
        query = f"{query} && ({extra})"
    return query


class _IconLinkParser(HTMLParser):
    """从 HTML 中提取 <link rel=...icon...> 的 href，按 rel 优先级取最优"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.icon_href: Optional[str] = None
        self._best_rank = 1 << 30

    @staticmethod
    def _rank(rel: str) -> int:
        tokens = set((rel or "").lower().split())
        if "icon" in tokens:
            return 0 if "shortcut" in tokens else 1
        if "apple-touch-icon-precomposed" in tokens:
            return 2
        if "apple-touch-icon" in tokens:
            return 3
        return -1

    def handle_starttag(self, tag, attrs):
        if tag.lower() != "link":
            return
        attr = {k.lower(): (v or "") for k, v in attrs}
        href = attr.get("href", "").strip()
        if not href:
            return
        rank = self._rank(attr.get("rel", ""))
        if 0 <= rank < self._best_rank:
            self._best_rank = rank
            self.icon_href = href


def _decode_data_uri(href: str) -> Optional[bytes]:
    """解码 data: URI 图标；非 data: URI 返回 None，格式错误抛 IconExtractError。

    base64 走 validate=True 严格校验：截断或含非法字符时显式报错，而不是把
    残留合法字符解出的垃圾字节当成功结果去算哈希。
    """
    if not href.lower().startswith("data:"):
        return None
    header, sep, payload = href.partition(",")
    if not sep:
        raise IconExtractError(f"data URI 缺少逗号分隔: {href[:64]}")
    try:
        if ";base64" in header.lower():
            raw = base64.b64decode(re.sub(r"\s+", "", payload), validate=True)
        else:
            raw = unquote_to_bytes(payload)
    except ValueError as e:
        raise IconExtractError(f"data URI base64 解码失败: {e}")
    if not raw:
        raise IconExtractError("data URI 图标内容为空")
    return raw


def _guess_content_type(data: bytes) -> str:
    if data.startswith(b"\x89PNG"):
        return "image/png"
    if data.startswith(b"GIF8"):
        return "image/gif"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    head = data.lstrip()[:256].lower()
    if head.startswith(b"<svg") or (head.startswith(b"<?xml") and b"<svg" in head):
        return "image/svg+xml"
    return "image/x-icon"


def _looks_like_icon(data: bytes, ctype: str) -> bool:
    if not data:
        return False
    if ctype.startswith("image/"):
        return True
    if "html" in ctype:
        return False
    if data.startswith((b"\x00\x00\x01\x00", b"\x00\x00\x02\x00")):
        return True
    if data.startswith((b"\x89PNG", b"GIF8", b"\xff\xd8\xff")):
        return True
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return True
    return _guess_content_type(data) == "image/svg+xml"


# CLI --icon 与 POST /api/icon 只看到这一句。超时、拒绝、HTTP 状态、超限、
# 空响应、HTML 解析失败、页面没有可用图标、初始地址不是 http/https，以及被拦截的
# 内网地址，都用同一句，避免拿错误差异做探测，也不回显跳转后的地址。
# 原因类别只写 stderr：协议、主机、端口。
_ICON_FETCH_FAIL = "图标抓取失败"
_ICON_MAX_REDIRECTS = 10
_ICON_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
# 6to4 / Teredo / NAT64 可以把流量送到任意 IPv4（含元数据地址）。整段拒绝，
# 不依赖某一版 ipaddress 是否把这些前缀标成 private。
_ICON_NAT64_PREFIXES = (
    ipaddress.IPv6Network("64:ff9b::/96"),
    ipaddress.IPv6Network("64:ff9b:1::/48"),
)
# Clash / Mihomo / sing-box / Surge 等本机 TUN 代理常用的 Fake-IP 池。
# 仅在允许代理模式且目标为公网形态域名时放行，绝不放行字面量 IP 或本地主机名。
_ICON_FAKE_IP_NETWORKS = (
    ipaddress.IPv4Network("198.18.0.0/15"),
    ipaddress.IPv6Network("fdfe:dcba:9876::/48"),
)
_ICON_LOCAL_TLDS = frozenset({
    "localhost",
    "local",
    "internal",
    "localdomain",
    "lan",
    "arpa",
    "intranet",
    "corp",
})
_ICON_TLD_RE = re.compile(r"^[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$")
# 单元测试会替换 urllib.request.urlopen。生产路径不走它：默认 opener 会跟随
# 重定向（含 ftp）并再次解析域名。
_STDLIB_URLOPEN = urllib.request.urlopen


def _is_loopback_host(host: str) -> bool:
    text = (host or "").strip().lower().strip("[]")
    if not text:
        return False
    if text == "localhost":
        return True
    try:
        return ipaddress.ip_address(text.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def _effective_icon_proxy_policy(
    use_proxy: Optional[bool],
    proxy_url: str,
    *,
    local_only: bool,
) -> tuple[bool, str]:
    """代理会自行解析域名，只有 CLI 和仅监听回环地址的 Web 服务可以启用。"""
    if not local_only or use_proxy is False:
        return False, ""
    return True, proxy_url


def _is_icon_fake_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return _is_icon_fake_ip(ip.ipv4_mapped)
    return any(ip in net for net in _ICON_FAKE_IP_NETWORKS)


def _is_public_domain_name(host: str) -> bool:
    """判断 host 是否为公网形态域名（排除字面量 IP、数字/十六进制 IP、单标签和本地后缀）。"""
    text = (host or "").strip().rstrip(".")
    if not text or ":" in text:
        return False
    try:
        ipaddress.ip_address(text)
        return False
    except ValueError:
        pass
    try:
        ascii_host = text.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return False
    labels = ascii_host.split(".")
    if len(labels) < 2 or any(not label for label in labels):
        return False
    tld = labels[-1]
    if len(tld) < 2 or tld in _ICON_LOCAL_TLDS:
        return False
    return _ICON_TLD_RE.fullmatch(tld) is not None


def _icon_http_proxies(url: str, *, proxy_url: str = "") -> dict[str, str]:
    """返回适用于当前 http/https 目标的代理映射；不支持的协议或命中 no_proxy 返回空。"""
    parts = urlparse(url)
    scheme = (parts.scheme or "").lower()
    host = parts.hostname or ""
    if scheme not in ("http", "https") or not host:
        return {}
    if proxy_url:
        try:
            validated = _validate_icon_proxy_url(proxy_url)
        except ValueError:
            return {}
        return {scheme: validated} if validated else {}
    hostport = f"{host}:{parts.port}" if parts.port else host
    try:
        if urllib.request.proxy_bypass(hostport):
            return {}
    except Exception:
        pass
    proxies = urllib.request.getproxies()
    candidate = proxies.get(scheme) or proxies.get("all") or ""
    if not isinstance(candidate, str):
        return {}
    try:
        validated = _validate_icon_proxy_url(candidate, allow_implicit_http=True)
    except ValueError:
        return {}
    return {scheme: validated} if validated else {}


def _icon_ssl_context() -> ssl.SSLContext:
    """图标抓取用的 TLS 上下文：校验证书和主机名。"""
    ctx = ssl.create_default_context()
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.check_hostname = True
    return ctx


def _redact_icon_log_target(url: str) -> str:
    """日志只留协议、主机和端口，去掉用户信息、路径、查询和片段。"""
    try:
        parts = urlparse(url)
        host = parts.hostname or ""
        scheme = (parts.scheme or "").lower()
        try:
            port = parts.port
        except ValueError:
            port = None
    except Exception:
        return "(unparsed)"
    if not scheme and not host:
        return "(unparsed)"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if port:
        return f"{scheme}://{host}:{port}"
    return f"{scheme}://{host}"


def _icon_fetch_error(reason: str, url: str) -> IconExtractError:
    safe = _redact_icon_log_target(url).replace("\r", " ").replace("\n", " ")
    label = (reason or "error").replace("\r", " ").replace("\n", " ")
    print(f"[icon] 抓取失败 {safe} ({label})", file=sys.stderr)
    return IconExtractError(_ICON_FETCH_FAIL)


def _icon_net_label(exc: BaseException) -> str:
    reason: BaseException | object = exc
    if isinstance(exc, urllib.error.URLError) and not isinstance(exc, urllib.error.HTTPError):
        reason = exc.reason if exc.reason is not None else exc
    if isinstance(reason, (socket.timeout, TimeoutError)):
        return "timeout"
    if isinstance(reason, socket.gaierror):
        return "dns"
    if isinstance(reason, ssl.SSLError):
        return "tls"
    if isinstance(reason, ConnectionRefusedError):
        return "refused"
    return "connect"


def _icon_ip_blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """非全球单播地址不可连接。IPv4 映射地址按内嵌 IPv4 判断。"""
    if isinstance(ip, ipaddress.IPv6Address):
        mapped = ip.ipv4_mapped
        if mapped is not None:
            return _icon_ip_blocked(mapped)
        if ip.sixtofour is not None or ip.teredo is not None:
            return True
        if any(ip in net for net in _ICON_NAT64_PREFIXES):
            return True
        if ip.is_site_local:
            return True
    return bool(
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_unspecified
        or ip.is_multicast
        or not ip.is_global
    )


def _check_icon_url(
    url: str,
    *,
    allow_proxy: bool = False,
    proxy_url: str = "",
) -> tuple[Optional[str], dict[str, str]]:
    """校验协议并解析可连接目标。返回 (pinned_ip, proxy_map)。

    allow_proxy=False（默认，含非回环 Web 监听）时只直连全球单播地址并禁用代理。
    allow_proxy=True（本机回环 / CLI / 显式配置）时，仅对公网形态域名放行本机
    HTTP(S) 代理及 TUN Fake-IP（198.18.0.0/15），字面量 IP、localhost、本地后缀
    以及解析到真实内网/元数据地址的域名仍一律拒绝。
    """
    try:
        parts = urlparse(url)
        scheme = (parts.scheme or "").lower()
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise _icon_fetch_error("bad-url", url) from None
    if scheme not in ("http", "https"):
        raise _icon_fetch_error("bad-scheme", url) from None
    if not host:
        raise _icon_fetch_error("bad-host", url) from None
    if port is None:
        port = 443 if scheme == "https" else 80

    # 字面量 IP 始终按严格全球单播校验，绝不放行 Fake-IP（198.18.0.0/15 等）
    literal_host = host.split("%", 1)[0]
    try:
        literal_ip = ipaddress.ip_address(literal_host)
    except ValueError:
        literal_ip = None
    if literal_ip is not None:
        if _icon_ip_blocked(literal_ip):
            raise _icon_fetch_error("blocked-address", url) from None
        proxy_map = _icon_http_proxies(url, proxy_url=proxy_url) if allow_proxy else {}
        return (None, proxy_map) if proxy_map else (host, {})

    public_domain = _is_public_domain_name(host)
    proxy_map = _icon_http_proxies(url, proxy_url=proxy_url) if (allow_proxy and public_domain) else {}
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, OSError, UnicodeError):
        if proxy_map:
            return None, proxy_map
        raise _icon_fetch_error("dns", url) from None

    global_ips: list[str] = []
    fake_ips: list[str] = []
    for info in infos:
        raw = info[4][0]
        literal = raw.split("%", 1)[0]
        try:
            parsed = ipaddress.ip_address(literal)
        except ValueError:
            raise _icon_fetch_error("dns", url) from None
        if _icon_ip_blocked(parsed):
            if allow_proxy and public_domain and _is_icon_fake_ip(parsed):
                if raw not in fake_ips:
                    fake_ips.append(raw)
                continue
            raise _icon_fetch_error("blocked-address", url) from None
        if raw not in global_ips:
            global_ips.append(raw)

    if proxy_map:
        return None, proxy_map
    pinned = global_ips or fake_ips
    if not pinned:
        raise _icon_fetch_error("dns", url) from None
    return pinned[0], {}


def _header_location(headers) -> str:
    if not headers or not hasattr(headers, "get"):
        return ""
    value = headers.get("Location")
    if not value:
        value = headers.get("location")
    return value if isinstance(value, str) else ""


def _next_icon_redirect(current: str, headers, redirects: int) -> str:
    if redirects >= _ICON_MAX_REDIRECTS:
        raise _icon_fetch_error("redirect", current)
    loc = _header_location(headers).strip()
    if not loc or any(ch in loc for ch in "\r\n\x00"):
        raise _icon_fetch_error("redirect", current)
    return urljoin(current, loc)


def _response_status(resp) -> int:
    for name in ("status", "code"):
        value = getattr(resp, name, None)
        if isinstance(value, int):
            return int(value)
    return 200


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """连到已经检查过的 IP，Host 头仍用原始主机名。"""

    def __init__(
        self,
        host,
        port=None,
        timeout=socket._GLOBAL_DEFAULT_TIMEOUT,
        source_address=None,
        blocksize=8192,
        *,
        pinned_ip: str,
    ):
        super().__init__(host, port, timeout, source_address, blocksize)
        self._pinned_ip = pinned_ip

    def connect(self):
        self.sock = self._create_connection(
            (self._pinned_ip, self.port), self.timeout, self.source_address
        )
        try:
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError as exc:
            if getattr(exc, "errno", None) != errno.ENOPROTOOPT:
                raise


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """连到已经检查过的 IP，SNI 和证书主机名用原始主机名。"""

    def __init__(
        self,
        host,
        port=None,
        timeout=socket._GLOBAL_DEFAULT_TIMEOUT,
        source_address=None,
        context=None,
        blocksize=8192,
        *,
        pinned_ip: str,
    ):
        super().__init__(
            host,
            port,
            timeout=timeout,
            source_address=source_address,
            context=context,
            blocksize=blocksize,
        )
        self._pinned_ip = pinned_ip

    def connect(self):
        self.sock = self._create_connection(
            (self._pinned_ip, self.port), self.timeout, self.source_address
        )
        try:
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError as exc:
            if getattr(exc, "errno", None) != errno.ENOPROTOOPT:
                raise
        if self._tunnel_host:
            self._tunnel()
        hostname = self._tunnel_host or self.host
        self.sock = self._context.wrap_socket(self.sock, server_hostname=hostname)


class _PinnedHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, pinned_ip: str):
        super().__init__()
        self._pinned_ip = pinned_ip

    def http_open(self, req):
        pinned = self._pinned_ip

        def factory(host, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, **kwargs):
            return _PinnedHTTPConnection(host, timeout=timeout, pinned_ip=pinned, **kwargs)

        return self.do_open(factory, req)


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, pinned_ip: str, context: ssl.SSLContext):
        super().__init__(context=context, check_hostname=True)
        self._pinned_ip = pinned_ip

    def https_open(self, req):
        pinned = self._pinned_ip

        def factory(host, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, context=None, **kwargs):
            return _PinnedHTTPSConnection(
                host, timeout=timeout, context=context, pinned_ip=pinned, **kwargs
            )

        return self.do_open(factory, req, context=self._context)


class _NoFollowIconRedirect(urllib.request.HTTPRedirectHandler):
    """把 30x 交回 _fetch_url，便于在下一跳连接前重新检查协议和地址。"""

    def http_error_302(self, req, fp, code, msg, headers):
        raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _open_pinned_icon_request(req, timeout, context, pinned_ip):
    scheme = urlparse(req.full_url).scheme.lower()
    if scheme == "https":
        handler = _PinnedHTTPSHandler(pinned_ip, context)
    elif scheme == "http":
        handler = _PinnedHTTPHandler(pinned_ip)
    else:
        raise _icon_fetch_error("bad-scheme", req.full_url)
    # 空 ProxyHandler 替换掉读取环境变量的默认代理，避免代理代为连接内网或再次解析。
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        handler,
        _NoFollowIconRedirect(),
    )
    opener.addheaders = []
    return opener.open(req, timeout=timeout)


def _open_proxied_icon_request(req, timeout, context, proxy_map):
    scheme = urlparse(req.full_url).scheme.lower()
    if scheme == "https":
        handler = urllib.request.HTTPSHandler(context=context)
    elif scheme == "http":
        handler = urllib.request.HTTPHandler()
    else:
        raise _icon_fetch_error("bad-scheme", req.full_url)
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler(proxy_map),
        handler,
        _NoFollowIconRedirect(),
    )
    opener.addheaders = []
    return opener.open(req, timeout=timeout)


def _icon_urlopen(req, timeout, context, pinned_ip, proxy_map=None):
    urlopen = urllib.request.urlopen
    if urlopen is not _STDLIB_URLOPEN:
        return urlopen(req, timeout=timeout, context=context)
    if proxy_map:
        return _open_proxied_icon_request(req, timeout, context, proxy_map)
    return _open_pinned_icon_request(req, timeout, context, pinned_ip)


def _fetch_url(
    url: str,
    max_bytes: int,
    accept: str = "*/*",
    *,
    allow_proxy: bool = False,
    proxy_url: str = "",
) -> tuple[bytes, str, str]:
    """下载 URL 内容，返回 (bytes, 最终 URL, content_type)。

    只接受 http/https。每一跳（含重定向）都先校验协议与地址，HTTPS 校验证书。
    默认严格直连全球地址并禁用代理；allow_proxy=True 时对公网形态域名兼容本机
    HTTP(S) 代理和 TUN Fake-IP。失败时调用方只看到「图标抓取失败」。
    """
    current = url
    context = _icon_ssl_context()
    redirects = 0
    while True:
        pinned, proxy_map = _check_icon_url(current, allow_proxy=allow_proxy, proxy_url=proxy_url)
        req = urllib.request.Request(
            current,
            headers={
                "User-Agent": _BROWSER_UA,
                "Accept": accept,
                "Accept-Language": "zh-CN,zh;q=0.9",
            },
            method="GET",
        )
        try:
            opened = _icon_urlopen(req, _FETCH_TIMEOUT, context, pinned, proxy_map)
            with opened as resp:
                status = _response_status(resp)
                if status in _ICON_REDIRECT_STATUSES:
                    current = _next_icon_redirect(current, getattr(resp, "headers", None), redirects)
                    redirects += 1
                    continue
                if not 200 <= status < 300:
                    raise _icon_fetch_error("http-status", current)
                data = resp.read(max_bytes + 1)
                if len(data) > max_bytes:
                    raise _icon_fetch_error("size", current)
                headers = getattr(resp, "headers", None) or {}
                raw_type = headers.get("Content-Type") or headers.get("content-type") or ""
                ctype = str(raw_type).split(";")[0].strip().lower()
                return data, current, ctype
        except IconExtractError:
            raise
        except urllib.error.HTTPError as exc:
            try:
                if exc.code in _ICON_REDIRECT_STATUSES:
                    current = _next_icon_redirect(current, exc.headers, redirects)
                    redirects += 1
                    continue
            finally:
                exc.close()
            raise _icon_fetch_error("http-status", current) from None
        except urllib.error.URLError as exc:
            raise _icon_fetch_error(_icon_net_label(exc), current) from None
        except (socket.timeout, TimeoutError, ssl.SSLError, OSError, http.client.HTTPException) as exc:
            raise _icon_fetch_error(_icon_net_label(exc), current) from None
        except Exception:
            raise _icon_fetch_error("error", current) from None


def _resolve_icon_from_url(
    url: str,
    *,
    allow_proxy: bool = False,
    proxy_url: str = "",
) -> tuple[bytes, str]:
    """抓取网页解析 icon 标签；目标本身是图片时直接作为 icon。

    返回 (icon_bytes, icon 来源 URL)。失败时调用方只看到「图标抓取失败」，
    不带回地址，也不按超限、空响应、解析失败或没有图标拆开文案。
    """
    # 直接图片目标按图标上限（5MB）抓取；未识别为图片时再单独施加 HTML 上限（2MB）
    data, final_url, ctype = _fetch_url(
        url,
        _MAX_ICON_BYTES,
        accept="text/html,application/xhtml+xml,image/*;q=0.8,*/*;q=0.5",
        allow_proxy=allow_proxy,
        proxy_url=proxy_url,
    )
    if _looks_like_icon(data, ctype):
        return data, final_url
    if len(data) > _MAX_HTML_BYTES:
        raise _icon_fetch_error("html-size", final_url)

    parser = _IconLinkParser()
    parse_failed = False
    try:
        parser.feed(data.decode("utf-8", errors="replace"))
        parser.close()
    except Exception:
        # 异常文本可能含页面片段。候选全部失败时只在 stderr 记 html-parse。
        parse_failed = True

    candidates = []
    if parser.icon_href:
        candidates.append(parser.icon_href)
    candidates.append(urljoin(final_url, "/favicon.ico"))

    last_error: Optional[Exception] = None
    empty_url = ""
    for href in candidates:
        saw_empty = False
        try:
            if href.lower().startswith("data:"):
                # 格式错误记入 last_error，不把 data URI 片段带回调用方
                raw = _decode_data_uri(href)
                return raw, "(data: URI)"
            icon_url = urljoin(final_url, href)
            raw, icon_final, _ = _fetch_url(
                icon_url,
                _MAX_ICON_BYTES,
                accept="image/*,*/*;q=0.8",
                allow_proxy=allow_proxy,
                proxy_url=proxy_url,
            )
            if not raw:
                saw_empty = True
                empty_url = icon_url
                raise IconExtractError(_ICON_FETCH_FAIL)
            return raw, icon_final
        except Exception as e:
            last_error = e
            if not saw_empty:
                empty_url = ""
            continue
    if empty_url:
        logged = _icon_fetch_error("empty", empty_url)
        if not parse_failed:
            raise logged
    if parse_failed:
        raise _icon_fetch_error("html-parse", final_url)
    if isinstance(last_error, IconExtractError) and str(last_error) == _ICON_FETCH_FAIL:
        raise IconExtractError(_ICON_FETCH_FAIL) from None
    raise _icon_fetch_error("no-icon", final_url)


def resolve_icon(
    target: str,
    allow_file: bool = True,
    *,
    allow_proxy: bool = False,
    proxy_url: str = "",
) -> dict:
    """解析目标的 favicon 并计算 icon_hash。

    target 支持三种形态：
    1. 原始 icon_hash 整数（-?\\d+）→ 直接返回，不产生网络请求
    2. 本地 icon 文件路径（仅 allow_file=True 的 CLI 场景）
    3. 网址（缺 scheme 时先补 https://，失败回退 http://；也可以直接
       指向图片 URL，如 https://x.com/favicon.ico）。网址失败时调用方只得到
       「图标抓取失败」，不含地址。
    """
    target = (target or "").strip()
    if not target:
        raise IconExtractError("目标为空")

    def _result(icon_bytes: bytes, icon_url: str, source: str, icon_hash: str = "") -> dict:
        icon_hash = icon_hash or favicon_hash(icon_bytes)
        return {
            "source": source,
            "icon_hash": icon_hash,
            "icon_md5": hashlib.md5(icon_bytes, usedforsecurity=False).hexdigest() if icon_bytes else "",
            "icon_url": icon_url,
            "icon_size": len(icon_bytes),
            "icon_bytes": icon_bytes,
        }

    if _ICON_HASH_RE.fullmatch(target):
        return _result(b"", "", "hash", icon_hash=target)

    if allow_file:
        path = Path(target)
        if path.is_file():
            try:
                raw = path.read_bytes()
            except OSError as e:
                # 包装成 IconExtractError，让调用方的 except 只需处理这一种类型
                raise IconExtractError(f"无法读取 icon 文件 {path}: {e}")
            if not raw:
                # 与空响应体同规则：零字节文件不产出空字节哈希（icon_hash="0"）
                raise IconExtractError(f"icon 文件为空: {path}")
            if len(raw) > _MAX_ICON_BYTES:
                raise IconExtractError(f"icon 文件超过大小上限 {_MAX_ICON_BYTES // (1024 * 1024)}MB")
            return _result(raw, str(path), "file")

    # 带 scheme 的地址只试一次（ftp/file 等在连接前按 bad-scheme 失败）。
    # 无 scheme 时先 https 再 http，两条都失败仍只向调用方返回同一句。
    if "://" in target:
        attempts = [target]
    else:
        attempts = [f"https://{target}", f"http://{target}"]

    errors: list[str] = []
    for url in attempts:
        try:
            raw, icon_url = _resolve_icon_from_url(url, allow_proxy=allow_proxy, proxy_url=proxy_url)
            return _result(raw, icon_url, "url")
        except IconExtractError as e:
            errors.append(str(e))
        except Exception:
            errors.append(str(_icon_fetch_error("error", url)))
    if not errors or all(item == _ICON_FETCH_FAIL for item in errors):
        raise IconExtractError(_ICON_FETCH_FAIL)
    raise IconExtractError("；".join(errors))


class _IconCache:
    """Web 图标派生信息按目标和代理策略隔离，按插入顺序淘汰。"""

    def __init__(self, capacity: int = 64) -> None:
        if capacity < 1:
            raise ValueError("图标缓存容量必须为正数")
        self._capacity = capacity
        self._entries: dict[tuple[str, bool, str], dict] = {}
        self._lock = threading.Lock()

    def resolve(self, target: str, *, allow_proxy: bool = False, proxy_url: str = "") -> dict:
        target = (target or "").strip()
        key = (target, allow_proxy, proxy_url)
        with self._lock:
            hit = self._entries.get(key)
            if hit is not None:
                return hit.copy()

        info = resolve_icon(target, allow_file=False, allow_proxy=allow_proxy, proxy_url=proxy_url)
        # 抓取期间可能已有其他线程写入同一目标，此时不应再淘汰其他条目。
        with self._lock:
            if key not in self._entries:
                if len(self._entries) >= self._capacity:
                    self._entries.pop(next(iter(self._entries)))
                self._entries[key] = {k: v for k, v in info.items() if k != "icon_bytes"}
            return self._entries[key].copy()


_icon_cache = _IconCache()


def resolve_icon_cached(
    target: str,
    *,
    allow_proxy: bool = False,
    proxy_url: str = "",
) -> dict:
    """resolve_icon 的带缓存版本（Web 端用，禁用本地文件输入）"""
    return _icon_cache.resolve(target, allow_proxy=allow_proxy, proxy_url=proxy_url)


_HTTP_ERROR_BODY_LIMIT = 64 * 1024


def _http_error_payload(error: urllib.error.HTTPError) -> dict:
    """只读取完整且未超限的 JSON 错误，避免泄露截断的密钥。"""
    try:
        raw = error.read(_HTTP_ERROR_BODY_LIMIT + 1)
        if raw and len(raw) <= _HTTP_ERROR_BODY_LIMIT:
            parsed = json.loads(raw.decode("utf-8", errors="replace"))
            if isinstance(parsed, dict):
                return parsed
    except Exception:
        pass
    finally:
        try:
            error.close()
        except Exception:
            pass
    return {}


def _http_error_detail(
    error: urllib.error.HTTPError, key: str, *, parsed: Optional[dict] = None
) -> tuple[str, bool]:
    """提取 HTTPError 中的服务端提示并判断状态码是否值得重试。"""
    status = getattr(error, "code", None)
    retryable = status in (429, 500, 502, 503, 504)
    if parsed is None:
        parsed = _http_error_payload(error)
    detail = str(parsed.get("message") or parsed.get("msg") or parsed.get("errmsg") or "").strip()
    if detail:
        return _redact_sensitive(detail, key), retryable or _is_retryable_api_error(detail)
    return _redact_sensitive(error, key), retryable


def _api_request(url: str) -> urllib.request.Request:
    """构造 FOFA / Hunter API 请求；默认 urllib UA 会被前置 WAF 拒绝。"""
    return urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": f"fofatoto/{APP_VERSION}",
        },
    )


def _read_api_json(url: str, key: str, error_prefix: str, *, timeout: int = 10) -> dict:
    try:
        with urllib.request.urlopen(_api_request(url), timeout=timeout) as resp:
            data = json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        detail, _ = _http_error_detail(e, key)
        raise FofaAPIError(f"{error_prefix}: {detail}") from None
    except Exception as e:
        raise FofaAPIError(f"{error_prefix}: {_redact_sensitive(e, key)}") from None
    if not isinstance(data, dict):
        raise FofaAPIError(f"{error_prefix}: 接口需要返回 JSON 对象")
    return data


def _hunter_quota_text(value: object, key: str) -> str:
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, int):
        return str(value) if value >= 0 else ""
    if isinstance(value, str):
        return _redact_sensitive(value.strip(), key)
    return ""


def _hunter_quota_number(value: object) -> Optional[int]:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str):
        match = re.search(r"\d+", value)
        if match:
            return int(match.group())
    return None


class HunterClient:
    """Hunter 个人和企业账号共用的用量与语法查询接口。"""

    def __init__(self, url: str, key: str, *, account_name: str = "", account_id: str = ""):
        self.base_url = url.rstrip("/")
        self.key = key
        self.account_name = account_name
        self.account_id = account_id

    def _get(
        self,
        endpoint: str,
        params: dict,
        error_prefix: str,
        *,
        timeout: int = 10,
        max_retries: int = 1,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> dict:
        query_string = urlencode({"api-key": self.key, **params})
        url = f"{self.base_url}/openApi/{endpoint}?{query_string}"
        attempts = max(1, int(max_retries))
        for attempt in range(1, attempts + 1):
            if cancel_check and cancel_check():
                raise KeyboardInterrupt()
            try:
                with urllib.request.urlopen(_api_request(url), timeout=timeout) as resp:
                    response = json.loads(resp.read().decode())
            except urllib.error.HTTPError as e:
                detail, retryable = _http_error_detail(e, self.key)
                if attempt < attempts and retryable:
                    _sleep_interruptible(min(1.5 * attempt, 4.0), cancel_check)
                    continue
                raise FofaAPIError(f"{error_prefix}: {detail}") from None
            except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as e:
                detail = _redact_sensitive(e, self.key)
                if attempt < attempts:
                    _sleep_interruptible(min(1.5 * attempt, 4.0), cancel_check)
                    continue
                raise FofaAPIError(f"{error_prefix}: {detail}") from None
            except Exception as e:
                raise FofaAPIError(f"{error_prefix}: {_redact_sensitive(e, self.key)}") from None

            if not isinstance(response, dict):
                raise FofaAPIError(f"{error_prefix}: 接口需要返回 JSON 对象")
            code = response.get("code")
            if code not in (200, "200"):
                detail = response.get("message") or response.get("msg") or f"状态码 {code if code is not None else '未知'}"
                redacted = _redact_sensitive(detail, self.key)
                retryable_code = (
                    not isinstance(code, bool)
                    and code is not None
                    and str(code).strip() in {"429", "500", "502", "503", "504"}
                )
                if attempt < attempts and (retryable_code or _is_retryable_api_error(detail)):
                    _sleep_interruptible(min(1.5 * attempt, 4.0), cancel_check)
                    continue
                raise FofaAPIError(f"{error_prefix}: {redacted}")
            data = response.get("data")
            if not isinstance(data, dict):
                raise FofaAPIError(f"{error_prefix}: Hunter 接口的 data 需要是 JSON 对象")
            return data
        raise FofaAPIError(f"{error_prefix}: 请求失败")

    def get_usage(self) -> dict:
        data = self._get("userInfo", {}, "获取用量失败", max_retries=2)
        account_type = _config_text(data.get("type"))
        usage = {"hunter_account_type": _redact_sensitive(account_type, self.key), "rest_equity_point": None}
        if account_type == "个人账号":
            usage.update(rest_free_point=None, day_free_point=None)
        for name in _HUNTER_POINT_LABELS:
            try:
                points = int(str(data.get(name)))
            except ValueError:
                continue
            if points >= -1:
                usage[name] = points
        if account_type in {"企业账号", "企业子账号"}:
            profile = data.get("enterprise_info")
            if isinstance(profile, dict):
                usage.update(
                    username=_config_text(profile.get("account")),
                    hunter_order_start=_config_text(profile.get("start_time")),
                    hunter_order_end=_config_text(profile.get("end_time")),
                )
        else:
            profile = data.get("personal_info")
            if isinstance(profile, dict):
                usage["username"] = _config_text(profile.get("username"))
                if account_type == "个人账号":
                    charge = profile.get("is_charge")
                    usage["hunter_phone"] = _config_text(profile.get("phone"))
                    usage["hunter_is_charge"] = charge if isinstance(charge, bool) else None
        return usage

    @staticmethod
    def _parse_search_page(data: dict) -> tuple[int, list[dict]]:
        try:
            total = max(0, int(data["total"]))
        except (KeyError, TypeError, ValueError, OverflowError):
            raise InvalidResponseError("Hunter 查询失败: 响应中的 total 无效") from None
        rows = data.get("arr")
        if rows is None:
            rows = []
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise InvalidResponseError("Hunter 查询失败: 响应中的 arr 需要是对象列表")
        return total, rows

    def search(
        self,
        query: str,
        *,
        size: int,
        fields: list[str],
        max_retries: int = 3,
        page_interval: float = HUNTER_PAGE_INTERVAL,
        time_range: str = HUNTER_TIME_RANGE_DEFAULT,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> SearchStats[dict]:
        """按所选数量分页拉取 Hunter 结果，保留原生结果字典。"""
        fields = list(dict.fromkeys(fields))
        unknown_fields = set(fields) - HUNTER_FIELD_NAMES
        if unknown_fields:
            raise FofaAPIError(f"Hunter 不支持返回字段 {', '.join(sorted(unknown_fields))}")
        time_window = _hunter_time_window(time_range)
        target = max(1, min(int(size), HUNTER_PREVIEW_MAX_SIZE))
        encoded_query = base64.urlsafe_b64encode(query.encode("utf-8")).decode("ascii")
        fields_param = ",".join(fields)
        total = 0
        results: list[dict] = []
        unique_ips: set[str] = set()
        total_consume: Optional[int] = None
        consume_quota_text = ""
        rest_quota_text = ""
        partial = False
        page_issue = None
        pages_fetched = 0
        page = 1
        page_size = min(target, HUNTER_PAGE_MAX_SIZE)

        while len(results) < target:
            if cancel_check and cancel_check():
                raise KeyboardInterrupt()
            if page > 1 and page_interval > 0:
                _sleep_interruptible(page_interval, cancel_check)
            try:
                params = {
                    "search": encoded_query,
                    "page": page,
                    "page_size": page_size,
                    "is_web": 3,
                    "fields": fields_param,
                }
                if time_window is not None:
                    params["start_time"], params["end_time"] = time_window
                data = self._get(
                    "search",
                    params,
                    "Hunter 查询失败",
                    timeout=45,
                    max_retries=max_retries,
                    cancel_check=cancel_check,
                )
                page_total, rows = self._parse_search_page(data)
            except FofaAPIError as e:
                if page == 1:
                    raise
                page_issue = QueryError.capture(e, self.key)
                break

            if page == 1 or page_total > total:
                total = page_total
            pages_fetched += 1
            remaining = target - len(results)
            kept_rows = rows[:remaining]
            page_results = [{name: row[name] for name in fields if name in row} for row in kept_rows]
            for row in kept_rows:
                if isinstance(row.get("ip"), str) and row["ip"]:
                    unique_ips.add(row["ip"])
            results.extend(page_results)
            _account_cache.note_usage(len(page_results), self)

            page_consume = _hunter_quota_number(data.get("consume_quota"))
            page_consume_text = _hunter_quota_text(data.get("consume_quota"), self.key)
            page_rest_text = _hunter_quota_text(data.get("rest_quota"), self.key)
            if page_consume is not None:
                total_consume = (total_consume or 0) + page_consume
            if pages_fetched == 1:
                consume_quota_text = page_consume_text
            elif total_consume is not None:
                consume_quota_text = f"消耗积分：{total_consume}"
            if page_rest_text:
                rest_quota_text = page_rest_text

            if not rows:
                if page > 1 and len(results) < min(target, total):
                    partial = True
                break
            if len(rows) < page_size or (total > 0 and len(results) >= total):
                break
            page += 1

        stats = SearchStats(
            total=total,
            unique_ips=len(unique_ips),
            results=results,
            total_quota_used=total_consume if total_consume is not None else 0,
            partial=partial,
            consume_quota=total_consume,
            consume_quota_text=consume_quota_text,
            rest_quota_text=rest_quota_text,
        )
        if page_issue:
            stats.mark_partial(page_issue)
        return stats


def _nonnegative_count(value: object) -> int | None:
    if isinstance(value, str) and value.strip().isdecimal():
        try:
            value = int(value)
        except ValueError:
            return None
    return value if type(value) is int and value >= 0 else None


@dataclass
class _FofaBudget:
    """同一凭据在本进程内共享的保护限额，与展示和成功计次分开。"""

    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False, compare=False)
    requests_left: int | None = None
    rows_left: int | None = None
    blocked: str = ""
    pending: int = 0
    pending_rows: int = 0
    attempts: int = 0
    rows_used: int = 0

    def checkpoint(self) -> tuple[int, int]:
        with self._lock:
            return self.attempts, self.rows_used

    def refresh(self, info: dict, checkpoint: tuple[int, int]) -> None:
        # 即使是首次读取余额，也要扣除余额请求发出后已结算的用量。
        relay = info.get("relay")
        requests = _nonnegative_count(info.get("today_remaining" if relay else "remain_api_query"))
        rows = _nonnegative_count(info.get("remain_api_query" if relay else "remain_api_data"))
        attempts_at_start, rows_at_start = checkpoint
        with self._lock:
            fresh = self.attempts == attempts_at_start and not self.pending
            if requests is not None:
                left = max(0, requests - (self.attempts - attempts_at_start))
                self.requests_left = left if fresh or self.requests_left is None else min(left, self.requests_left)
            if rows is not None:
                left = max(0, rows - (self.rows_used - rows_at_start))
                self.rows_left = left if fresh or self.rows_left is None else min(left, self.rows_left)

    def check_available(self, size: int, *, reserve: bool = False) -> None:
        with self._lock:
            if self.blocked:
                raise FofaQueryBlocked(self.blocked)
            if self.requests_left is not None and self.requests_left <= self.pending:
                raise FofaQueryBlocked("FOFA 可用查询次数已用尽，已停止查询以避免消耗 F 点")
            if self.rows_left is not None and self.rows_left < size + self.pending_rows:
                raise FofaQueryBlocked("FOFA 剩余数据量不足以覆盖本次请求，已停止查询以避免消耗 F 点")
            if reserve:
                self.pending += 1
                self.pending_rows += size

    def finish(self, size: int, returned: int | None) -> None:
        with self._lock:
            self.pending -= 1
            self.pending_rows -= size
            # 请求失败时无法证明未计费，保留预留量直至新的账号快照。
            used = size if returned is None else returned
            self.attempts += 1
            self.rows_used += used
            if self.requests_left is not None:
                self.requests_left = max(0, self.requests_left - 1)
            if self.rows_left is not None:
                self.rows_left = max(0, self.rows_left - used)

    def check_response(self, data: dict, http_status: int | None = None, *, key: str = "") -> str:
        """正数费用信号锁住该凭据。成功响应可保留本页，拒绝响应禁止重试。"""
        for name in ("consumed_fpoint", "required_fpoints", "consumed_fpoints", "required_fpoint"):
            try:
                positive = float(data.get(name, 0)) > 0
            except (ValueError, TypeError, OverflowError):
                continue
            if positive:
                with self._lock:
                    self.blocked = "FOFA 报告本次涉及 F 点，已停止该账号后续查询，请核对账单"
                if http_status or data.get("error") or not isinstance(data.get("results"), list):
                    raise FofaQueryBlocked(self.blocked) from None
                return self.blocked
        if not http_status and not data.get("error") and "results" in data:
            return ""
        message = str(data.get("errmsg") or data.get("message") or data.get("msg") or "")
        if http_status == 402 or re.search(
            r"F\s*点|F[-_ ]?points?|(?:额度|配额|余额|次数|数据量).{0,12}(?:用尽|耗尽|不足|用完|超限|上限)|"
            r"(?:超出|超过).{0,10}(?:额度|配额|次数|数据量)|quota (?:exceeded|exhausted)|insufficient (?:credits|balance)",
            message, re.I,
        ):
            with self._lock:
                self.requests_left = 0
            raise FofaQueryBlocked("FOFA 返回额度或 F 点限制，已停止查询，请核对账号额度") from None
        if http_status in (401, 403) or re.search(
            r"无权限|权限不足|没有权限|无权访问|没有.{1,10}权限|permission denied", message, re.I,
        ):
            if http_status in (401, 403):
                detail = _redact_sensitive(message.strip(), key) if message.strip() else ""
                if detail:
                    raise FofaQueryBlocked(
                        f"FOFA 拒绝访问（HTTP {http_status}: {detail}），已停止本次任务，请核对账号权限或接口配置"
                    ) from None
                raise FofaQueryBlocked(
                    f"FOFA 拒绝访问（HTTP {http_status}），已停止本次任务，请核对账号权限、接口地址或网络环境"
                ) from None
            raise FofaQueryBlocked("FOFA 拒绝访问，已停止本次任务，请核对账号权限") from None
        return ""


class FofaClient:
    """FOFA API 客户端"""

    def __init__(self, url: str, key: str, info_api: str = "", *, account_name: str = "", account_id: str = ""):
        self.base_url = url.rstrip("/")
        self.key = key
        self.info_api = info_api  # 中转站账户信息 API（由 _detect_relay_info_api 自动填充）
        self.account_name = account_name
        self.account_id = account_id

    def _budget(self) -> _FofaBudget:
        return _account_cache.budget(self)

    def get_usage(self) -> dict:
        budget = self._budget()
        checkpoint = budget.checkpoint()
        info = self._get_usage_relay() if self.info_api else self._get_usage_standard()
        budget.refresh(info, checkpoint)
        return info

    def _get_usage_standard(self) -> dict:
        api_url = f"{self.base_url}/api/v1/info/my?key={quote(self.key, safe='')}"
        data = _read_api_json(api_url, self.key, "获取用量失败")
        if data.get("error"):
            detail = _redact_sensitive(data.get("errmsg", "未知错误"), self.key)
            raise FofaAPIError(f"获取用量失败: {detail}")
        # relay 是专用账户接口的展示标记，由适配器设置。
        data.pop("relay", None)
        return data

    def _get_usage_relay(self) -> dict:
        """通过中转站自定义 API 获取账户信息并归一化为标准字段。"""
        data = _read_api_json(self.info_api, self.key, "获取用量失败")
        usage = {
            "isvip": bool(data.get("valid", False)),
            "remain_api_query": data.get("totalRemaining", "N/A"),
            "expiration": data.get("expireTime", "N/A"),
            "today_remaining": data.get("todayRemaining"),
            "first_used": data.get("firstUsedAt"),
            "relay": True,
        }
        if isinstance(data.get("username"), str):
            usage["username"] = data["username"]
        return usage

    def search(
        self,
        query: str,
        size: int = 100,
        page: int = 1,
        fields: Optional[str] = None,
        full: bool = False,
        max_retries: int = 3,
        retry_callback: Optional[Callable[[int, int, Exception], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> SearchStats[FofaResult]:
        if fields is None:
            fields = DEFAULT_FIELDS
        else:
            fields = _api_fields(fields)

        qbase64 = base64.b64encode(query.encode()).decode()
        # 参数一律 URL 编码：base64 字母表含 '+'，未编码时可能被服务端
        # 按表单规则解码为空格，导致查询语句被破坏
        url = (
            f"{self.base_url}/api/v1/search/all"
            f"?key={quote(self.key, safe='')}"
            f"&qbase64={quote(qbase64, safe='')}"
            f"&size={size}&page={page}&fields={quote(fields, safe='')}"
        )
        if full:
            url += "&full=true"

        budget = self._budget()
        for attempt in range(1, max_retries + 1):
            if cancel_check and cancel_check():
                raise KeyboardInterrupt()
            budget.check_available(size, reserve=True)
            returned = None
            try:
                with urllib.request.urlopen(_api_request(url), timeout=45) as resp:
                    data = json.loads(resp.read().decode())
            except urllib.error.HTTPError as e:
                parsed = _http_error_payload(e)
                budget.check_response(parsed, e.code, key=self.key)
                detail, retryable = _http_error_detail(e, self.key, parsed=parsed)
                retry_error = FofaAPIError(detail)
                if attempt >= max_retries or not retryable:
                    raise FofaAPIError(f"请求失败: {retry_error}") from None
            except Exception as e:
                retry_error = FofaAPIError(_redact_sensitive(e, self.key))
                if attempt >= max_retries:
                    raise FofaAPIError(f"请求失败: {retry_error}") from None
            else:
                if not isinstance(data, dict):
                    raise InvalidResponseError("FOFA 查询响应格式异常，预期为 JSON 对象")
                reason = budget.check_response(data, key=self.key)
                if not data.get("error"):
                    try:
                        stats = self._parse_search_results(data, fields)
                    except FofaAPIError:
                        if reason:
                            raise FofaQueryBlocked(reason) from None
                        raise
                    returned = len(stats.results)
                    # 完整解析后才记一次成功。合法零结果仍消耗一次查询。
                    _account_cache.note_usage(returned, self)
                    if reason:
                        stats.mark_partial(QueryError(ErrorKind.BLOCKED, reason))
                    return stats
                errmsg = data.get("errmsg", "未知错误")
                retry_error = FofaAPIError(f"API 错误: {_redact_sensitive(errmsg, self.key)}")
                if attempt >= max_retries or not _is_retryable_api_error(errmsg):
                    raise retry_error
            finally:
                budget.finish(size, returned)
            budget.check_available(size)
            if retry_callback:
                retry_callback(attempt, max_retries, retry_error)
            _sleep_interruptible(_retry_sleep_seconds(retry_error, attempt), cancel_check)
        raise FofaAPIError("请求失败，未执行查询")

    @staticmethod
    def _parse_search_results(data: dict, fields: str) -> SearchStats[FofaResult]:
        """缺少响应字段时不能推断为零结果，否则预览会缓存这次失败。"""
        total = _nonnegative_count(data.get("size"))
        if total is None:
            raise InvalidResponseError("FOFA 查询响应缺少有效的 size，预期为非负整数")
        rows = data.get("results")
        if not isinstance(rows, list):
            raise InvalidResponseError("FOFA 查询响应缺少有效的 results，预期为数组")
        results = []
        fields_list = _field_names(fields) or list(DEFAULT_FIELD_LIST)
        unique_ips = set()
        for item in rows:
            if isinstance(item, str):
                item = [item]
            elif not isinstance(item, list):
                raise InvalidResponseError("FOFA 查询响应的结果行格式异常")
            result = FofaResult()
            result._extra = {}
            for i, field in enumerate(fields_list):
                value = item[i] if len(item) > i else ""
                if field in KNOWN_FIELDS:
                    setattr(result, field, value)
                else:
                    result._extra[field] = value
            if "domain" in fields_list and result.host and not result.domain:
                result.domain = _infer_domain_from_host(result.host)
            results.append(result)
            if result.ip:
                unique_ips.add(result.ip)

        return SearchStats(
            total=total,
            unique_ips=len(unique_ips),
            results=results,
            total_quota_used=len(results),
        )

    def search_all_efficient(
        self,
        query: str,
        max_size: int = 0,
        fields: Optional[str] = None,
        *,
        api_rate_limit: float = 5.0,
        full: bool = False,
        progress_callback: Optional[callable] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> SearchStats[FofaResult]:
        if fields is None:
            fields = DEFAULT_FIELDS
        else:
            fields = _api_fields(fields)
        fields = _append_missing_fields(fields, ["lastupdatetime", "host"])

        all_results = []
        seen_hosts = set()
        unique_ips = set()
        total_estimated = 0
        total_quota_used = 0
        current_rate_limit = max(float(api_rate_limit), 0.0)
        max_rate_limit = 60.0

        def trigger_cb(event, **kwargs):
            if progress_callback:
                progress_callback({"event": event, **kwargs})

        def adaptive_retry_callback(stage: str, batch_no: int = 0):
            def on_retry(attempt: int, max_attempts: int, error: Exception):
                nonlocal current_rate_limit
                err_text = str(error)
                if _is_retryable_api_error(err_text):
                    current_rate_limit = min(
                        max_rate_limit,
                        max(current_rate_limit * 1.8, current_rate_limit + 5, 10),
                    )
                else:
                    current_rate_limit = min(
                        max_rate_limit,
                        max(current_rate_limit * 1.5, current_rate_limit + 2),
                    )
                trigger_cb(
                    EVENT_RETRY,
                    stage=stage,
                    batch_num=batch_no,
                    attempt=attempt,
                    max_attempts=max_attempts,
                    error=err_text,
                    rate_limit=current_rate_limit,
                )

            return on_retry

        count_stats = self.search(
            query,
            size=1,
            page=1,
            fields=fields,
            full=full,
            retry_callback=adaptive_retry_callback("count"),
            cancel_check=cancel_check,
        )
        total_quota_used += 1
        total_estimated = count_stats.total
        if count_stats.issue("fofa", self.key):
            return replace(count_stats, total_quota_used=total_quota_used)

        _sleep_interruptible(current_rate_limit, cancel_check)

        if total_estimated == 0:
            trigger_cb(EVENT_NO_MATCH)
            return SearchStats(
                total=0,
                unique_ips=0,
                results=[],
                total_quota_used=total_quota_used,
            )

        stop_issue = None
        target_count = min(total_estimated, max_size) if max_size > 0 else total_estimated
        trigger_cb(
            EVENT_INIT,
            total_estimated=total_estimated,
            target_count=target_count,
            max_size=max_size,
        )

        before_time = None
        batch_num = 0
        interrupted = False

        try:
            while True:
                if cancel_check and cancel_check():
                    raise KeyboardInterrupt()
                remaining = target_count - len(all_results)
                if remaining <= 0:
                    break
                min_tail_size = 1000 if target_count > FOFA_PAGE_MAX_SIZE else 0
                request_size = min(FOFA_PAGE_MAX_SIZE, max(remaining, min_tail_size))

                if before_time:
                    range_query = f'({query}) && before="{before_time:%Y-%m-%d %H:%M:%S}"'
                else:
                    range_query = query

                try:
                    slice_stats = self.search(
                        range_query,
                        size=request_size,
                        page=1,
                        fields=fields,
                        full=full,
                        retry_callback=adaptive_retry_callback("batch", batch_num + 1),
                        cancel_check=cancel_check,
                    )
                except FofaAPIError as e:
                    if all_results:
                        interrupted = True
                        issue = QueryError.capture(e, self.key)
                        if issue.stops_batch:
                            stop_issue = issue
                        trigger_cb(
                            EVENT_ERROR_PARTIAL,
                            error=issue.message,
                            fetched=len(all_results),
                            target_count=target_count,
                            total_estimated=total_estimated,
                        )
                        break
                    raise
                total_quota_used += len(slice_stats.results)
                stop_issue = slice_stats.issue("fofa", self.key)
                if stop_issue:
                    interrupted = True
                if current_rate_limit > api_rate_limit:
                    current_rate_limit = max(api_rate_limit, current_rate_limit * 0.9)

                if not slice_stats.results:
                    break

                new_count = 0
                batch_min_time = None
                for r in slice_stats.results:
                    if r.host and r.host not in seen_hosts:
                        seen_hosts.add(r.host)
                        all_results.append(r)
                        new_count += 1
                        if r.ip:
                            unique_ips.add(r.ip)
                    if r.lastupdatetime:
                        if batch_min_time is None or r.lastupdatetime < batch_min_time:
                            batch_min_time = r.lastupdatetime

                batch_num += 1
                dup_rate = (
                    (len(slice_stats.results) - new_count)
                    / len(slice_stats.results)
                    * 100
                    if len(slice_stats.results) > 0
                    else 0
                )

                trigger_cb(
                    EVENT_PROGRESS,
                    batch_num=batch_num,
                    new_count=new_count,
                    dup_rate=dup_rate,
                    fetched=len(all_results),
                    total_estimated=total_estimated,
                    target_count=target_count,
                    total_quota_used=total_quota_used,
                    rate_limit=current_rate_limit,
                )

                if stop_issue:
                    break
                if len(all_results) >= target_count:
                    trigger_cb(
                        EVENT_TARGET_REACHED,
                        fetched=len(all_results),
                        total_estimated=total_estimated,
                        target_count=target_count,
                    )
                    break

                if len(slice_stats.results) < request_size:
                    break

                if batch_min_time:
                    try:
                        next_before = datetime.strptime(
                            batch_min_time, "%Y-%m-%d %H:%M:%S"
                        ) - timedelta(seconds=1)
                    except (ValueError, TypeError, OverflowError):
                        break
                    # 中转站忽略 before 或返回重复窗口时，必须停止，避免无限扣费。
                    if before_time is not None and next_before >= before_time:
                        interrupted = True
                        trigger_cb(
                            EVENT_ERROR_PARTIAL,
                            error="时间游标未推进，已停止重复查询",
                            fetched=len(all_results),
                            target_count=target_count,
                            total_estimated=total_estimated,
                        )
                        break
                    before_time = next_before
                else:
                    break

                _sleep_interruptible(current_rate_limit, cancel_check)
        except KeyboardInterrupt:
            interrupted = True
            trigger_cb(EVENT_INTERRUPTED)

        if max_size > 0 and len(all_results) > max_size:
            all_results = all_results[:max_size]
            unique_ips = set(r.ip for r in all_results if r.ip)

        trigger_cb(
            EVENT_DONE,
            interrupted=interrupted,
            fetched=len(all_results),
            total_estimated=total_estimated,
            target_count=target_count,
            unique_ips=len(unique_ips),
            total_quota_used=total_quota_used,
        )

        stats = SearchStats(
            total=total_estimated,
            unique_ips=len(unique_ips),
            results=all_results,
            total_quota_used=total_quota_used,
            partial=interrupted,
        )
        if stop_issue:
            stats.mark_partial(stop_issue)
        return stats


# ============ 导出相关 ============


def build_url(r: FofaResult) -> str:
    """根据 host、protocol、port 组装完整 URL"""
    if not r.host:
        return ""
    if re.match(r"^https?://", r.host, re.I):
        return r.host

    parsed = urlparse(f"//{r.host}")
    try:
        host_has_port = parsed.port is not None
    except ValueError:
        host_has_port = False

    protocol = (
        r.protocol.lower()
        if r.protocol
        else ("https" if r.port in _URL_HTTPS_PORTS else "http")
    )
    # 处理协议字段中的脏数据，例如 "http,https" 或 "socks5"
    if "," in protocol:
        protocol = protocol.split(",")[0]

    if not host_has_port and r.port:
        if _URL_DEFAULT_PORTS.get(protocol) == r.port:
            return f"{protocol}://{r.host}"
        return f"{protocol}://{r.host}:{r.port}"

    return f"{protocol}://{r.host}"


@dataclass(frozen=True, slots=True)
class PreviewResult:
    """单个来源的预览。成功时保留统计和字典行，失败时仍能报告账号与执行语句。"""

    account_id: str
    cache_scope: str
    query: str = ""
    columns: list[str] = field(default_factory=list)
    stats: SearchStats[dict] | None = None
    error: QueryError | None = None

    def __post_init__(self) -> None:
        if (self.stats is None) == (self.error is None):
            raise ValueError("预览必须有查询统计或失败原因，二者只能有一个")

    def _metadata(self) -> dict:
        data = {
            "account_id": self.account_id,
            "cache_scope": self.cache_scope,
            "total": self.stats.total if self.stats is not None else None,
        }
        if self.stats is not None:
            data.update(self.stats.quota_payload())
        return data

    def single_payload(self, provider: str, account_name: str) -> dict:
        stats = self.stats
        if stats is None:
            raise ValueError("失败的预览没有单源数据")
        unique_ips = stats.unique_ips
        if (stats.results and not unique_ips and "ip" not in self.columns
                and not any("ip" in row for row in stats.results)):
            unique_ips = None
        data = {
            **self._metadata(), "provider": provider, "account_name": account_name,
            "columns": self.columns, "results": stats.results, "unique_ips": unique_ips,
        }
        if stats.partial:
            data["partial"] = True
            if stats.partial_error:
                data["partial_error"] = stats.partial_error
        return data

    def source_payload(self) -> dict:
        stats = self.stats
        data = {**self._metadata(), "query": self.query, "returned": 0, "error": ""}
        if self.error:
            data["error"] = self.error.message
        elif stats is not None:
            data["returned"] = len(stats.results)
            if stats.partial:
                data["error"] = stats.partial_error
        return data


def _preview_search(
    client: FofaClient | HunterClient, query: str, fields: str, size: int, *, full: bool = False,
    hunter_time_range: str = HUNTER_TIME_RANGE_DEFAULT, web_secret: str = "", aggregate: bool = False,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> PreviewResult:
    provider = "hunter" if isinstance(client, HunterClient) else "fofa"
    scope = _preview_cache_scope(client.base_url, client.key, provider)
    reported_query = _redact_sensitive(query, client.key, web_secret, redact_key_param=False) if aggregate else ""
    try:
        if isinstance(client, HunterClient):
            columns = _field_names(fields) or HUNTER_DEFAULT_FIELD_LIST
            stats = client.search(
                query, size=size, fields=columns, time_range=hunter_time_range,
                cancel_check=cancel_check,
            )
            rows = stats.results
        else:
            fields = fields or DEFAULT_FIELDS
            columns = _field_names(fields)
            stats = client.search(query, size=size, fields=fields, full=full, cancel_check=cancel_check)
            rows = []
            has_url = "url" in columns
            for result in stats.results:
                row = result.to_dict()
                if has_url:
                    row["url"] = build_url(result)
                rows.append(row)
        issue = stats.issue(provider, client.key, web_secret)
        # 浅拷贝避免保留两份 FOFA 结果，也不改写客户端对象或 Hunter 原生数组。
        page = replace(stats, results=rows)
        if issue:
            page.mark_partial(issue)
        return PreviewResult(client.account_id, scope, reported_query, columns, stats=page)
    except Exception as exc:
        error = QueryError.capture(exc, client.key, web_secret)
        return PreviewResult(client.account_id, scope, reported_query, error=error)


def _aggregate_preview_payload(sources: dict[str, PreviewResult], columns: list[str]) -> dict:
    # 空列表也代表来源成功，两个来源均失败时仍保留各自的报告。
    completed = {name: result.stats for name, result in sources.items() if result.stats is not None}
    results = _merge_aggregate_records({name: stats.results for name, stats in completed.items()}, columns)
    return {
        "provider": "aggregate",
        "columns": columns,
        "results": results,
        "unique_ips": len({row["ip"] for row in results if row["ip"]}),
        "partial": any(stats.partial for stats in completed.values()) or 0 < len(completed) < len(sources),
        "sources": {name: source.source_payload() for name, source in sources.items()},
    }


def _aggregate_provider_fields(provider: str, columns: list[str]) -> str:
    index = AGGREGATE_PROVIDERS.index(provider)
    col_set = set(columns)
    fields = dict.fromkeys(
        AGGREGATE_FIELD_MAP[column][index]
        for column in (*_AGGREGATE_ENDPOINT_FIELDS, *columns)
        if column in AGGREGATE_FIELD_MAP and AGGREGATE_FIELD_MAP[column][index]
    )
    if provider == "hunter":
        fields["domain"] = None
        if "country" in col_set:
            fields["province"] = None
            fields["city"] = None
        if "city" in col_set:
            fields["country"] = None
    elif provider == "fofa":
        if "server" in col_set:
            fields["header"] = None
        if "country" in col_set:
            fields["region"] = None
            fields["city"] = None
    return ",".join(fields)


def _aggregate_ip(value: object) -> str:
    try:
        return str(ipaddress.ip_address(_config_text(value)))
    except ValueError:
        return ""


def _aggregate_port(value: object) -> Optional[int]:
    text = str(value).strip()
    if re.fullmatch(r"[0-9]{1,5}", text) and 1 <= int(text) <= 65535:
        return int(text)
    return None


def _aggregate_origin(address: str) -> tuple[str, Optional[int], str]:
    """提取可比较的主机、端口和 URL 协议，裸 IPv6 地址无需带方括号。"""
    if any(ord(char) < 32 for char in address):
        return "", None, ""
    ip = _aggregate_ip(address)
    if ip:
        return ip, None, ""
    try:
        parsed = urlparse(address if "://" in address else f"//{address}")
        host = parsed.hostname or ""
        if parsed.username is not None or any(char.isspace() or char in "/\\?#" for char in host):
            return "", None, ""
        host = _aggregate_ip(host) or host.rstrip(".").encode("idna").decode("ascii").lower()
        return host, parsed.port, parsed.scheme.lower()
    except (ValueError, UnicodeError):
        return "", None, ""


_HTTP_STATUS_LINE_RE = re.compile(r"(?:^|\r?\n\r?\n)[ \t]*HTTP/\d+(?:\.\d+)?\s+([1-5]\d{2})(?:\s|$)", re.IGNORECASE)
_HTTP_SERVER_HEADER_RE = re.compile(r"(?:^|\r?\n)server\s*:\s*([^\r\n]+)", re.IGNORECASE)
_ISO_DATETIME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?$")
_REGION_SUFFIX_RE = re.compile(r"(?:壮族|回族|维吾尔)?自治区$|特别行政区$|[省市]$")
_AGGREGATE_PLACEHOLDERS = frozenset({"-", "—", "无", "未知", "unknown", "none", "n/a"})
_SAR_TO_COUNTRY = {"香港": "中国香港", "澳门": "中国澳门", "台湾": "中国台湾"}


def _clean_aggregate_text(value: object, *, collapse_ws: bool = False, drop_placeholders: bool = False) -> str:
    text = _config_text(value)
    if collapse_ws and text:
        text = re.sub(r"\s+", " ", text).strip()
    if drop_placeholders and (not text or text in _AGGREGATE_PLACEHOLDERS or text.lower() in _AGGREGATE_PLACEHOLDERS):
        return ""
    return text


def _aggregate_status_code(value: object, *, from_header: bool = False) -> Optional[int]:
    if from_header:
        text = _config_text(value)
        if not text:
            return None
        codes = [int(m.group(1)) for m in _HTTP_STATUS_LINE_RE.finditer(text)]
        if not codes:
            return None
        final = [code for code in codes if code >= 200]
        return final[-1] if final else codes[0]
    if isinstance(value, bool) or value is None:
        return None
    text = str(value).strip()
    if re.fullmatch(r"[1-5][0-9]{2}", text):
        return int(text)
    return None


def _aggregate_server_from_header(value: object) -> str:
    text = _config_text(value)
    if not text:
        return ""
    match = _HTTP_SERVER_HEADER_RE.search(text)
    return _clean_aggregate_text(match.group(1), collapse_ws=True, drop_placeholders=True) if match else ""


def _normalize_aggregate_updated_at(value: object) -> str:
    text = _config_text(value)
    if not text or text in {"-", "—"}:
        return ""
    match = _ISO_DATETIME_RE.fullmatch(text)
    if match:
        return f"{match.group(1)} {match.group(2)}"
    return text


def _normalize_aggregate_country(value: object) -> str:
    text = _config_text(value)
    if not text or text in {"-", "—", "未知"} or text.lower() in {"unknown", "none", "n/a"}:
        return ""
    upper = text.upper()
    if upper in _COUNTRY_CODE_TO_ZH:
        return _COUNTRY_CODE_TO_ZH[upper]
    lower = text.lower()
    if lower in _COUNTRY_ALIASES_TO_ZH:
        return _COUNTRY_ALIASES_TO_ZH[lower]
    return _COUNTRY_ALIASES_TO_ZH.get(text, text)


def _normalize_aggregate_region(value: object) -> str:
    text = _config_text(value)
    if not text or text in {"-", "—", "未知"} or text.lower() in {"unknown", "none", "n/a"}:
        return ""
    collapsed = re.sub(r"\s+", " ", text.lower())
    lower = re.sub(r" (?:province|municipality|autonomous region|sheng|shi)$", "", collapsed).strip()
    if lower in _REGION_EN_TO_ZH:
        return _REGION_EN_TO_ZH[lower]
    if any("\u4e00" <= ch <= "\u9fff" for ch in text):
        cleaned = re.sub(r"^中国(?=(?:香港|澳门|台湾))", "", text)
        cleaned = _REGION_SUFFIX_RE.sub("", cleaned)
        return cleaned or text
    return text


def _normalize_aggregate_city(value: object, country: str = "") -> str:
    text = _config_text(value)
    if not text or text in {"-", "—", "未知"} or text.lower() in {"unknown", "none", "n/a"}:
        return ""
    if country and country not in {"中国香港", "中国澳门", "新加坡"} and _normalize_aggregate_country(text) == country:
        return ""
    collapsed = re.sub(r"\s+", " ", text.lower())
    if collapsed in _CITY_EN_TO_ZH:
        return _CITY_EN_TO_ZH[collapsed]
    lower = re.sub(r" (?:city|shi)$", "", collapsed).strip()
    if lower in _CITY_EN_TO_ZH:
        return _CITY_EN_TO_ZH[lower]
    if any("\u4e00" <= ch <= "\u9fff" for ch in text):
        cleaned = re.sub(r"^中国(?=(?:香港|澳门|台湾))", "", text)
        cleaned = re.sub(r"特别行政区$", "", cleaned)
        if cleaned in _CITY_ZH_TO_EN:
            return cleaned
        if len(cleaned) > 2 and cleaned.endswith("市"):
            cleaned = cleaned[:-1]
        return cleaned or text
    return text


def _aggregate_record(record: dict, provider: str, columns: list[str]) -> tuple[dict, tuple | None]:
    index = AGGREGATE_PROVIDERS.index(provider)
    row = {
        column: (record.get(source_field) if source_field else None)
        for column in dict.fromkeys((*_AGGREGATE_ENDPOINT_FIELDS, *columns))
        if column in AGGREGATE_FIELD_MAP
        for source_field in (AGGREGATE_FIELD_MAP[column][index],)
    }
    ip = _aggregate_ip(row["ip"])
    address = _config_text(row["url"])
    domain = _clean_aggregate_text(record.get("domain"), drop_placeholders=True) if provider == "hunter" else ""
    url_host, url_port, scheme = _aggregate_origin(address or domain or ip)
    host = url_host
    host_ip = _aggregate_ip(host)
    if not ip and not row["ip"]:
        ip = host_ip
    host_conflict = bool(host_ip and ip and host_ip != ip)
    if domain:
        site, site_port, site_scheme = _aggregate_origin(domain)
        if not site or site_port is not None or site_scheme or any(char in domain for char in "/?#"):
            host_conflict = True
        elif host_ip and not _aggregate_ip(site):
            # Hunter 可同时返回按 IP 访问的 URL 和站点域名，同 IP 上的虚拟主机需分开。
            host = site
        elif site != host:
            host_conflict = True
    protocol = _config_text(row["protocol"]).lower()
    transport = _config_text(row["base_protocol"]).lower()
    port = _aggregate_port(row["port"])
    conflict = (
        host_conflict or url_port == 0 or (port is not None and url_port is not None and port != url_port)
        or (row["port"] not in ("", None) and port is None)
        or (bool(protocol and scheme) and protocol != scheme)
    )
    protocol = protocol or scheme
    valid_protocol = re.fullmatch(r"[a-z][a-z0-9+.-]*", protocol) is not None
    default_ports = {"http": 80, "https": 443}
    default_port = default_ports.get(protocol)
    if port is None:
        if url_port is None:
            port = default_ports.get(scheme)
        elif url_port > 0:
            port = url_port

    display_host = host or ip
    authority = f"[{display_host}]" if ":" in display_host else display_host
    if authority and port is not None and port != default_port:
        authority += f":{port}"
    if host and scheme and address:
        if conflict or (host == url_host and (url_port is not None or port == default_port)):
            display_url = address
        else:
            display_url = urlparse(address)._replace(netloc=authority).geturl()
    else:
        display_url = f"{protocol}://{authority}" if valid_protocol and authority and port is not None else authority
    row.update(url=display_url, ip=ip, port=port, protocol=protocol, base_protocol=transport)
    if "status_code" in row:
        row["status_code"] = _aggregate_status_code(row["status_code"], from_header=(provider == "fofa"))
    if "title" in row:
        row["title"] = _clean_aggregate_text(row["title"], collapse_ws=True)
    for text_col in ("domain", "company", "icp", "org", "os", "server"):
        if text_col in row:
            row[text_col] = _clean_aggregate_text(row[text_col], collapse_ws=True, drop_placeholders=True)
    if provider == "fofa" and "server" in row and not row["server"]:
        row["server"] = _aggregate_server_from_header(record.get("header"))
    # FOFA 的 domain 仅为主域名，Hunter 的 domain 为完整站点域名；聚合时统一对齐为完整主机域名。
    if provider == "fofa" and "domain" in row and not host_conflict and host and not host_ip and "." in host:
        row["domain"] = host
    if "domain" in row and row["domain"]:
        row["domain"] = row["domain"].rstrip(".").lower()
    if "updated_at" in row:
        row["updated_at"] = _normalize_aggregate_updated_at(row["updated_at"])
    country_norm = _normalize_aggregate_country(row["country"]) if "country" in row else ""
    region_norm = _normalize_aggregate_region(row["region"]) if "region" in row else ""
    if "country" in row:
        if country_norm == "中国":
            raw_region = region_norm or _normalize_aggregate_region(record.get("province") or record.get("region"))
            raw_city = _normalize_aggregate_city(record.get("city"), "中国")
            country_norm = _SAR_TO_COUNTRY.get(raw_region) or _SAR_TO_COUNTRY.get(raw_city) or country_norm
        row["country"] = country_norm
    if "region" in row:
        row["region"] = region_norm
    if "city" in row:
        row["city"] = _normalize_aggregate_city(row["city"], country_norm or _normalize_aggregate_country(record.get("country")))
    key = None
    # HTTP 站点缺少网址和域名时，单凭 IP 无法识别虚拟主机。
    missing_web_host = protocol in default_ports and not (address or domain)
    if host and ip and port is not None and valid_protocol and transport and not (conflict or missing_web_host):
        key = (host, ip, port, protocol, transport)
    return row, key


def _merge_aggregate_records(source_records: dict[str, list[dict]], columns: list[str]) -> list[dict]:
    merged = []
    endpoints = {}
    for provider in AGGREGATE_PROVIDERS:
        label = _QUERY_SYNTAX_NAMES[provider]
        for record in source_records.get(provider, []):
            row, key = _aggregate_record(record, provider, columns)
            existing = endpoints.get(key)
            if existing is None:
                row["source"] = label
                merged.append(row)
                if key is not None:
                    endpoints[key] = row
                continue
            if label not in existing["source"].split(" / "):
                existing["source"] += f" / {label}"
            for name, value in row.items():
                if existing.get(name) in ("", None, []) and value not in ("", None, []):
                    existing[name] = value
    return merged


def unique_path(path: Path) -> Path:
    """如果文件存在，自动重命名。"""
    stem = path.stem
    suffix = path.suffix
    parent = path.parent
    candidate = path
    n = 1
    while True:
        if not candidate.exists():
            return candidate
        candidate = parent / f"{stem}_{n}{suffix}"
        n += 1


def dedup_results(
    results: list[FofaResult], fields: Optional[str], dedup_field: Optional[str] = None
) -> list[FofaResult]:
    """去重"""
    user_fields = set(f.strip() for f in (fields or "").split(",") if f.strip())

    if dedup_field:
        dedup_fields = set(f.strip() for f in dedup_field.split(",") if f.strip())
    else:
        dedup_fields = user_fields

    if not dedup_fields:
        return results

    seen = set()
    unique_results = []
    for r in results:
        key_tuple = []
        for f in dedup_fields:
            if f == "url":
                key_tuple.append(build_url(r) or "")
            elif f in KNOWN_FIELDS:
                key_tuple.append(getattr(r, f, "") or "")
            else:
                # 不在 FofaResult 上的字段（如 fid）只存在于 _extra。
                # 取值必须参与分组，否则按该字段去重会把所有行并成一组。
                extra = r._extra.get(f, "")
                key_tuple.append(extra if isinstance(extra, str) else str(extra or ""))
        key = tuple(key_tuple)
        if key not in seen:
            seen.add(key)
            unique_results.append(r)
    return unique_results


_EXPORT_TEXT_OPTIONS = {
    "csv": {"encoding": "utf-8-sig", "newline": ""},
    "json": {"encoding": "utf-8", "newline": None},
    "txt": {"encoding": "utf-8", "newline": "\n"},
}


class Exporter:

    # 默认导出列 = 全部已知字段，单一来源见 ALL_FIELD_NAMES（序同 FofaResult）

    def __init__(
        self,
        results: list[FofaResult],
        fields: Optional[str] = None,
        dedup_field: Optional[str] = None,
    ):
        if not results:
            self.results = []
        else:
            self.results = dedup_results(results, fields, dedup_field)

        if fields:
            self.requested_fields = [f.strip() for f in fields.split(",") if f.strip()]
        else:
            self.requested_fields = []

        self.requested_has_url = "url" in self.requested_fields

    def write(self, fmt: str, path: Path) -> int:
        """两种入口使用相同的格式映射，各自管理文件路径和清理策略。"""
        writers = {"csv": self.export_csv, "txt": self.export_txt, "json": self.export_json}
        return writers[fmt](path)

    def _iter_dict_data(self):
        """逐行产出 dict（含动态 url 拼接），供 CSV/JSON 流式写出。

        生成器而非列表：大批量导出时不再把整表复制成第二份 dict 列表。
        """
        for r in self.results:
            d = r.to_dict()
            if self.requested_has_url and not d.get("url"):
                d["url"] = build_url(r)
            yield d

    def _csv_columns(self) -> list[str]:
        # 动态列按首次出现顺序追加，保留显式选择字段时的兼容行为。
        columns = (self.requested_fields or ALL_FIELD_NAMES).copy()
        seen = set(columns)
        for row in self.results:
            for name in row._extra:
                if name not in KNOWN_FIELDS and not name.startswith("_") and name not in seen:
                    seen.add(name)
                    columns.append(name)
        return columns

    def _iter_txt_values(self):
        fields = set(self.requested_fields)
        if fields == {"ip"}:
            return (row.ip for row in self.results)
        if fields == {"domain"}:
            return (row.domain for row in self.results)
        return (build_url(row) if row.host else row.ip for row in self.results)

    def export_csv(self, output_path: Path) -> int:
        with output_path.open("w", **_EXPORT_TEXT_OPTIONS["csv"]) as f:
            _write_csv_rows(f, self._csv_columns(), self._iter_dict_data())
        return len(self.results)

    def export_json(self, output_path: Path) -> int:
        with output_path.open("w", **_EXPORT_TEXT_OPTIONS["json"]) as f:
            _write_json_rows(f, self.requested_fields, self._iter_dict_data())
        return len(self.results)

    def export_txt(self, output_path: Path) -> int:
        with output_path.open("w", **_EXPORT_TEXT_OPTIONS["txt"]) as f:
            return _write_txt_values(f, self._iter_txt_values())


def _write_csv_rows(stream, columns, rows) -> None:
    writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)


def _write_json_rows(stream, fields, rows) -> None:
    # 与 json.dumps(list, indent=2) 逐字节一致，不为整表再建一份列表。
    stream.write("[")
    first = True
    for row in rows:
        if fields:
            row = {key: row.get(key, "") for key in fields}
        else:
            row = {key: value for key, value in row.items() if value != "" and value is not None}
        item = json.dumps(row, ensure_ascii=False, indent=2)
        stream.write(("\n  " if first else ",\n  ") + item.replace("\n", "\n  "))
        first = False
    stream.write("]\n" if first else "\n]")


def _write_txt_values(stream, values) -> int:
    count = 0
    for value in values:
        if value:
            stream.write(f"{value}\n")
            count += 1
    return count


def _merge_dedup_fields(fields: str, dedup: Optional[str]) -> str:
    """将去重字段中缺失的字段按 --dedup 顺序追加到查询字段列表"""
    if not dedup:
        return fields
    return _append_missing_fields(fields or "", _field_names(dedup))


def parse_limit_value(limit: str) -> tuple[bool, int]:
    """解析 limit 参数，返回 (is_max, limit_value)。"""
    limit_str = str(limit).strip()
    is_max = limit_str.lower() == "max"
    if is_max:
        return True, 0

    try:
        limit_value = int(limit_str)
    except ValueError as e:
        raise ValueError("-l/--limit 必须是正整数或 'max'") from e

    if limit_value <= 0:
        raise ValueError("-l/--limit 必须大于 0，或使用 'max'")

    return False, limit_value


# ============ CLI 与 Web 共用的 FOFA 导出流程 ============

_ProgressCallback = Callable[[dict], None]


@dataclass(frozen=True, slots=True, kw_only=True)
class _ExportPlan:
    """每个目标的请求参数。输出列仍由 Exporter 单独处理。"""

    fields: str
    max_size: int
    full: bool = False
    force_deep: bool = False

    @property
    def deep(self) -> bool:
        # Web 显式深度导出保留按主机去重、探测计次和进度事件。
        return self.force_deep or not 0 < self.max_size <= FOFA_PAGE_MAX_SIZE

    def execute(
        self, client: FofaClient, query: str, *,
        progress_callback: _ProgressCallback | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> SearchStats[FofaResult]:
        if self.deep:
            return client.search_all_efficient(
                query, max_size=self.max_size, fields=self.fields,
                full=self.full,
                progress_callback=progress_callback, cancel_check=cancel_check,
            )
        return client.search(
            query, size=self.max_size, fields=self.fields, full=self.full,
            cancel_check=cancel_check,
        )


def _execute_batch(
    client: FofaClient, queries: list[str], plan: _ExportPlan, batch: BatchResult, *,
    start_target: Callable[[int, str], _ProgressCallback | None],
    finish_target: Callable[[int, _BatchOutcome], None],
    recoverable: type[Exception] = FofaAPIError,
    cancel_check: Callable[[], bool] | None = None,
    extra_secrets: tuple[str, ...] = (),
) -> None:
    """目标序号从 1 开始。调用方持有累计结果，取消时也能决定是否保存。"""
    for index, query in enumerate(queries, 1):
        if not query:
            continue
        progress = start_target(index, query)
        try:
            outcome = plan.execute(
                client, query, progress_callback=progress, cancel_check=cancel_check,
            )
        except recoverable as exc:
            outcome = QueryError.capture(exc, client.key, *extra_secrets)

        batch.record(outcome, client.key, *extra_secrets)
        finish_target(index, outcome)
        if batch.blocked:
            break
        if index < len(queries):
            _sleep_interruptible(2, cancel_check)


def _cli_export_plan(args) -> _ExportPlan:
    _, max_size = parse_limit_value(args.limit)
    return _ExportPlan(
        fields=_merge_dedup_fields(args.fields, args.dedup),
        max_size=max_size, full=args.full,
    )


def create_console_progress_callback(bar_width=25):
    """创建用于控制台输出的进度回调函数"""
    progress_active = False

    def finish_progress_line():
        nonlocal progress_active
        if progress_active:
            print()
            progress_active = False

    def progress_callback(state: dict):
        nonlocal progress_active
        event = state.get("event")

        if event == EVENT_NO_MATCH:
            finish_progress_line()
            print("  [*] 无匹配数据")

        elif event == EVENT_INIT:
            finish_progress_line()
            total_estimated = state.get("total_estimated", 0)
            target_count = state.get("target_count", 0)
            print(f"\n[*] 匹配总量: {total_estimated:,} | 目标: {target_count:,}")
            print()

        elif event == EVENT_PROGRESS:
            fetched = state.get("fetched", 0)
            total_estimated = state.get("total_estimated", 1)
            target_count = state.get("target_count", total_estimated) or total_estimated
            total_quota_used = state.get("total_quota_used", 0)
            batch_num = state.get("batch_num", 0)
            new_count = state.get("new_count", 0)
            dup_rate = state.get("dup_rate", 0)

            percent = fetched / target_count if target_count > 0 else 0
            display_percent = min(percent, 1.0)
            filled = int(bar_width * display_percent)
            tail = "~" if filled < bar_width else ""
            spaces = " " * max(bar_width - filled - len(tail), 0)
            bar = f"{GREEN}{'=' * filled}{RESET}{tail}{spaces}"
            pct_color = YELLOW if percent < 0.5 else GREEN
            msg = f"批次 {batch_num} (新增:{new_count} 重复:{dup_rate:.0f}%)"
            display_fetched = min(fetched, target_count)
            line = (
                f"[{bar}] {pct_color}{display_percent * 100:5.1f}%{RESET} | "
                f"{GREEN}{display_fetched:>6}{RESET}/{target_count:<6} | "
                f"{RED}配额:{total_quota_used:>6}{RESET} | {msg}"
            )
            if INTERACTIVE_OUTPUT:
                print(f"\r{line}", end="", flush=True)
                progress_active = True
            elif batch_num % 10 == 0 or fetched >= target_count:
                print(line)

        elif event == EVENT_TARGET_REACHED:
            finish_progress_line()
            fetched = state.get("fetched", 0)
            total_estimated = state.get("total_estimated", 0)
            target_count = state.get("target_count", total_estimated)
            display_fetched = min(fetched, target_count)
            extra_note = f"，实际抓取 {fetched:,}" if fetched > target_count else ""
            print(
                f"[*] {GREEN}已达目标{RESET} ({display_fetched:,}/{target_count:,}{extra_note}，总匹配 {total_estimated:,})"
            )

        elif event == EVENT_RETRY:
            finish_progress_line()
            stage = state.get("stage", "request")
            batch_num = state.get("batch_num", 0)
            attempt = state.get("attempt", 0)
            max_attempts = state.get("max_attempts", 0)
            rate_limit = state.get("rate_limit", 0)
            label = "统计总量" if stage == "count" else f"批次 {batch_num}"
            print(
                f"[!] {label} 请求超时/失败，重试 {attempt}/{max_attempts - 1}，后续间隔调整为 {rate_limit:.1f}s..."
            )

        elif event == EVENT_ERROR_PARTIAL:
            finish_progress_line()
            error = state.get("error", "未知错误")
            fetched = state.get("fetched", 0)
            print(
                f"[!] 查询提前结束，保留已获取 {fetched:,} 条结果继续导出: {error}"
            )

        elif event == EVENT_INTERRUPTED:
            finish_progress_line()
            print("[*] 已中断，保存已获取的数据...")

        elif event == EVENT_DONE:
            finish_progress_line()
            interrupted = state.get("interrupted", False)
            fetched = state.get("fetched", 0)
            total_estimated = state.get("total_estimated", 0)
            target_count = state.get("target_count", total_estimated) or total_estimated
            unique_ips = state.get("unique_ips", 0)
            total_quota_used = state.get("total_quota_used", 0)

            if not interrupted:
                print(
                    f"[*] {GREEN}查询完成{RESET} (API消耗: {RED}{total_quota_used}{RESET} 配额)"
                )
            ratio = f" (实际获取比例 {fetched / total_estimated:.2%})" if total_estimated > 0 else ""
            print(f"[*] 获取数据: {GREEN}{fetched:,}{RESET} 条{ratio}")
            if not interrupted and target_count != total_estimated:
                print(f"[*] 有效目标: {CYAN}{target_count:,}{RESET} 条")
            print(f"[*] 独立 IP: {CYAN}{unique_ips:,}{RESET}")

    return progress_callback


def build_parser():
    parser = argparse.ArgumentParser(
        description="FOFA 查询工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        usage="%(prog)s 查询语句 [选项]",
        epilog="""
示例:
  %(prog)s "domain=baidu.com" -o results.csv      # 指定 CSV 输出文件
  %(prog)s "domain=baidu.com" -l max -o all.csv   # 不限制导出条数
  %(prog)s "ip=1.1.1.1/24" -json -o ips.json      # 输出 JSON 格式
  %(prog)s "domain=baidu.com" -f "ip,port"        # 指定查询字段
  %(prog)s --icon https://example.com              # 查询使用相同图标的网站（同框架/同产品）
  %(prog)s --icon https://example.com "port=443"   # Icon 同款 + 附加过滤条件
  %(prog)s --icon ./favicon.ico -l max -csv        # 本地 icon 文件直接导出
  %(prog)s -c                                      # 快速检测账户状态
  %(prog)s -w --config official.toml              # 指定配置文件启动 Web UI
        """,
    )
    parser.add_argument("--version", action="version", version=f"fofatoto {APP_VERSION}", help="显示当前版本并退出")
    parser.add_argument("query", nargs="?", help="FOFA 查询语句，如: domain=baidu.com（--icon 模式下作为附加过滤条件）")
    parser.add_argument(
        "--config",
        type=Path,
        metavar="FILE",
        help="指定配置文件（相对当前目录，.toml 为 TOML，其余为旧版 JSON；默认优先程序旁的 config.toml）",
    )
    parser.add_argument("-o", "--output", help="输出文件名（含后缀），如 results.csv")
    parser.add_argument(
        "-l",
        "--limit",
        help="数量上限，默认 100，接受正整数或 'max'（不限制）。批量时对每个目标单独生效",
        default="100",
    )
    parser.add_argument(
        "-b",
        "--batch",
        dest="batch_file",
        metavar="FILE",
        help="批量查询文件，每行一个查询语句（配合占位符使用）",
    )
    parser.add_argument(
        "-p",
        "--placeholder",
        default="{}",
        help='占位符格式，默认 {}，配合 -b 使用，如: python fofatoto.py "host={}" -b targets.txt',
    )
    parser.add_argument("-csv", action="store_true", help="导出 CSV 格式")
    parser.add_argument("-txt", action="store_true", help="导出 TXT 格式（URL 列表）")
    parser.add_argument("-json", action="store_true", help="导出 JSON 格式")
    parser.add_argument(
        "-f",
        "--fields",
        help=f"查询字段，控制 FOFA API 返回哪些字段及导出字段，默认 {DEFAULT_FIELDS}",
        default=DEFAULT_FIELDS,
    )
    parser.add_argument(
        "--dedup",
        help="根据指定字段去重，多个字段用逗号分隔，如 --dedup ip 或 --dedup ip,host",
    )
    parser.add_argument(
        "-i",
        "--icon",
        metavar="TARGET",
        help="Icon 同款查询：网站地址 / 本地 icon 文件 / 已知 icon_hash 整数，自动提取 icon_hash 并查询使用相同图标的网站（同框架/同产品）",
    )
    parser.add_argument("--full", action="store_true", help="搜索全部数据（不止一年）")
    parser.add_argument("-v", "--verbose", action="store_true", help="显示详细信息")
    parser.add_argument(
        "-w",
        "--web",
        action="store_true",
        help="启动 Web UI 模式（默认无参数时自动进入）",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=0,
        help=f"Web UI 端口号（默认 {DEFAULT_WEB_PORT}，被占用则自动递增）",
    )
    parser.add_argument(
        "--host",
        default=None,
        help="Web UI 监听地址（默认 127.0.0.1 仅本机可访问；0.0.0.0 监听所有网卡供局域网访问；指定后不再自动打开浏览器）",
    )
    parser.add_argument(
        "-c",
        "--check",
        action="store_true",
        help="快速检测：仅显示账户信息后退出",
    )
    parser.add_argument(
        "--no-update-check",
        action="store_true",
        help="跳过启动时的 GitHub 版本检查（也可设置环境变量 FOFATOTO_NO_UPDATE_CHECK=1）",
    )
    return parser


def _read_account_status(client: FofaClient | HunterClient) -> dict | QueryError:
    """只把经过脱敏的展示字段或账号错误交给 CLI 和 Web 缓存。"""
    try:
        return _account_display_info(client.get_usage(), client.key)
    except FofaAPIError as exc:
        return QueryError(ErrorKind.ACCOUNT, _account_display_text(exc, client.key))


def print_account_status(client: FofaClient | HunterClient) -> bool:
    """打印账号状态，返回是否成功取得账号信息。"""
    user_info = _read_account_status(client)
    if isinstance(user_info, QueryError) or not user_info:
        message = user_info.message if isinstance(user_info, QueryError) else "账户接口没有返回可用的账号信息"
        print(f"[!] 用量检查失败: {message}", file=sys.stderr)
        return False

    if isinstance(client, HunterClient):
        print(highlight("[*] 类型", user_info.get("hunter_account_type") or "—"))
        for name, label in _HUNTER_POINT_LABELS.items():
            if name in user_info:
                value = user_info[name]
                print(highlight(f"[*] {label}", "—" if value in (None, -1) else str(value)))
    elif user_info.get("relay"):
        valid = user_info.get("isvip", False)
        status = f"{GREEN}有效{RESET}" if valid else f"{RED}无效{RESET}"
        print(highlight("[*] 类型", "中转站"))
        print(highlight("[*] Key状态", status))
        print(highlight("[*] 剩余查询", user_info.get("remain_api_query", "N/A")))
        if user_info.get("today_remaining") is not None:
            print(highlight("[*] 今日剩余", user_info["today_remaining"]))
        print(highlight("[*] 过期时间", user_info.get("expiration", "N/A")))
        if user_info.get("first_used"):
            print(highlight("[*] 首次使用", user_info["first_used"]))
    else:
        is_vip = user_info.get("isvip", False)
        vip_status = f"{GREEN}正常{RESET}" if is_vip else f"{RED}无效{RESET}"
        server_status = (
            f"{GREEN}正常{RESET}"
            if user_info.get("fofa_server")
            else f"{RED}异常{RESET}"
        )
        print(highlight("[*] 服务器", server_status))
        print(highlight("[*] Key状态", vip_status))
        for name, label in (
            ("remain_api_query", "剩余查询次数"),
            ("remain_api_data", "剩余查询数量"),
        ):
            value = user_info.get(name)
            text = "" if value is None else str(value).strip()
            print(highlight(f"[*] {label}", "—" if text in ("", "-1") else text))
        print(highlight("[*] 过期时间", user_info.get("expiration", "N/A")))
        print(highlight("[*] VIP等级", user_info.get("vip_level", "N/A")))
    print()
    return True


def _prepare_cli_output(args, prefix: str) -> None:
    if not any((args.csv, args.txt, args.json)):
        args.csv = True
    args.output = determine_output_filename(args, prefix)


def determine_output_filename(args, prefix="fofa_results"):
    """根据参数确定默认输出文件名"""
    if args.output:
        return args.output

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    if args.json:
        return f"{prefix}_{timestamp}.json"
    elif args.txt:
        return f"{prefix}_{timestamp}.txt"
    else:
        return f"{prefix}_{timestamp}.csv"


def handle_batch_mode(client: FofaClient, args):
    """处理批量查询模式"""
    try:
        targets = load_batch_targets(Path(args.batch_file))
        placeholder = args.placeholder

        if args.query and placeholder in args.query:
            queries = expand_placeholder_query(args.query, targets, placeholder)
            print(f"[*] 批量模式: 已加载 {len(queries)} 个查询 (占位符: {placeholder})")
        else:
            queries = targets
            print(f"[*] 批量模式: 已加载 {len(queries)} 个查询")

        _prepare_cli_output(args, "fofa_batch")

        all_results = run_batch_search(client, queries, args)
        print(f"\n[*] 批量查询完成: 共获取 {len(all_results)} 条结果")

        if not all_results:
            print("[-] 没有找到任何结果")
            sys.exit(0)

        export_results(all_results, args)
        sys.exit(0)
    except FileNotFoundError as e:
        print(f"[!] {e}", file=sys.stderr)
        sys.exit(1)
    except ValueError as e:
        print(f"[!] {e}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"[-] {QueryError.capture(e, client.key).cli_message()}", file=sys.stderr)
        sys.exit(1)


def handle_icon_mode(
    client: FofaClient,
    args,
    *,
    config_manager: Optional[ConfigManager] = None,
):
    """Icon 同款查询：提取目标 favicon 的 icon_hash 后走单查询链路"""
    icon_use_proxy, icon_proxy = (
        config_manager.icon_settings() if config_manager is not None else (None, "")
    )
    allow_proxy, proxy_url = _effective_icon_proxy_policy(
        icon_use_proxy, icon_proxy, local_only=True
    )
    try:
        info = resolve_icon(args.icon, allow_proxy=allow_proxy, proxy_url=proxy_url)
    except IconExtractError as e:
        print(f"[-] icon 提取失败: {e}", file=sys.stderr)
        print("[*] 可改用本地 icon 文件或已知 icon_hash 整数重试", file=sys.stderr)
        sys.exit(1)

    source = info["icon_url"] or args.icon
    size_note = f"{info['icon_size']} bytes" if info["icon_size"] else "raw hash"
    print(f"[*] icon_hash={info['icon_hash']}（来源 {source}，{size_note}）")
    args.query = build_icon_query(info["icon_hash"], args.query)
    print(f"[*] 查询语句: {args.query}")
    handle_single_mode(client, args)


def handle_single_mode(client: FofaClient, args):
    """处理单次查询模式"""
    _prepare_cli_output(args, "fofa_results")

    try:
        plan = _cli_export_plan(args)
        if args.verbose:
            print(f"[*] 查询: {args.query}")
            print(f"[*] 数量限制: {plan.max_size or '无限制(max)'}")

        if plan.deep and plan.full:
            print("[*] 搜索全部数据（不止一年）")

        stats = plan.execute(
            client, args.query,
            progress_callback=create_console_progress_callback() if plan.deep else None,
        )
        results = stats.results
        issue = stats.issue("fofa", client.key)
        if issue:
            print(f"[!] {issue.message}", file=sys.stderr)
        print(f"[*] 找到 {YELLOW}{stats.total:,}{RESET} 条匹配结果")

        if not results:
            print("[-] 没有找到结果")
            sys.exit(0)

        export_results(results, args)

    except Exception as e:
        print(f"[-] {QueryError.capture(e, client.key).cli_message()}", file=sys.stderr)
        sys.exit(1)


# ============ Web UI 相关 ============

_EXPORT_TASK_TTL = 1800  # 终态任务完成 30 分钟后自动清理
_MAX_REQUEST_BODY = 8 * 1024 * 1024  # Web API 请求体上限，挡住异常 Content-Length


_LEGACY_EXPORT_NAME = re.compile(
    r"fofa_(?:batch|export)_[0-9]{8}_[0-9]{6}(?:_[1-9][0-9]*)?\.(?:csv|json|txt)"
)


def _cleanup_legacy_web_exports() -> None:
    """旧版没有实例标记，只清理当前用户旧目录中已超过下载窗口的普通文件。"""
    directory_fd = None
    try:
        root = Path(tempfile.gettempdir())
        folder = root / "fofa_web_exports"
        if os.name == "posix":
            # 在共享 /tmp 中固定目录句柄，不跟随符号链接，也不改变已有目录权限。
            directory_fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            info = os.fstat(directory_fd)
            if info.st_uid != os.geteuid() or info.st_mode & 0o077:
                return
            entries = os.scandir(directory_fd)
        elif os.name == "nt":
            # Windows 的 chmod 无法判断归属，公共、自定义临时目录不自动迁移。
            local = os.environ.get("LOCALAPPDATA")
            if not local or root != Path(local) / "Temp":
                return
            if folder.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                return
            entries = os.scandir(folder)
        else:
            return

        cutoff = time.time() - _EXPORT_TASK_TTL - 60
        with entries:
            for entry in entries:
                if not _LEGACY_EXPORT_NAME.fullmatch(entry.name):
                    continue
                try:
                    # Windows 的 DirEntry.stat 不保证提供链接数量，需直接 stat。
                    if directory_fd is not None:
                        info = os.stat(entry.name, dir_fd=directory_fd, follow_symlinks=False)
                    else:
                        info = os.stat(entry.path, follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode) or info.st_mtime >= cutoff or info.st_nlink != 1:
                        continue
                    if directory_fd is not None:
                        if info.st_uid == os.geteuid():
                            os.unlink(entry.name, dir_fd=directory_fd)
                    elif not info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                        os.unlink(entry.path)
                except OSError:
                    continue  # 其他实例已清理或文件正被占用，下次启动再试。
    except OSError:
        pass  # 缺失或无权访问旧目录不影响新服务。
    finally:
        if directory_fd is not None:
            os.close(directory_fd)


class _WebExport:
    """一个任务只保留一个压缩快照。下载时逐行转换，不重查、不保留原始结果列表。"""

    def __init__(self, prefix: str, exporter: Exporter):
        self.name = f"{prefix}_{datetime.now():%Y%m%d_%H%M%S}"
        self.fields = exporter.requested_fields
        self.columns = exporter._csv_columns()
        self._lock = threading.Lock()
        self._source = tempfile.TemporaryFile(prefix="fofatoto-rows-")
        try:
            # CSV 的动态列和 TXT 的值可能无法从用户指定的 JSON 列还原。
            columns = set(self.columns)
            with gzip.GzipFile(fileobj=self._source, mode="wb", compresslevel=1) as compressed:
                for row, text in zip(exporter._iter_dict_data(), exporter._iter_txt_values(), strict=True):
                    if self.fields:
                        row = {k: v for k, v in row.items() if k in columns}
                    line = json.dumps((row, text), ensure_ascii=False, separators=(",", ":"))
                    compressed.write((line + "\n").encode("utf-8"))
            self._source.flush()
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        try:
            self._source.close()
        except OSError:
            # 回收失败不能中断其他任务的清理，也不覆盖最初的写入错误。
            pass

    def render(self, fmt: str, output) -> None:
        """同一快照共用读指针。只串行转换，网络传输使用各自的独立文件。"""
        options = _EXPORT_TEXT_OPTIONS[fmt]
        with self._lock:
            self._source.seek(0)
            with gzip.GzipFile(fileobj=self._source, mode="rb") as compressed:
                rows = (json.loads(line) for line in compressed)
                stream = io.TextIOWrapper(output, **options)
                try:
                    if fmt == "txt":
                        _write_txt_values(stream, (text for _, text in rows))
                    elif fmt == "csv":
                        _write_csv_rows(stream, self.columns, (row for row, _ in rows))
                    else:
                        _write_json_rows(stream, self.fields, (row for row, _ in rows))
                finally:
                    stream.detach()  # 刷新编码缓冲，调用方仍持有二进制下载流。


@dataclass
class ExportTask:
    task_id: str
    kind: str = "export"
    status: str = "running"
    progress: float = 0.0
    message: str = ""
    fetched: int = 0
    total_estimated: int = 0
    target_count: int = 0
    unique_ips: int = 0
    total_quota_used: int = 0
    current_target: int = 0
    total_targets: int = 0
    current_fetched: int = 0
    current_total_estimated: int = 0
    current_target_count: int = 0
    failed_count: int = 0
    artifact: _WebExport | None = None
    downloads: int = 0
    error: str = ""
    partial: bool = False
    created_at: float = field(default_factory=time.time)
    finished_at: float = 0.0
    cancelled: bool = False
    discard: bool = False
    account_name: str = ""

    def _check_cancelled(self, event: str | None) -> None:
        if self.cancelled and (self.discard or event not in (EVENT_INTERRUPTED, EVENT_DONE)):
            raise KeyboardInterrupt()

    def apply_progress(self, state: dict) -> None:
        """由管理器持锁调用。单次导出保留触发中断时的最新计数。"""
        event = state.get("event")
        if event == EVENT_NO_MATCH:
            self.message = "未找到匹配数据"
            self.progress = 0.99
        elif event == EVENT_INIT:
            self.total_estimated = state.get("total_estimated", 0)
            self.target_count = state.get("target_count", 0)
            self.message = "正在按时间游标分批拉取数据"
        elif event == EVENT_PROGRESS:
            self.fetched = state.get("fetched", 0)
            self.total_estimated = state.get("total_estimated", 1)
            self.target_count = state.get("target_count", self.target_count)
            self.total_quota_used = state.get("total_quota_used", 0)
            if not self.cancelled:
                target_count = self.target_count or self.total_estimated
                self.progress = min(self.fetched / max(target_count, 1), 0.99)
        elif event == EVENT_RETRY:
            stage = state.get("stage", "request")
            batch_num = state.get("batch_num", 0)
            attempt = state.get("attempt", 0)
            max_attempts = state.get("max_attempts", 0)
            rate_limit = state.get("rate_limit", 0)
            label = "统计总量" if stage == "count" else f"批次 {batch_num}"
            self.message = (
                f"{label} 请求失败，正在重试 {attempt}/{max_attempts - 1}；"
                f"后续间隔 {rate_limit:.1f}s"
            )
        elif event == EVENT_TARGET_REACHED:
            self.progress = 0.99
            self.fetched = state.get("fetched", 0)
            self.message = "已达到目标数量，正在整理文件"
        elif event == EVENT_DONE:
            self.progress = 0.99
            if state.get("interrupted"):
                self.partial = True
                self.message = "部分结果已获取，正在生成导出文件"
            else:
                self.message = "正在生成导出文件"
            self.fetched = state.get("fetched", 0)
            self.unique_ips = state.get("unique_ips", 0)
            self.total_quota_used = state.get("total_quota_used", 0)
        self._check_cancelled(event)

    def apply_batch_progress(
        self, state: dict, index: int, total_queries: int, base_count: int, base_quota_used: int,
    ) -> None:
        """批量子任务在累计前检查取消，已完成目标的计数由批量结果维护。"""
        event = state.get("event")
        self._check_cancelled(event)

        self.current_target = index
        self.total_targets = total_queries
        if event == EVENT_INIT:
            self.current_total_estimated = state.get("total_estimated", 0)
            self.current_target_count = state.get("target_count", 0)
        elif event == EVENT_PROGRESS:
            self.current_fetched = state.get("fetched", 0)
            self.current_total_estimated = state.get("total_estimated", 0)
            self.current_target_count = state.get(
                "target_count", self.current_target_count
            )
            self.total_quota_used = base_quota_used + state.get("total_quota_used", 0)
        elif event == EVENT_RETRY:
            attempt = state.get("attempt", 0)
            max_attempts = state.get("max_attempts", 0)
            rate_limit = state.get("rate_limit", 0)
            self.message = (
                f"目标 {index}/{total_queries} 请求失败，正在重试 "
                f"{attempt}/{max_attempts - 1}；后续间隔 {rate_limit:.1f}s"
            )
        elif event == EVENT_DONE:
            self.current_fetched = state.get("fetched", self.current_fetched)
            self.total_quota_used = base_quota_used + state.get("total_quota_used", 0)

        current_target = self.current_target_count or self.current_total_estimated
        current_ratio = min(self.current_fetched / max(current_target, 1), 1)
        self.progress = min((index - 1 + current_ratio) / max(total_queries, 1), 0.99)
        self.fetched = base_count + self.current_fetched
        if event != EVENT_RETRY:
            self.message = f"正在查询目标 {index}/{total_queries}"

    def progress_snapshot(self) -> dict:
        """由任务管理器持锁调用，一次读取状态与公开字段。"""
        return {
            "status": self.status,
            "kind": self.kind,
            "account_name": self.account_name,
            "progress": self.progress,
            "message": self.message,
            "fetched": self.fetched,
            "total_estimated": self.total_estimated,
            "target_count": self.target_count,
            "unique_ips": self.unique_ips,
            "total_quota_used": self.total_quota_used,
            "current_target": self.current_target,
            "total_targets": self.total_targets,
            "current_fetched": self.current_fetched,
            "current_total_estimated": self.current_total_estimated,
            "current_target_count": self.current_target_count,
            "failed_count": self.failed_count,
            "partial": self.partial,
            "elapsed_seconds": max(0, int((self.finished_at or time.time()) - self.created_at)),
            "error": self.error,
        }


class _ExportTaskManager:
    """导出与批量共用任务表。锁内读写任务，锁外启动工作线程、收发响应和处理文件。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tasks: dict[str, ExportTask] = {}
        self._timer_lock = threading.Lock()
        self._cleanup_stop: threading.Event | None = None
        self._cleanup_thread: threading.Thread | None = None

    def _busy_locked(self) -> bool:
        # 已取消的任务允许继续收尾，但不再占用名额。
        return any(t.status == "running" and not t.cancelled for t in self._tasks.values())

    def busy(self) -> bool:
        with self._lock:
            return self._busy_locked()

    def register(self, task: ExportTask) -> bool:
        """在同一临界区检查名额并登记，不覆盖仍在保留期内的任务。"""
        with self._lock:
            if self._busy_locked() or task.task_id in self._tasks:
                return False
            self._tasks[task.task_id] = task
            return True

    def submit(self, task: ExportTask, target: Callable, args: tuple) -> bool:
        self.cleanup()
        if not self.register(task):
            return False
        try:
            self._start_thread(task.task_id, target, args)
        except Exception:
            self.finish(task.task_id, "error", error="任务线程启动失败")
            raise
        return True

    def _start_thread(self, task_id: str, target: Callable, args: tuple) -> None:
        threading.Thread(target=target, args=args, daemon=True, name=f"export-{task_id}").start()

    def snapshot(self, task_id: str) -> dict | None:
        with self._lock:
            task = self._tasks.get(task_id)
            return task.progress_snapshot() if task else None

    @contextmanager
    def download(self, task_id: str | None):
        """锁内借用快照。到期后停止新下载，最后一个使用者负责关闭快照。"""
        with self._lock:
            task = self._tasks.get(task_id)
            status = task.status if task else None
            artifact = task.artifact if task and task.status == "done" else None
            if artifact is not None:
                task.downloads += 1
        try:
            yield status, artifact
        finally:
            if artifact is not None:
                with self._lock:
                    task.downloads -= 1
                    close = not task.downloads and self._tasks.get(task_id) is not task
                if close:
                    artifact.close()

    def cancel(self, task_id: str | None, *, discard: bool = False) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task and task.status == "running":
                task.cancelled = True
                task.discard |= discard

    def cancellation(self, task_id: str) -> tuple[bool, bool]:
        with self._lock:
            task = self._tasks.get(task_id)
            return (task.cancelled, task.discard) if task else (False, False)

    def cancel_check(self, task_id: str) -> Callable[[], bool]:
        return lambda: self.cancellation(task_id)[0]

    def start_target(self, task_id: str, index: int, total: int, target_count: int) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task or task.status != "running":
                return
            if task.cancelled:
                raise KeyboardInterrupt()
            task.current_target = index
            task.total_targets = total
            task.current_fetched = 0
            task.current_total_estimated = 0
            task.current_target_count = target_count
            task.message = f"正在查询目标 {index}/{total}"

    def finish_target(
        self, task_id: str, index: int, total: int, batch: BatchResult,
        outcome: SearchStats[FofaResult] | QueryError,
    ) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task or task.status != "running":
                return
            task.progress = index / total
            task.fetched = len(batch.results)
            task.current_fetched = 0 if isinstance(outcome, QueryError) else len(outcome.results)
            task.message = f"正在查询目标 {index}/{total}"
            task.failed_count = batch.failed_count
            task.total_quota_used = batch.total_quota_used

    def progress_callback(self, task_id: str) -> Callable[[dict], None]:
        def on_progress(state: dict) -> None:
            with self._lock:
                task = self._tasks.get(task_id)
                if task and task.status == "running":
                    task.apply_progress(state)

        return on_progress

    def batch_progress_callback(
        self, task_id: str, index: int, total_queries: int, base_count: int,
        base_quota_used: int,
    ) -> Callable[[dict], None]:
        def on_progress(state: dict) -> None:
            with self._lock:
                task = self._tasks.get(task_id)
                if task and task.status == "running":
                    task.apply_batch_progress(state, index, total_queries, base_count, base_quota_used)

        return on_progress

    def finish(self, task_id: str, status: str, **fields) -> None:
        """在锁内将任务置为终态（done/error）并记录完成时间。

        集中处理终态迁移，保证 finished_at 与 status 同步写入，
        TTL 清理据此起算。
        """
        discarded = None
        with self._lock:
            task = self._tasks.get(task_id)
            if task and task.status == "running":
                # 写文件期间也可能收到取消；与终态发布一起裁决，关闭最后一段竞态。
                if status == "done":
                    if task.discard or (
                        task.cancelled and not fields.get("fetched", task.fetched)
                    ):
                        status = "error"
                        discarded = fields.get("artifact")
                        fields.update(error="已取消", partial=False, artifact=None)
                    elif task.cancelled:
                        fields["partial"] = True
                task.finished_at = time.time()
                for name, value in fields.items():
                    setattr(task, name, value)
                # 轮询看到终态时，结果字段已就绪。
                task.status = status
        if discarded is not None:
            discarded.close()

    def cleanup(self) -> None:
        """清理过期的导出任务及其临时文件，防止内存和磁盘泄漏。

        TTL 从任务完成时刻（finished_at）起算而非创建时刻，保证运行超过
        30 分钟的深度导出完成后仍有完整的 30 分钟下载窗口。
        """
        now = time.time()
        expired = []
        with self._lock:
            for tid, task in list(self._tasks.items()):
                if task.status in ("done", "error") and (
                    now - (task.finished_at or task.created_at)
                ) > _EXPORT_TASK_TTL:
                    if task.artifact is not None and not task.downloads:
                        expired.append(task.artifact)
                    del self._tasks[tid]
        for artifact in expired:
            artifact.close()

    def _cleanup_loop(self, stop: threading.Event) -> None:
        while not stop.wait(60):
            self.cleanup()

    def start_cleanup(self) -> None:
        """每次启动使用独立的停止信号，旧线程退出前也能重新启动。"""
        with self._timer_lock:
            if self._cleanup_thread and self._cleanup_thread.is_alive():
                return
            stop = threading.Event()
            thread = threading.Thread(
                target=self._cleanup_loop, args=(stop,), daemon=True, name="export-cleanup",
            )
            thread.start()
            self._cleanup_stop = stop
            self._cleanup_thread = thread

    def stop_cleanup(self) -> None:
        with self._timer_lock:
            if self._cleanup_stop:
                self._cleanup_stop.set()
            self._cleanup_stop = None
            self._cleanup_thread = None


_export_manager = _ExportTaskManager()


def _redact_sensitive(text: object, *secrets: str, redact_key_param: bool = True) -> str:
    safe_text = str(text)
    values = sorted(
        {value for value in secrets if isinstance(value, str) and value},
        key=len,
        reverse=True,
    )
    for secret in values:
        if "%" not in safe_text and (" " not in secret or "+" not in safe_text):
            safe_text = safe_text.replace(secret, "***")
            continue
        # 匹配逐字符编码及嵌套 URL 中的密钥，只忽略百分号转义的字母大小写。
        parts = []
        for char in secret:
            encoded = "".join(
                f"%(?:25)*{byte:02X}" for byte in char.encode("utf-8", errors="surrogatepass")
            )
            literal = re.escape(char)
            if char == " ":
                literal = r"[ +]"
                encoded += r"|%(?:25)*2B"
            parts.append(f"(?:(?i:{encoded})|{literal})")
        safe_text = re.sub("".join(parts), "***", safe_text)
    if redact_key_param:
        return re.sub(r"(key=)[^&\s]+", r"\1***", safe_text, flags=re.IGNORECASE)
    return safe_text


def _request_body_length(header_value: Optional[str]) -> int:
    """解析 Content-Length。缺失或 0 表示无正文；负数与超限直接拒绝，避免整包读入。"""
    if header_value is None or str(header_value).strip() == "":
        return 0
    try:
        length = int(str(header_value).strip())
    except (TypeError, ValueError) as e:
        raise FofaAPIError("Invalid Content-Length") from e
    if length < 0:
        raise FofaAPIError("Invalid Content-Length")
    if length > _MAX_REQUEST_BODY:
        raise FofaAPIError("请求体过大")
    return length


def _prepare_web_export(prefix: str, results: list[FofaResult], fields: str) -> _WebExport:
    return _WebExport(prefix, Exporter(results, fields=fields))


def _complete_web_export(
    task_id: str, fields: str, outcome: SearchStats[FofaResult] | BatchResult,
    *secrets: str, interrupted: bool = False,
) -> None:
    """写入前检查取消，写入期间的取消由任务管理器在发布终态时再裁决。"""
    cancelled, discard = _export_manager.cancellation(task_id)
    cancelled = interrupted or cancelled
    if discard or (cancelled and not outcome.results):
        _export_manager.finish(task_id, "error", error="已取消")
        return

    if isinstance(outcome, BatchResult):
        prefix = "fofa_batch"
        issue = outcome.blocked
        if issue and not outcome.results:
            _export_manager.finish(task_id, "error", error=issue.message)
            return
        if outcome.all_failed:
            _export_manager.finish(
                task_id, "error", fetched=0, failed_count=outcome.failed_count,
                error="全部目标查询失败",
            )
            return
        details = {"failed_count": outcome.failed_count}
    else:
        prefix = "fofa_export"
        issue = outcome.issue("fofa", *secrets)
        details = {"total_estimated": outcome.total, "unique_ips": outcome.unique_ips}

    # 成功但零条的任务仍生成文件。调用方统一处理正常完成和取消保存时的写入异常。
    artifact = _prepare_web_export(prefix, outcome.results, fields)
    _export_manager.finish(
        task_id, "done", progress=1.0, partial=cancelled or outcome.partial,
        message=issue.message if issue else "", fetched=len(outcome.results),
        total_quota_used=outcome.total_quota_used, artifact=artifact, **details,
    )


# 成功的轮询与浏览器探测不进 CLI。页面本身在短时间内的重复打开也合并成一行。
_WEB_QUIET_PATHS = frozenset({"/api/progress", "/api/config"})
_WEB_LOG_METHOD_WIDTH = 6
_WEB_LOG_PATH_WIDTH = 24
_WEB_LOG_STATUS_WIDTH = 7  # 容纳 “dropped” 这类非数字状态，来源 IP 列保持对齐
_WEB_HOME_BURST_SEC = 30.0


def _http_status_code(code) -> Optional[int]:
    if isinstance(code, http.HTTPStatus):
        return int(code)
    try:
        return int(code)
    except (TypeError, ValueError):
        return None


def _control_char_table():
    table = getattr(http.server.BaseHTTPRequestHandler, "_control_char_table", None)
    if table is not None:
        return table
    return str.maketrans({c: rf"\x{c:02x}" for c in range(32) if c not in (9, 10, 13)} | {127: r"\x7f"})


def _sanitize_web_log(text: str) -> str:
    return text.translate(_control_char_table())


def _web_peer_label(address) -> str:
    """访问日志保留来源地址，本机回环也打印。"""
    if not address:
        return ""
    host = address[0] if isinstance(address, tuple) else str(address)
    return _sanitize_web_log(host)


def _web_log_target(path: str) -> str:
    """访问日志只保留路径；下载请求附带 format，不回显 task_id 等查询串。"""
    parsed = urlparse(path or "/")
    clean = (parsed.path or "/").rstrip("/") or "/"
    if clean == "/api/export/download":
        fmt = parse_qs(parsed.query).get("format", [""])[0]
        if isinstance(fmt, str) and re.fullmatch(r"[A-Za-z0-9]+", fmt):
            return f"{clean}?format={fmt}"
    return clean


def _browser_probe(path: str) -> bool:
    """浏览器和调试器自己发的探测，不是用户操作。"""
    if path in ("/favicon.ico", "/robots.txt") or path.startswith("/apple-touch-icon"):
        return True
    # Chrome / Edge / IDE 会把本机端口当成 DevTools，反复请求这些路径。
    if path == "/json" or path.startswith("/json/") or path.startswith("/devtools/"):
        return True
    return path.startswith("/.well-known/")


def _web_access_quiet(path: str, status: Optional[int]) -> bool:
    if status is not None and status >= 500:
        return False
    if _browser_probe(path):
        return True
    return status is not None and status < 400 and path in _WEB_QUIET_PATHS


def _status_color(status: Optional[int]) -> str:
    if status is None:
        return ""
    if status >= 500:
        return RED
    if status >= 400:
        return YELLOW
    if status >= 300:
        return CYAN
    return GREEN


def _method_color(method: str) -> str:
    if method == "POST":
        return GREEN
    if method == "GET":
        return CYAN
    return BOLD


def _format_web_access(
    method: str, target: str, code, peer: str, clock: Optional[str] = None
) -> str:
    status = _http_status_code(code)
    shown = _sanitize_web_log(str(status if status is not None else code))
    method = _sanitize_web_log((method or "-").upper())
    target = _sanitize_web_log(target)
    peer = _sanitize_web_log(peer) if peer else ""
    if not clock:
        clock = datetime.now().strftime("%H:%M:%S")
    path_col = target.ljust(_WEB_LOG_PATH_WIDTH) if len(target) < _WEB_LOG_PATH_WIDTH else target
    # 数字状态码 3 位，dropped 7 位；带来源地址的行补齐状态列，IP 才在同一列。
    # 没有 peer 的行不补，避免行尾留空格。
    status_col = shown.ljust(_WEB_LOG_STATUS_WIDTH) if peer else shown
    suffix = f"  {GRAY}{peer}{RESET}" if peer else ""
    return (
        f"{GRAY}[web]{RESET} {GRAY}{clock}{RESET}  "
        f"{_method_color(method)}{method:<{_WEB_LOG_METHOD_WIDTH}}{RESET}"
        f"{path_col}  {_status_color(status)}{status_col}{RESET}{suffix}\n"
    )


class _WebAccessLog:
    """进程内统一管理首页重复访问和日志输出。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._home_seen: dict[tuple[str, int], float] = {}

    def request(self, method: str, path: str, code, address) -> None:
        target = _web_log_target(path)
        status = _http_status_code(code)
        if _web_access_quiet(target.split("?", 1)[0], status):
            return
        peer = _web_peer_label(address)
        if not self._homepage_burst(method, target, status, peer):
            self.write(_format_web_access(method, target, code, peer))

    def _homepage_burst(self, method: str, target: str, status: Optional[int], peer: str) -> bool:
        """同一来源短时间反复打开页面时只保留第一行。"""
        if method.upper() != "GET" or target != "/" or status is None or status >= 400:
            return False
        key = (peer, status)
        with self._lock:
            now = time.monotonic()
            last = self._home_seen.get(key)
            self._home_seen[key] = now
            if len(self._home_seen) > 64:
                cutoff = now - _WEB_HOME_BURST_SEC
                for stale in [item for item, seen in self._home_seen.items() if seen < cutoff]:
                    self._home_seen.pop(stale, None)
            return last is not None and (now - last) < _WEB_HOME_BURST_SEC

    def write(self, line: str) -> None:
        with self._lock:
            sys.stderr.write(line)
            sys.stderr.flush()


_web_log = _WebAccessLog()


# ============ 账户信息缓存与本地计次（/api/info） ============
# FOFA 的账户信息接口与搜索共用频率限制：搜索高峰期 /api/info 频繁失败，
# 右上角账户状态跟着显示异常。策略：
# - 进程内缓存最近一次成功的账户信息，接口一律先回缓存；
# - 每次 search 按返回条数本地累计（_account_cache.note_usage），回缓存时从中转站
#   「剩余查询」里扣掉；「今日剩余」按成功查询次数扣减；官方额度沿用接口值；
# - 缓存过期（成功 10 分钟 / 失败退避 1 分钟）且闲时（无导出/批量任务）
#   才在后台刷新真实值，响应带 pending_refresh，前端每 2 秒补取，刷新完成后停止。
_ACCOUNT_INFO_TTL = 600.0
_ACCOUNT_INFO_FAIL_TTL = 60.0
_ACCOUNT_INFO_FIELDS = (
    "isvip", "vip_level", "expiration", "remain_api_query", "remain_api_data",
    "relay", "today_remaining", "first_used", "fofa_server", "fofa_point",
    "remain_free_point", "source", "dailyRemaining", "username", "nickname", "avatar",
    "hunter_account_type", "hunter_order_start", "hunter_order_end", "hunter_phone", "hunter_is_charge",
    *_HUNTER_POINT_LABELS,
)


def _account_display_text(value: object, key: str) -> str:
    """避免控制字符干扰终端输出，孤立的代理码位也无法编码为 UTF-8。"""
    return re.sub(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]", " ", _redact_sensitive(value, key))


def _account_display_info(info: dict, key: str) -> dict:
    """CLI 和 Web 只展示已知的标量字段，成功响应也可能回显凭据。"""
    fields = {}
    for name in _ACCOUNT_INFO_FIELDS:
        if name not in info:
            continue
        value = info[name]
        if isinstance(value, str):
            value = _account_display_text(value, key)
        elif isinstance(value, float) and not math.isfinite(value):
            continue
        if value is None or isinstance(value, (str, int, float)):
            fields[name] = value
    return fields


@dataclass
class _AccountInfo:
    fofa_budget: _FofaBudget = field(default_factory=_FofaBudget)
    data: Optional[dict] = None
    fetched_at: float = 0.0
    error: str = ""
    inflight: bool = False
    rows: int = 0
    queries: int = 0
    quota_mark: int = 0
    query_mark: int = 0


def _account_cached_payload(now: float, state: _AccountInfo) -> dict:
    """调用方持锁时取快照；中转总余额按行数、今日余额按成功次数估算。"""
    if state.data is None:
        if state.fetched_at:
            return {"server_ok": False, "error": state.error or "账户信息获取失败"}
        return {"server_ok": None}
    info = dict(state.data)
    used = max(state.rows - state.quota_mark, 0)
    queries_used = max(state.queries - state.query_mark, 0)
    try:
        remain_value = int(str(info.get("remain_api_query")))
    except (TypeError, ValueError):
        remain_value = None  # "N/A" 等非数值不动，只报 local_used
    if info.get("relay") and remain_value is not None and remain_value >= 0 and used > 0:
        info["remain_api_query"] = max(remain_value - used, 0)
    if info.get("relay") and queries_used > 0:
        try:
            today_remaining = int(str(info.get("today_remaining")))
        except (TypeError, ValueError):
            pass  # 缺失或“不限”等非数值额度保持原样
        else:
            if today_remaining >= 0:
                info["today_remaining"] = max(today_remaining - queries_used, 0)
    if used > 0:
        info["local_used"] = used
    info["info_age_seconds"] = max(int(now - state.fetched_at), 0)
    return info


class _AccountInfoCache:
    """按凭据范围管理账户信息和成功计次。保护限额由各自的 _FofaBudget 加锁。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._states: dict[str, _AccountInfo] = defaultdict(_AccountInfo)

    @staticmethod
    def _scope(client: FofaClient | HunterClient) -> str:
        provider = "hunter" if isinstance(client, HunterClient) else "fofa"
        return _preview_cache_scope(client.base_url, client.key, provider)

    def budget(self, client: FofaClient) -> _FofaBudget:
        scope = self._scope(client)
        with self._lock:
            return self._states[scope].fofa_budget

    def note_usage(self, rows: int, client: FofaClient | HunterClient) -> None:
        scope = self._scope(client)
        with self._lock:
            state = self._states[scope]
            state.rows += max(int(rows), 0)
            state.queries += 1

    def payload(self, client: FofaClient | HunterClient, *, idle: bool) -> dict:
        """按凭据分别缓存；同一账号只允许一个余额请求在途。"""
        now = time.time()
        scope = self._scope(client)
        with self._lock:
            state = self._states[scope]
            first = state.fetched_at == 0.0
            ttl = _ACCOUNT_INFO_FAIL_TTL if state.error else _ACCOUNT_INFO_TTL
            hunter_used = isinstance(client, HunterClient) and not state.error and state.queries > state.query_mark
            refresh = not state.inflight and (first or hunter_used or (idle and now - state.fetched_at >= ttl))
            if refresh:
                state.inflight = True
            payload = _account_cached_payload(now, state)
            payload["pending_refresh"] = state.inflight
        if refresh and first:
            return self._fetch(client, state)
        if refresh:
            try:
                threading.Thread(
                    target=self._fetch,
                    args=(client, state),
                    daemon=True,
                    name="account-info-refresh",
                ).start()
            except RuntimeError:
                with self._lock:
                    state.inflight = False
                payload["pending_refresh"] = False
        return payload

    def _fetch(self, client: FofaClient | HunterClient, state: _AccountInfo) -> dict:
        """刷新已标记为 inflight 的账号，保留该账号最近一次成功的数据。"""
        now = time.time()
        with self._lock:
            queries_at_start = state.queries
        payload = None
        error = ""
        try:
            info = _read_account_status(client)
            if isinstance(info, QueryError):
                error = info.message or "账户信息获取失败"
                return {"server_ok": False, "error": error}
            payload = {"server_ok": True, **info}
            return payload
        finally:
            with self._lock:
                state.fetched_at = now
                state.error = error
                state.inflight = False
                if payload is not None:
                    state.data = payload
                    state.quota_mark = state.rows
                    # Hunter 查询可能在余额请求发出后完成，下一次读取还需刷新其积分。
                    state.query_mark = queries_at_start if isinstance(client, HunterClient) else state.queries


_account_cache = _AccountInfoCache()


# ============ Web 访问鉴权 ============

# 由配置文件的 web_auth（enabled/secret）控制。令牌为
# "{签发秒级时间戳}.{HMAC-SHA256(secret, 时间戳)}"，无服务端会话存储；
# 修改 web_auth.secret 立即吊销全部已发令牌（随配置热更新生效）。
WEB_AUTH_COOKIE_NAME = "fofatoto_auth"
WEB_AUTH_TOKEN_TTL = 30 * 86400  # 令牌有效期 30 天


def generate_web_auth_token(secret: str) -> str:
    """签发访问令牌：`{签发秒级时间戳}.{HMAC 签名}`。"""
    issued = str(int(time.time()))
    signature = hmac.new(
        secret.encode("utf-8"), issued.encode("ascii"), hashlib.sha256
    ).hexdigest()
    return f"{issued}.{signature}"


def verify_web_auth_token(token: str, secret: str) -> bool:
    """校验访问令牌：签名恒时比较 + 有效期检查；畸形令牌一律拒绝。"""
    if not secret or not token:
        return False
    parts = token.split(".", 1)
    if len(parts) != 2:
        return False
    issued, signature = parts
    # 秒级时间戳 2286 年前不超过 11 位，超长输入直接拒绝，避免无谓解析；
    # isdigit() 对部分非 ASCII 数字也返回 true，须配合 isascii() 收紧
    if len(issued) > 11 or not (issued.isascii() and issued.isdigit()):
        return False
    expected = hmac.new(
        secret.encode("utf-8"), issued.encode("ascii"), hashlib.sha256
    ).hexdigest()
    # 签名来自外部输入，统一转 bytes 后恒时比较（str 直接比较要求纯 ASCII）
    if not hmac.compare_digest(
        signature.encode("utf-8"), expected.encode("ascii")
    ):
        return False
    return 0 <= int(time.time()) - int(issued) < WEB_AUTH_TOKEN_TTL


# 登录失败全局限流（所有客户端共享一份计数）：滑动窗口内失败超过阈值后进入
# 冷却。冷却期间新的失败请求直接快速拒绝——单请求 sleep(1) 在
# ThreadingHTTPServer（每连接一线程）下不构成全局限流：并行连接各自休眠仍可
# 全速爆破，还会占满线程。冷却期不再逐请求 sleep，线程立即释放，同时把并行
# 爆破的有效速率压到窗口阈值。
# 初次检查后可能有其他请求填满窗口。失败记账时在锁内再检查，只有成功计入的失败才延时。
_WEB_AUTH_LOGIN_WINDOW = 60.0  # 失败统计窗口（秒）
_WEB_AUTH_LOGIN_MAX_FAILS = 5  # 窗口内允许的失败次数
_WEB_AUTH_LOGIN_COOLDOWN = 60.0  # 达到阈值后的冷却时长（秒）

class _LoginThrottle:
    """所有客户端共用一个失败窗口。比较密钥、延时和响应均在锁外。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._failures: list[float] = []

    def _prune_locked(self, now: float) -> float:
        """清理过期失败并返回剩余冷却秒数。调用方须已持有 self._lock。"""
        while self._failures and now - self._failures[0] > _WEB_AUTH_LOGIN_WINDOW:
            self._failures.pop(0)
        if len(self._failures) >= _WEB_AUTH_LOGIN_MAX_FAILS:
            return max(
                0.0,
                _WEB_AUTH_LOGIN_COOLDOWN - (now - self._failures[-1]),
            )
        return 0.0

    def remaining(self, now: float) -> float:
        """返回登录冷却剩余秒数；0 表示当前不在冷却期。顺带清理过期记录。"""
        with self._lock:
            return self._prune_locked(now)

    def record_failure(self, now: float) -> bool:
        """记一次登录失败。窗口已满时不追加并返回 False，调用方应快速 429 而不是 sleep。"""
        with self._lock:
            self._prune_locked(now)
            if len(self._failures) >= _WEB_AUTH_LOGIN_MAX_FAILS:
                return False
            self._failures.append(now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._failures.clear()


_login_throttle = _LoginThrottle()


def _client_disconnected(conn: object) -> bool:
    """检测客户端 TCP 连接是否已断开，避免预览取消后继续分页消耗积分。"""
    if type(conn) is not socket.socket:
        return False
    try:
        if conn.fileno() < 0:
            return True
        readable, _, _ = select.select([conn], [], [], 0)
        if not readable:
            return False
        return conn.recv(1, socket.MSG_PEEK) == b""
    except BlockingIOError:
        return False
    except OSError:
        return True
    except ValueError:
        return False


WEB_LOGIN_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>FOFATOTO - 访问鉴权</title>
<style>
:root{--primary-dark:#0f2440;--accent:#3182ce;--accent-hover:#2b6cb0;--accent-border:rgba(49,130,206,0.3);--bg:#e6e9ee;--card-bg:#fff;--text:#1a202c;--text-secondary:#64748b;--border:#d0d5dd;--danger:#dc2626}
*{box-sizing:border-box;margin:0;padding:0}
::-webkit-scrollbar{width:8px;height:8px;background:transparent}
::-webkit-scrollbar-track,::-webkit-scrollbar-corner{background:transparent}
::-webkit-scrollbar-thumb{background:rgba(100,116,139,.32);background-clip:padding-box;border:2px solid transparent;border-radius:8px;min-height:32px;min-width:32px}
::-webkit-scrollbar-thumb:hover{background-color:rgba(100,116,139,.55)}
::-webkit-scrollbar-thumb:active{background-color:rgba(71,85,105,.7)}
::-webkit-scrollbar-button{display:none;width:0;height:0}
@supports not selector(::-webkit-scrollbar){*{scrollbar-width:thin;scrollbar-color:rgba(100,116,139,.4) transparent}}
body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;background:var(--bg);color:var(--text);font-size:13px;line-height:1.5;min-height:100dvh;display:flex;align-items:center;justify-content:center;padding:16px}
.login-card{background:var(--card-bg);border:1px solid var(--border);border-left:3px solid var(--accent-border);border-radius:2px;padding:32px 28px;width:100%;max-width:340px;box-shadow:0 6px 24px rgba(15,36,64,0.08)}
.login-title{font-size:17px;font-weight:700;letter-spacing:1.5px;color:var(--primary-dark);text-align:center}
.login-sub{font-size:12px;color:var(--text-secondary);text-align:center;margin:6px 0 20px}
.login-input{width:100%;padding:9px 12px;font-size:13px;border:1px solid var(--border);border-radius:2px;background:#fafbfc;color:var(--text);outline:none;transition:all 0.15s ease}
.login-input:focus{border-color:var(--accent);background:#fff}
.login-error{display:none;color:var(--danger);font-size:12px;margin:8px 0 0;word-break:break-all}
.btn{display:block;width:100%;margin-top:16px;padding:9px 20px;font-size:13px;font-weight:600;border:1px solid var(--accent);border-radius:2px;cursor:pointer;background:var(--accent);color:#fff;transition:all 0.15s ease}
.btn:hover{background:var(--accent-hover)}
.btn:disabled{opacity:.65;cursor:not-allowed}
</style>
</head>
<body>
<div class="login-card">
<div class="login-title">FOFATOTO</div>
<div class="login-sub">请输入访问密钥</div>
<input type="password" class="login-input" id="secretInput" placeholder="访问密钥" autocomplete="off">
<div class="login-error" id="loginError"></div>
<button class="btn" id="loginBtn" onclick="submitLogin()">登录</button>
</div>
<script>
function submitLogin(){var inp=document.getElementById("secretInput"),btn=document.getElementById("loginBtn"),err=document.getElementById("loginError"),v=inp.value;if(!v){err.textContent="请输入访问密钥";err.style.display="block";return}btn.disabled=true;btn.textContent="验证中...";err.style.display="none";fetch("/api/auth/login",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({secret:v})}).then(function(r){return r.json()}).then(function(data){if(data.success){location.href="/"}else{btn.disabled=false;btn.textContent="登录";err.textContent=data.error||"密钥错误";err.style.display="block";inp.select()}}).catch(function(e){btn.disabled=false;btn.textContent="登录";err.textContent="网络错误: "+e.message;err.style.display="block"})}
document.addEventListener("DOMContentLoaded",function(){var inp=document.getElementById("secretInput");inp.addEventListener("keydown",function(e){if(e.key==="Enter"){e.preventDefault();submitLogin()}});inp.focus()});
</script>
</body>
</html>"""


class FofaWebHandler(http.server.BaseHTTPRequestHandler):
    """FOFA Web UI 请求处理器"""

    config_manager: ConfigManager
    listen_host: str = "127.0.0.1"
    _request_config: Optional[_ConfigSnapshot] = None

    # 路由表按方法名派发（getattr 到实例），实例级替换/mock 可直接生效；
    # 鉴权豁免的 POST 集中在一处：登录/登出本身是鉴权流程的一部分。
    _GET_ROUTES = {
        "/": "_handle_index",
        "/api/config": "_handle_config",
        "/api/info": "_handle_info",
        "/api/update": "_handle_update",
        "/api/progress": "_handle_progress",
        "/api/export/download": "_handle_export_download",
    }
    _POST_ROUTES = {
        "/api/auth/login": "_handle_login",
        "/api/auth/logout": "_handle_logout",
        "/api/query/convert": "_handle_query_convert",
        "/api/search": "_handle_search",
        "/api/search/aggregate": "_handle_aggregate_search",
        "/api/icon": "_handle_icon",
        "/api/export": "_handle_export",
        "/api/batch": "_handle_batch",
        "/api/progress/cancel": "_handle_cancel",
    }
    _AUTH_EXEMPT_POST = frozenset({"/api/auth/login", "/api/auth/logout"})

    def log_request(self, code="-", size="-"):
        # 本请求周期已有状态码落账（含被静默的轮询/探测）：即使响应写回
        # 阶段客户端断开，也不再补 dropped，避免同一请求出现 200 + dropped 两行。
        self._web_status_logged = True
        _web_log.request(
            getattr(self, "command", None) or "-", getattr(self, "path", "") or "/",
            code, getattr(self, "client_address", None),
        )

    def log_error(self, format, *args):
        # send_error 会先打这条，紧接着 log_request 再打一行状态码，去掉重复。
        if format == "code %d, message %s":
            return
        self.log_message(format, *args)

    def log_message(self, format, *args):
        try:
            message = format % args
        except (TypeError, ValueError):
            message = " ".join(str(part) for part in (format, *args))
        message = message.translate(_control_char_table())
        peer = _web_peer_label(getattr(self, "client_address", None))
        prefix = f"{peer} " if peer else ""
        _web_log.write(f"[web] {prefix}{message}\n")

    def handle_one_request(self):
        # 客户端在响应写回前断开（刷新页面、探活探测、代理/Tailscale 掐断
        # 连接）是正常现象。socketserver 默认会为这类 BrokenPipeError /
        # ConnectionResetError 打整段 traceback，这里改为安静关闭连接，
        # 只补一行 dropped 日志。send_response 在头部阶段已调 log_request：
        # 已记录过状态码的请求（断开发生在正文/flush 阶段）不重复记账。
        self._web_status_logged = False
        try:
            super().handle_one_request()
        except ConnectionError:
            self.close_connection = True
            if getattr(self, "_web_status_logged", False):
                return
            method = str(getattr(self, "command", None) or "-")
            target = _web_log_target(getattr(self, "path", "") or "/")
            peer = _web_peer_label(getattr(self, "client_address", None))
            _web_log.write(_format_web_access(method, target, "dropped", peer))

    def _send_json(
        self,
        data: dict,
        status: int = 200,
        extra_headers: Optional[list] = None,
    ):
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        for name, value in extra_headers or []:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(json.dumps(data, ensure_ascii=False).encode("utf-8"))

    def _request_web_secret(self) -> str:
        config = self._request_config or getattr(self, "config_manager", None)
        secret = getattr(config, "web_auth_secret", "")
        return secret if isinstance(secret, str) else ""

    def _send_error(
        self, error, status: int = 200, data: Optional[dict] = None, *,
        client: FofaClient | HunterClient | None = None,
    ):
        issue = QueryError.capture(error, client.key if client else "", self._request_web_secret())
        payload = {"success": False, "error": issue.message}
        if data:
            payload["data"] = data
        self._send_json(payload, status)

    def _requested_account_status(self, parsed) -> tuple[Optional[_ConfiguredAccount], dict]:
        parsed = parsed or urlparse(getattr(self, "path", ""))
        params = parse_qs(parsed.query, keep_blank_values=True)
        config = self._request_config or self.config_manager
        return config.account_status(
            params.get("account", [None])[0],
            account_id=params.get("account_id", [None])[0],
        )

    def _require_client(self, parsed, *, allow_hunter: bool = False) -> FofaClient | HunterClient | None:
        account, data = self._requested_account_status(parsed)
        if account:
            if account.provider == "fofa" or allow_hunter:
                return account.make_client(data["account_id"])
            error = "Hunter 账号支持即时预览，深度导出和批量查询请使用 FOFA 账号。"
        else:
            error = "所选账号不可用，请重新选择" if data["account_missing"] else "未配置有效的 API Key"
        self._send_error(error, data=data)
        return None

    def _send_html(self, html: str, status: int = 200):
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(html.encode("utf-8"))

    def _send_file(self, stream, filename: str):
        size = stream.seek(0, os.SEEK_END)
        stream.seek(0)
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        while chunk := stream.read(65536):
            self.wfile.write(chunk)

    def _read_body(self) -> dict:
        length = _request_body_length(self.headers.get("Content-Length"))
        if length == 0:
            return {}
        body = self.rfile.read(length)
        if len(body) != length:
            raise FofaAPIError("Invalid request body: incomplete JSON")
        try:
            data = _load_local_json(body.decode("utf-8"))
        except (ValueError, RecursionError):
            raise FofaAPIError("Invalid request body: expected valid UTF-8 JSON") from None
        if not isinstance(data, dict):
            raise FofaAPIError("Invalid request body: expected a JSON object")
        return data

    def _request_auth_token(self) -> str:
        """从 Cookie 头提取访问令牌；缺失或畸形返回空串。"""
        try:
            cookie = http.cookies.SimpleCookie()
            cookie.load(self.headers.get("Cookie", "") or "")
            morsel = cookie.get(WEB_AUTH_COOKIE_NAME)
            return morsel.value if (morsel and morsel.value) else ""
        except (http.cookies.CookieError, AttributeError):
            return ""

    def _web_auth_check(self, path: str) -> bool:
        """读取不到可靠的鉴权设置时拒绝访问。"""
        config = self._request_config or self.config_manager
        enabled, secret, auth_error = config.web_auth_settings()
        if auth_error:
            if path == "/":
                self._send_html(
                    '<!DOCTYPE html><html lang="zh-CN"><meta charset="UTF-8">'
                    '<title>FOFATOTO · 配置错误</title><h1>无法读取配置</h1>'
                    f"<p>{html.escape(auth_error)}</p>"
                    "<p>请修复并保存配置文件，再刷新页面。</p></html>",
                    503,
                )
            else:
                self._send_json({"success": False, "error": auth_error}, 503)
            return True
        if not enabled or verify_web_auth_token(self._request_auth_token(), secret):
            return False
        if path == "/":
            self._send_html(WEB_LOGIN_HTML)
        else:
            self._send_json(
                {"success": False, "error": "未认证或认证已过期，请刷新页面重新登录"},
                401,
            )
        return True

    def _handle_login(self, parsed=None):
        """POST /api/auth/login：验证访问密钥并签发鉴权 Cookie。"""
        cm = self._request_config or self.config_manager
        enabled, secret, startup_error = cm.web_auth_settings()
        if startup_error:
            self._send_error(startup_error, 503)
            return
        try:
            body = self._read_body()
        except FofaAPIError as e:
            self._send_error(e, 401)
            return
        submitted = body.get("secret", "") if isinstance(body, dict) else ""
        submitted = submitted if isinstance(submitted, str) else ""
        if not enabled:
            self._send_error("当前配置未开启 web_auth 访问鉴权", 401)
            return
        if not secret:
            self._send_error(
                f"未配置访问密钥：请在 {cm.config_file}（{cm.config_format}）设置 web_auth.secret 后刷新重试",
                401,
                data={"config_path": str(cm.config_file), "config_format": cm.config_format},
            )
            return
        now = time.time()
        remaining = _login_throttle.remaining(now)
        if remaining > 0:
            # 冷却期快速拒绝：不比较、不睡眠，线程立即释放，
            # 并行连接无法再逐请求占住线程。
            self._send_json(
                {
                    "success": False,
                    "error": f"登录尝试过于频繁，请约 {int(remaining) + 1} 秒后再试",
                },
                429,
            )
            return
        if not secrets.compare_digest(
            submitted.encode("utf-8"), secret.encode("utf-8")
        ):
            # 上面的冷却检查已经放开锁。并行失败会同时看到空窗口，必须在记账的
            # 同一临界区里再次裁决：超额的不 sleep，避免占满线程。
            if not _login_throttle.record_failure(now):
                remaining = _login_throttle.remaining(now)
                self._send_json(
                    {
                        "success": False,
                        "error": f"登录尝试过于频繁，请约 {int(remaining) + 1} 秒后再试",
                    },
                    429,
                )
                return
            time.sleep(1)  # 仅未超额的失败停 1 秒；并行超额请求已在锁内改为 429
            self._send_error("访问密钥错误", 401)
            return
        _login_throttle.reset()  # 登录成功即清账，不把历史失败留给下一个合法用户
        self._send_json(
            {"success": True},
            extra_headers=[
                (
                    "Set-Cookie",
                    f"{WEB_AUTH_COOKIE_NAME}={generate_web_auth_token(secret)}; "
                    f"Path=/; Max-Age={WEB_AUTH_TOKEN_TTL}; HttpOnly; SameSite=Strict",
                )
            ],
        )

    def _handle_logout(self, parsed=None):
        """POST /api/auth/logout：清除鉴权 Cookie（幂等，未认证也可调用）。"""
        self._send_json(
            {"success": True},
            extra_headers=[
                (
                    "Set-Cookie",
                    f"{WEB_AUTH_COOKIE_NAME}=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict",
                )
            ],
        )

    def _handle_index(self, parsed=None):
        self._send_html(render_web_html())

    def _dispatch_request(self, routes, auth_exempt=()):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        name = routes.get(path)
        force = name == "_handle_config" and parse_qs(parsed.query).get("reload") == ["1"]
        self._request_config = self.config_manager.snapshot()
        try:
            if path not in auth_exempt and self._web_auth_check(path):
                return
            if force:
                self._request_config = self.config_manager.snapshot(force=True)
                if self._web_auth_check(path):
                    return
            if name is None:
                self._send_json({"success": False, "error": "Not found"}, 404)
                return
            getattr(self, name)(parsed)
        finally:
            self._request_config = None

    def do_GET(self):
        self._dispatch_request(self._GET_ROUTES)

    def do_POST(self):
        self._dispatch_request(self._POST_ROUTES, self._AUTH_EXEMPT_POST)

    def _handle_update(self, parsed=None):
        self._send_json({"success": True, "data": snapshot_update()})

    def _handle_config(self, parsed=None):
        _, data = self._requested_account_status(parsed)
        self._send_json({"success": True, "data": data})

    def _handle_info(self, parsed=None):
        account, data = self._requested_account_status(parsed)
        if account is None:
            data["server_ok"] = False
        else:
            data.update(_account_cache.payload(account.make_client(), idle=not _export_manager.busy()))
        self._send_json({"success": True, "data": data})

    def _handle_query_convert(self, parsed=None):
        try:
            body = self._read_body()
            query = convert_query_syntax(
                body.get("query"),
                body.get("source"),
                body.get("target"),
                icon_pairs=body.get("icon_pairs"),
                allow_empty_placeholders=bool(body.get("allow_empty", False)),
            )
        except (ValueError, FofaAPIError) as e:
            self._send_error(e)
            return
        self._send_json({"success": True, "data": {"query": query}})

    def _preview_cancel_check(self) -> Optional[Callable[[], bool]]:
        conn = getattr(self, "connection", None)
        if type(conn) is not socket.socket:
            return None
        lock = threading.Lock()
        disconnected = False

        def cancelled() -> bool:
            nonlocal disconnected
            with lock:
                if not disconnected and _client_disconnected(conn):
                    disconnected = True
                return disconnected

        return cancelled

    def _handle_search(self, parsed=None):
        client = None
        try:
            client = self._require_client(parsed, allow_hunter=True)
            if not client:
                return
            body = self._read_body()
            query = body.get("query", "")
            if not isinstance(query, str) or not query.strip():
                self._send_error("Query is required")
                return
            provider = "hunter" if isinstance(client, HunterClient) else "fofa"
            scope = _preview_cache_scope(client.base_url, client.key, provider)
            if "account_scope" in body and body["account_scope"] != scope:
                self._send_error("所选账号配置已更新，请重新查询")
                return
            query = convert_query_syntax(
                query, body.get("syntax", provider), provider, icon_pairs=body.get("icon_pairs"),
            )
            fields = body.get("fields")
            if fields is None:
                fields = ""
            if not isinstance(fields, str):
                self._send_error("查询字段需要用逗号分隔")
                return
            size = _preview_size(body.get("size"), provider)
            hunter_time_range = (
                _normalize_hunter_time_range(body.get("hunter_time_range"))
                if provider == "hunter"
                else HUNTER_TIME_RANGE_DEFAULT
            )
            cancel_check = self._preview_cancel_check()
            result = _preview_search(
                client, query, fields.strip(), size, full=bool(body.get("full", False)),
                hunter_time_range=hunter_time_range, web_secret=self._request_web_secret(),
                cancel_check=cancel_check,
            )
            if result.error:
                self._send_error(result.error)
                return
            self._send_json({"success": True, "data": result.single_payload(provider, client.account_name)})
        except KeyboardInterrupt:
            raise ConnectionAbortedError("客户端已取消预览查询") from None
        except Exception as e:
            self._send_error(e, client=client)

    def _handle_aggregate_search(self, parsed=None):
        try:
            body = self._read_body()
            syntax = body.get("syntax", "fofa")
            query = convert_query_syntax(body.get("query"), syntax, syntax)
            icon_pairs = body.get("icon_pairs")
            _normalize_icon_pairs(icon_pairs)
            selected = body.get("accounts", {})
            if not isinstance(selected, dict) or any(
                not isinstance(selected.get(provider, ""), str) for provider in AGGREGATE_PROVIDERS
            ):
                raise FofaAPIError("聚合查询需要分别指定 FOFA 和 Hunter 的账号标识")
            scopes = body.get("account_scopes", {})
            if not isinstance(scopes, dict) or any(not isinstance(value, str) for value in scopes.values()):
                raise FofaAPIError("账号配置标识无效，请重新查询")
            fields = body.get("fields")
            if fields is None:
                fields = ""
            if not isinstance(fields, str):
                raise FofaAPIError("查询字段需要用逗号分隔")
            columns = list(dict.fromkeys(_field_names(fields))) or AGGREGATE_DEFAULT_FIELD_LIST
            if set(columns) - AGGREGATE_FIELD_MAP.keys() - {"source"}:
                raise FofaAPIError("聚合查询包含未知返回字段，请重新选择")
            columns = ["source", *(column for column in columns if column != "source")]
            size = _preview_size(body.get("size"), "aggregate")
            hunter_time_range = _normalize_hunter_time_range(body.get("hunter_time_range"))
        except (ValueError, FofaAPIError) as e:
            self._send_error(e)
            return

        # 两个账号都从请求鉴权时的快照读取，避免查询过程中热更新而混用凭据。
        config = self._request_config or self.config_manager.snapshot()
        web_secret = self._request_web_secret()
        cancel_check = self._preview_cancel_check()

        def preview_source(provider: str) -> PreviewResult:
            account_id = selected.get(provider, "")
            account = config.accounts.get(account_id)
            if account is None or account.provider != provider:
                error = QueryError(ErrorKind.ACCOUNT, f"请在账号菜单中选择可用的 {_QUERY_SYNTAX_NAMES[provider]} 账号")
                return PreviewResult(account_id, "", error=error)
            if provider in scopes and scopes[provider] != account.cache_scope:
                error = QueryError(ErrorKind.ACCOUNT, "所选账号配置已更新，请重新查询")
                return PreviewResult(account_id, account.cache_scope, error=error)
            try:
                provider_query = convert_query_syntax(query, syntax, provider, icon_pairs=icon_pairs)
                client = account.make_client(account_id)
                return _preview_search(
                    client, provider_query, _aggregate_provider_fields(provider, columns), size,
                    hunter_time_range=hunter_time_range, web_secret=web_secret, aggregate=True,
                    cancel_check=cancel_check,
                )
            except Exception as exc:
                error = QueryError.capture(exc, account.key, web_secret)
                return PreviewResult(account_id, account.cache_scope, error=error)

        try:
            with ThreadPoolExecutor(max_workers=len(AGGREGATE_PROVIDERS)) as pool:
                sources = dict(zip(AGGREGATE_PROVIDERS, pool.map(preview_source, AGGREGATE_PROVIDERS)))
        except KeyboardInterrupt:
            raise ConnectionAbortedError("客户端已取消聚合预览查询") from None
        data = _aggregate_preview_payload(sources, columns)
        if all(source.error for source in sources.values()):
            self._send_error("两个来源均未能完成查询", data=data)
            return
        self._send_json({"success": True, "data": data})

    def _icon_proxy_policy(self) -> tuple[bool, str]:
        config = self._request_config
        if config is None:
            cm = getattr(self, "config_manager", None)
            config = cm.snapshot() if cm is not None else None
        icon_use_proxy, icon_proxy = config.icon_settings() if config is not None else (None, "")
        server = getattr(self, "server", None)
        server_addr = getattr(server, "server_address", None)
        host = (
            server_addr[0]
            if isinstance(server_addr, tuple) and server_addr
            else getattr(self, "listen_host", "127.0.0.1")
        )
        return _effective_icon_proxy_policy(
            icon_use_proxy, icon_proxy, local_only=_is_loopback_host(str(host))
        )

    def _handle_icon(self, parsed=None):
        try:
            body = self._read_body()
            target = str(body.get("target", "")).strip()
            if not target:
                self._send_error("Target is required")
                return
            allow_proxy, proxy_url = self._icon_proxy_policy()
            info = resolve_icon_cached(target, allow_proxy=allow_proxy, proxy_url=proxy_url)
            self._send_json(
                {
                    "success": True,
                    "data": {
                        "icon_hash": info["icon_hash"],
                        "icon_md5": info["icon_md5"],
                        "icon_url": info["icon_url"],
                        "icon_size": info["icon_size"],
                        "source": info["source"],
                    },
                }
            )
        except IconExtractError as e:
            self._send_error(e)
        except Exception as e:
            self._send_error(e)

    def _handle_export(self, parsed=None):
        self._submit_web_export(parsed, batch=False)

    def _handle_batch(self, parsed=None):
        self._submit_web_export(parsed, batch=True)

    def _submit_web_export(self, parsed, *, batch: bool):
        """受理时绑定客户端、校验参数，在同一临界区检查并登记两类任务。"""
        client = None
        try:
            client = self._require_client(parsed)
            if not client:
                return
            body = self._read_body()
            if batch:
                base_query = body.get("base_query", "")
                targets = normalize_batch_targets(body.get("targets", []))
                if not base_query or not targets:
                    self._send_error("Base query and targets required")
                    return
                queries = expand_placeholder_query(base_query, targets, body.get("placeholder", "{}"))
            else:
                query = body.get("query", "")
                if not query:
                    self._send_error("Query is required")
                    return

            fields = body.get("fields") or DEFAULT_FIELDS
            try:
                max_size = max(0, int(body.get("max_size", 0)))
            except (TypeError, ValueError):
                max_size = 0

            plan = _ExportPlan(
                fields=fields, max_size=max_size,
                full=not batch and bool(body.get("full")), force_deep=not batch,
            )
            task_id = uuid.uuid4().hex[:12]
            secret = self._request_web_secret()
            if batch:
                task = ExportTask(
                    task_id=task_id, kind="batch", account_name=client.account_name,
                    total_targets=len(queries), target_count=len(queries),
                )
                target = self._run_batch_task
                args = (task_id, client, queries, plan, secret)
            else:
                task = ExportTask(task_id=task_id, kind="export", account_name=client.account_name)
                target = self._run_export_task
                args = (task_id, client, query, plan, secret)

            if not _export_manager.submit(task, target, args):
                self._send_error("已有导出任务正在运行，请先取消或等待完成")
                return
            self._send_json({"success": True, "task_id": task_id})
        except Exception as e:
            self._send_error(e, client=client)

    def _run_export_task(self, task_id, client, query, plan: _ExportPlan, web_secret=""):
        try:
            stats = plan.execute(
                client, query, progress_callback=_export_manager.progress_callback(task_id),
                cancel_check=_export_manager.cancel_check(task_id),
            )
            _complete_web_export(task_id, plan.fields, stats, client.key, web_secret)
        except KeyboardInterrupt:
            _export_manager.finish(task_id, "error", error="已取消")
        except Exception as e:
            _export_manager.finish(task_id, "error", error=QueryError.capture(e, client.key, web_secret).message)

    def _handle_progress(self, parsed):
        params = parse_qs(parsed.query)
        task_id = params.get("task_id", [None])[0]

        if not task_id:
            self._send_error("task_id required")
            return

        snapshot = _export_manager.snapshot(task_id)

        if snapshot is None:
            self._send_error("Task not found")
            return
        self._send_json({"success": True, "data": snapshot})

    def _handle_export_download(self, parsed):
        params = parse_qs(parsed.query)
        task_id = params.get("task_id", [None])[0]
        fmt = params.get("format", ["csv"])[0]

        with _export_manager.download(task_id) as (status, artifact):
            if status is None:
                self._send_error(
                    "导出任务不存在或已过期（任务完成后约 30 分钟自动清理），请重新导出", 404
                )
                return
            if status != "done" or artifact is None:
                self._send_error("Export not ready", 404)
                return
            if fmt not in _EXPORT_TEXT_OPTIONS:
                self._send_error("不支持的下载格式", 404)
                return

            # 先完成转换再发响应头。小文件留在内存，大文件溢写到独占临时文件。
            with tempfile.SpooledTemporaryFile(max_size=1024 * 1024, prefix="fofatoto-download-") as output:
                try:
                    artifact.render(fmt, output)
                except (OSError, EOFError, ValueError):
                    self._send_error("生成下载文件失败，请检查临时目录空间后重试", 500)
                    return
                self._send_file(output, f"{artifact.name}.{fmt}")

    def _run_batch_task(self, task_id, client, queries, plan: _ExportPlan, web_secret=""):
        try:
            batch = BatchResult()
            total = len(queries)

            def start_target(index, _query):
                _export_manager.start_target(task_id, index, total, 0 if plan.deep else plan.max_size)
                if plan.deep:
                    return _export_manager.batch_progress_callback(
                        task_id, index, total, len(batch.results), batch.total_quota_used,
                    )

            def finish_target(index, outcome):
                _export_manager.finish_target(task_id, index, total, batch, outcome)

            interrupted = False
            try:
                _execute_batch(
                    client, queries, plan, batch, start_target=start_target, finish_target=finish_target,
                    cancel_check=_export_manager.cancel_check(task_id), extra_secrets=(web_secret,),
                )
            except KeyboardInterrupt:
                interrupted = True

            _complete_web_export(task_id, plan.fields, batch, client.key, web_secret, interrupted=interrupted)
        except KeyboardInterrupt:
            _export_manager.finish(task_id, "error", error="已取消")
        except Exception as e:
            _export_manager.finish(task_id, "error", error=QueryError.capture(e, client.key, web_secret).message)

    def _handle_cancel(self, parsed=None):
        parsed = parsed or urlparse(self.path)
        params = parse_qs(parsed.query)
        task_id = params.get("task_id", [None])[0]
        discard = params.get("discard", ["0"])[0] == "1"

        _export_manager.cancel(task_id, discard=discard)
        self._send_json({"success": True})


def _find_available_port(
    start_port: int = DEFAULT_WEB_PORT,
    max_attempts: int = 20,
    host: str = "127.0.0.1",
) -> int:
    for offset in range(max_attempts):
        port = start_port + offset
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind((host, port))
                return port
        except OSError:
            continue
    raise OSError(
        f"未找到可用端口（尝试 {start_port}-{start_port + max_attempts - 1}，"
        f"监听地址 {host}）"
    )


def _open_browser(url: str) -> bool:
    """尝试在本地环境自动打开浏览器；无法打开时返回 False。

    场景处理:
    - WSL 环境: 调起 Windows 侧默认浏览器（explorer.exe）
    - SSH 会话: 跳过自动打开，避免 X11 转发弹窗和 xdg-open 报错刷屏
    - Linux 无图形环境（无 DISPLAY/WAYLAND_DISPLAY）: 跳过自动打开
    - 其他: 交给系统默认浏览器
    """
    try:
        if os.environ.get("WSL_DISTRO_NAME"):
            subprocess.Popen(
                ["explorer.exe", url],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        if os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_CLIENT"):
            return False
        if sys.platform.startswith("linux") and not (
            os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
        ):
            return False
        webbrowser.open(url)
        return True
    except Exception:
        return False


def _lan_ips() -> list[str]:
    """枚举本机局域网 IPv4 地址（0.0.0.0 监听时用于提示访问地址）。"""
    try:
        ips = {
            ip
            for ip in socket.gethostbyname_ex(socket.gethostname())[2]
            if not ip.startswith("127.")
        }
        return sorted(ips)
    except OSError:
        return []


class _FofaHTTPServer(http.server.ThreadingHTTPServer):
    """ThreadingHTTPServer + 安静的连接断开处理。

    socketserver 默认对每个请求异常打整段 traceback（"Exception occurred
    during processing of request"）。客户端断开类异常已在 handler 层记为
    dropped，这里直接吞掉；其余意外异常压缩成单行日志，不再刷屏。
    """

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, ConnectionError):
            return
        peer = _web_peer_label(client_address)
        message = f"{type(exc).__name__}: {exc}".translate(_control_char_table())
        _web_log.write(
            f"{GRAY}[web]{RESET} {peer} 请求处理异常 {YELLOW}{message}{RESET}\n"
        )


class FofaWebServer:
    """FOFA Web UI 服务器"""

    def __init__(
        self,
        config_manager: ConfigManager,
        port: int = 0,
        host: str = "127.0.0.1",
        auto_open: bool = True,
    ):
        self.config_manager = config_manager
        self.host = host
        self.auto_open = auto_open
        try:
            socket.getaddrinfo(host, None, family=socket.AF_INET)
        except socket.gaierror:
            raise ValueError(f"无效的监听地址: {host}") from None
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind((host, 0))
        except OSError as e:
            raise ValueError(f"无法绑定监听地址 {host}: {e}") from None
        self.port = port or _find_available_port(host=host)
        self.httpd = None

    def start(self):
        FofaWebHandler.config_manager = self.config_manager
        FofaWebHandler.listen_host = self.host

        # _FofaHTTPServer 继承 ThreadingHTTPServer，默认已启用 daemon_threads
        # 与 allow_reuse_address（HTTPServer 类属性），无需重复设置
        self.httpd = _FofaHTTPServer((self.host, self.port), FofaWebHandler)
        _cleanup_legacy_web_exports()
        _export_manager.start_cleanup()

        is_wildcard = self.host == "0.0.0.0"
        url_host = "127.0.0.1" if is_wildcard else self.host
        print(f"\n{GREEN}[*] Web UI 已启动: {CYAN}http://{url_host}:{self.port}{RESET}")
        if is_wildcard:
            for ip in _lan_ips():
                print(f"[*] 局域网访问: {CYAN}http://{ip}:{self.port}{RESET}")
        snap = self.config_manager.snapshot()
        enabled, secret, startup_error = snap.web_auth_settings()
        icon_use_proxy, icon_proxy = snap.icon_settings()
        auth_active = enabled and bool(secret)
        is_loopback = _is_loopback_host(self.httpd.server_address[0])
        if startup_error:
            print(f"{YELLOW}[!] 请修复配置文件后再访问 Web UI{RESET}")
        elif enabled:
            if auth_active:
                print(
                    f"{GREEN}[*] Web 访问鉴权已开启（配置项 web_auth.secret）{RESET}"
                )
            else:
                print(
                    f"{YELLOW}[!] web_auth 已开启但未设置密钥（web_auth.secret 为空），"
                    f"任何访问密钥都无法登录，请先补充配置{RESET}"
                )
        if not is_loopback and not enabled and not startup_error:
            print(
                f"{YELLOW}[!] 监听地址为非回环地址且访问鉴权未生效，"
                f"局域网内其他人可以访问账号信息并使用查询额度，"
                f"建议在配置文件中开启 web_auth 访问鉴权{RESET}"
            )
        if not is_loopback and (icon_use_proxy is True or icon_proxy):
            print(
                f"{YELLOW}[!] 非回环监听已禁用 [icon] 代理，仅直连已校验的公网地址{RESET}"
            )
        print(f"[*] 按 {RED}Ctrl+C{RESET} 停止服务器\n")

        url = f"http://{url_host}:{self.port}"
        if self.auto_open and not _open_browser(url):
            print(
                f"[*] 当前环境无图形桌面，请在浏览器手动打开: {CYAN}{url}{RESET}"
            )

        announce_update(blocking=False)

        try:
            self.httpd.serve_forever()
        except KeyboardInterrupt:
            print(f"\n[*] 服务器已停止")
            _export_manager.stop_cleanup()
            self.httpd.shutdown()


# ============ 主函数 ============


def _configure_output_stream(stream):
    """重定向时逐行写日志，当前编码无法表示中文时改用 UTF-8。"""
    if not hasattr(stream, "reconfigure") or stream.isatty():
        return
    try:
        "配置文件".encode(stream.encoding)
        encoding = None  # 保留能显示中文的现有编码，例如 Windows 上的 GBK。
    except (UnicodeEncodeError, LookupError):
        encoding = "utf-8"
    stream.reconfigure(encoding=encoding, errors="backslashreplace", line_buffering=True)


def main():
    _configure_output_stream(sys.stdout)
    _configure_output_stream(sys.stderr)
    parser = build_parser()
    args = parser.parse_args()
    if args.no_update_check:
        suppress_update_check()
    if args.icon and args.web:
        print("[!] --icon 与 -w/--web 不能同时使用", file=sys.stderr)
        sys.exit(1)
    if args.icon and args.batch_file:
        print("[!] --icon 与 -b/--batch 不能同时使用", file=sys.stderr)
        sys.exit(1)
    web_mode = args.web or (not args.query and not args.batch_file and not args.check and not args.icon)

    config_manager = ConfigManager(args.config)
    config_manager.ensure_exists()

    print(BANNER)
    print(f"[*] 配置文件（{config_manager.config_format}）: {config_manager.config_file}")
    if not web_mode:
        announce_update(blocking=True)

    config_manager.load()
    for issue in config_manager.config_issues:
        if issue != config_manager._config_read_error:  # 读取错误已由 load() 报出
            print(f"[!] 配置提示：{issue}", file=sys.stderr)

    if web_mode:
        if not config_manager.is_valid() and not config_manager._config_read_error:
            print("[*] Web UI 将显示 API Key 配置引导")
        try:
            server = FofaWebServer(
                config_manager,
                port=args.port,
                host=args.host or "127.0.0.1",
                auto_open=args.host is None,
            )
        except ValueError as e:
            print(f"[!] {e}", file=sys.stderr)
            sys.exit(1)
        server.start()
        return

    client = config_manager.get_client()
    if not client:
        print("[!] 未找到有效的 API 凭证", file=sys.stderr)
        print(f"[*] 请编辑 {config_manager.config_file}（{config_manager.config_format}）后重试。", file=sys.stderr)
        print(config_manager.config_template, end="", file=sys.stderr)
        sys.exit(1)

    hunter = isinstance(client, HunterClient)
    if hunter and not args.check:
        print("[!] Hunter 账号可用 -c 查看额度，普通查询请使用 Web 即时预览。", file=sys.stderr)
        sys.exit(1)
    service = "Hunter" if hunter else "FOFA"
    print(f"[*] {service} 账号: {client.account_name}")
    status_ok = print_account_status(client)

    if args.check:
        if not status_ok:
            sys.exit(1)
        return

    if args.batch_file:
        handle_batch_mode(client, args)
    elif args.icon:
        handle_icon_mode(client, args, config_manager=config_manager)
    else:
        if not args.query:
            sys.stderr.write(parser.format_usage())
            sys.exit(1)
        handle_single_mode(client, args)


def normalize_batch_targets(lines) -> list[str]:
    """与批量文件相同：去掉首尾空白，丢弃空行和 # 注释。

    Web 提交的 targets 是字符串列表。整段文本按行拆开；非字符串条目忽略，
    避免把错误类型按字符展开进查询。
    """
    if isinstance(lines, str):
        lines = lines.splitlines()
    elif not isinstance(lines, (list, tuple)):
        return []
    targets = []
    for line in lines:
        if not isinstance(line, str):
            continue
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        targets.append(line)
    return targets


def expand_placeholder_query(
    base_query: str, targets: list[str], placeholder: str
) -> list[str]:
    return [base_query.replace(placeholder, target) for target in targets]


def load_batch_targets(file_path: Path) -> list[str]:
    if not file_path.exists():
        raise FileNotFoundError(f"批量目标文件不存在: {file_path}")

    targets = normalize_batch_targets(
        file_path.read_text(encoding="utf-8").splitlines()
    )
    if not targets:
        raise ValueError("批量目标文件中没有有效的目标值")

    return targets


def run_batch_search(
    client: FofaClient, queries: list[str], args
) -> list[FofaResult]:
    """CLI 保留逐项目标报错后继续、返回原生结果列表的约定。"""
    plan = _cli_export_plan(args)
    batch = BatchResult()

    def start_target(index, query):
        print(f"\n{CYAN}[{index}/{len(queries)}] 查询:{RESET} {query}")
        return create_console_progress_callback() if plan.deep else None

    def finish_target(_index, outcome):
        if isinstance(outcome, QueryError):
            if not outcome.stops_batch:
                print(f"    {RED}!{RESET} {outcome.cli_message()}")
        else:
            print(f"    {GREEN}+{RESET} 获取 {len(outcome.results)} 条结果")

    _execute_batch(
        client, [query.strip() for query in queries], plan, batch,
        start_target=start_target, finish_target=finish_target, recoverable=Exception,
    )
    if batch.blocked:
        print(f"[!] {batch.blocked.message}", file=sys.stderr)
    return batch.results


def export_results(results, args):
    """导出结果"""
    output_path = Path(args.output)
    formats = [fmt for fmt in ("csv", "txt", "json") if getattr(args, fmt)]
    exporter = Exporter(results, fields=args.fields, dedup_field=args.dedup)
    for fmt in formats:
        suffix = "." + fmt
        # 只导出一种格式时保留用户已指定的扩展名大小写。
        if len(formats) == 1 and output_path.suffix.lower() == suffix:
            target = output_path
        elif len(formats) > 1 and not output_path.suffix:
            target = output_path.parent / f"{output_path.name}{suffix}"
        else:
            target = output_path.with_suffix(suffix)
        path = unique_path(target)
        count = exporter.write(fmt, path)
        print(f"[+] 已导出 {fmt.upper()}: {path} ({count} 条)")


if __name__ == "__main__":
    main()
