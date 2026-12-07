#!/usr/bin/env python3
"""
FOFA 查询工具 - 单文件
"""

from __future__ import annotations

import argparse
import base64
import csv
import errno
import hashlib
import hmac
import html
import http.client
import http.cookies
import http.server
import ipaddress
import json
import os
import re
import secrets
import socket
import ssl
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
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from types import MappingProxyType
from typing import Callable, Mapping, Optional
from urllib.parse import parse_qs, quote, unquote_to_bytes, urlencode, urljoin, urlparse

# ============ Banner ============

APP_VERSION = "1.10.0"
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

INTERACTIVE_OUTPUT = sys.stdout.isatty()
WINDOWS_COLOR_TERMINAL = bool(
    os.environ.get("WT_SESSION")
    or os.environ.get("ANSICON")
    or os.environ.get("TERM_PROGRAM")
    or os.environ.get("FORCE_COLOR")
    or os.environ.get("ConEmuANSI") == "ON"
)
COLOR_ENABLED = (
    not os.environ.get("NO_COLOR")
    and (os.environ.get("FORCE_COLOR") or (INTERACTIVE_OUTPUT and (os.name != "nt" or WINDOWS_COLOR_TERMINAL)))
)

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
HUNTER_DEFAULT_FIELD_LIST = ["url", "ip", "port", "protocol", "domain", "web_title", "status_code", "updated_at"]
HUNTER_PREVIEW_MAX_SIZE = 100

WEB_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>FOFATOTO</title>
<style>
:root{--primary:#1a365d;--primary-dark:#0f2440;--primary-light:#2c5282;--accent:#3182ce;--accent-hover:#2b6cb0;--accent-border:rgba(49,130,206,0.3);--bg:#e6e9ee;--card-bg:#fff;--text:#1a202c;--text-secondary:#64748b;--border:#d0d5dd;--table-header:#f1f5f9;--table-stripe:#f4f7fb;--success:#16a34a;--danger:#dc2626;--warning:#d97706;--chip-bg:#e8f0fe;--chip-border:#c5d9f0}
*{box-sizing:border-box;margin:0;padding:0}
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
.mode-tabs{display:flex;overflow-x:auto;overflow-y:hidden;border-bottom:2px solid var(--border);margin-bottom:16px;background:var(--card-bg);border-radius:2px 2px 0 0;scrollbar-width:thin}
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
.fp-field{font-size:11px;font-family:"SF Mono","Fira Code",Consolas,Monaco,monospace;padding:3px 8px;border:1px solid var(--border);border-radius:2px;background:var(--card-bg);color:var(--text);cursor:pointer;transition:all 0.15s ease;line-height:1.4}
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
.stats-bar{display:flex;align-items:center;justify-content:space-between;gap:16px;padding:10px 16px;background:var(--table-header);border:1px solid var(--border);border-radius:2px;margin-bottom:12px;font-size:12px;color:var(--text-secondary)}
.stats-metrics{display:flex;gap:28px;align-items:center;flex-wrap:wrap}
.stats-actions{display:flex;gap:6px;align-items:center;flex-wrap:wrap}
.preview-status{font-size:11px;font-weight:600;color:var(--success);white-space:nowrap}
.stat-item{display:inline-flex;align-items:center;gap:6px}
.stat-dot{display:inline-block;width:7px;height:7px;border-radius:50%;flex-shrink:0}
.stat-value{font-weight:700;color:var(--text)}
.mini-btn{padding:4px 8px;font-size:11px}
.mini-btn,.select-field select{font-weight:600;border:1px solid var(--border);border-radius:2px;background:var(--card-bg);color:var(--text-secondary);cursor:pointer;transition:all 0.15s ease}
.mini-btn:hover,.select-field select:hover{border-color:var(--accent);color:var(--accent);background:#eff6ff}
.mini-btn.pick-active{border-color:var(--warning);color:var(--warning);background:#fffbeb}
#resultsTable.picking td{cursor:crosshair}
#resultsTable.picking td:hover{background:#fffbeb;outline:1px solid var(--warning);box-shadow:inset 0 0 0 1px var(--warning)}
.settings-wrap{position:relative;display:flex}
.settings-popup{display:none;position:absolute;top:100%;left:0;margin-top:4px;background:var(--card-bg);border:1px solid var(--border);border-radius:2px;padding:10px 12px;z-index:100;box-shadow:0 4px 12px rgba(0,0,0,0.08);min-width:180px;max-width:calc(100vw - 48px)}
.settings-popup.show{display:block}
.settings-popup label{display:flex;align-items:center;gap:6px;padding:4px 0;font-size:12px;cursor:pointer;white-space:nowrap}
.cache-settings{border-top:1px solid var(--border);margin-top:6px;padding-top:6px;min-width:200px}
.cache-summary,.cache-hint,.cache-note{font-size:11px;color:var(--text-secondary);line-height:1.6}
.cache-hint{margin:4px 0 6px;white-space:normal}
.cache-status{display:inline-flex;align-items:center;gap:8px;flex-wrap:wrap}
.exc-chips{display:inline-flex;gap:4px;flex-wrap:wrap;align-items:center}
.exc-chip{display:inline-flex;align-items:center;gap:3px;padding:2px 6px;font-size:11px;background:#fef2f2;border:1px solid #fecaca;color:#991b1b;border-radius:2px;white-space:nowrap}
.exc-chip .exc-x{cursor:pointer;font-weight:700;color:#dc2626;opacity:.7}
.exc-chip .exc-x:hover{opacity:1}
.server-status{font-weight:700}
.server-status.ok{color:var(--success)}
.server-status.fail{color:var(--danger)}
#resultsArea>.card{margin-bottom:0}
.table-container{background:var(--card-bg);border:1px solid var(--border);border-radius:2px;overflow:auto;overscroll-behavior:contain;max-height:calc(100dvh - 340px);min-height:160px}
table{width:100%;min-width:760px;border-collapse:collapse;font-size:12px}
thead{position:sticky;top:0;z-index:1}
th{background:var(--table-header);padding:7px 12px;text-align:left;font-weight:600;font-size:11px;line-height:18px;color:var(--text-secondary);text-transform:uppercase;letter-spacing:.5px;border-bottom:2px solid var(--border);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;cursor:pointer;user-select:none;transition:all 0.15s ease}
th:hover{color:var(--text)}
th.sorted{color:var(--accent)}
td{padding:7px 12px;border-bottom:1px solid var(--border);max-width:320px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:11.5px;line-height:18px}
tr.vs-stripe{background:var(--table-stripe)}
tr:hover{background:#e8f0fe}
#resultsTable.scrolling tr:hover{background:transparent}
#resultsTable.scrolling tr.vs-stripe:hover{background:var(--table-stripe)}
td a{color:var(--accent);text-decoration:none;transition:all 0.15s ease}
td a:hover{text-decoration:underline}
td.mono{font-family:"SF Mono","Fira Code",Consolas,Monaco,monospace;font-size:11px}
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
.query-loading{padding:10px 14px;border-radius:2px;font-size:12px;margin-bottom:12px;background:#eff6ff;border:1px solid #bfdbfe;color:var(--primary-light)}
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
.stats-metrics{gap:10px 16px}
.stats-actions{justify-content:flex-start}
.preview-status{width:100%}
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
.table-container{min-height:120px}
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
<button type="button" class="mini-btn" onclick="reloadAccountConfig(false,true)">重新读取账号配置</button>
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
<button type="button" class="mini-btn" onclick="reloadAccountConfig(false,true)">重新读取配置</button>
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
<option value="fofa">FOFA</option><option value="hunter">Hunter</option>
</select></span></label>
<label class="option-control" data-fofa-preview>数量<span class="select-field">
<select id="instantSize">
<button type="button"><selectedcontent></selectedcontent></button>
<option value="10">10</option><option value="20">20</option><option value="50">50</option><option value="100" selected>100</option><option value="200">200</option><option value="500">500</option><option value="1000">1000</option><option value="2000">2000</option><option value="5000">5000</option><option value="10000">10000</option>
</select></span></label>
<label class="option-control" id="hunterPreviewSize" hidden>数量<span class="select-field">
<select id="instantHunterSize">
<button type="button"><selectedcontent></selectedcontent></button>
<option value="10">10</option><option value="50">50</option><option value="100" selected>100</option>
</select></span></label>
</div>
<div class="instant-actions">
<button class="mini-btn" data-fofa-preview onclick="openIconModal()">Icon 提取</button>
<div class="settings-wrap"><button class="mini-btn" onclick="toggleSettings(event)">设置</button><div class="settings-popup" id="settingsPopup"><label><input type="checkbox" id="fitToWindow" checked onchange="toggleFitToWindow(this)"> 适应窗口宽度</label><label data-fofa-preview><input type="checkbox" id="instantFull"> 全部数据</label><label data-fofa-preview><input type="checkbox" id="instantAutoQuery"> 选取查询后自动搜索</label><label><input type="checkbox" id="showHistory" checked onchange="toggleShowHistory(this)"> 显示历史记录</label><div class="cache-settings"><label><input type="checkbox" id="previewCacheEnabled" checked onchange="togglePreviewCache(this)"> 缓存预览结果</label><div class="cache-summary" id="previewCacheSummary">正在读取缓存...</div><div class="cache-summary" id="previewCacheStats">缓存命中 0 次，命中率 0%</div><div class="cache-hint">24 小时过期；单条最多 5 MiB，总计最多 50 MiB。深度、批量导出不缓存。</div><button type="button" class="mini-btn" onclick="clearPreviewCache()">清空查询缓存</button></div>
<button type="button" class="mini-btn" onclick="reloadAccountConfig(false,true)">重新读取账号配置</button>
<button type="button" class="mini-btn" id="logoutBtn" style="display:none;margin-top:6px" onclick="logoutWebAuth()">退出登录</button></div></div>
</div>
<span class="cache-status" hidden><span class="cache-note" id="previewCacheSource"></span><button class="mini-btn" id="refreshPreviewBtn" style="display:none" onclick="executeSearch(true)" title="跳过缓存，重新查询会使用当前账号的额度">重新查询</button></span>
<span class="exc-chips" id="exclusionChips"></span>
</div>
<div class="options-row" id="exportOptions" style="display:none">
<label class="option-control">覆盖率<input type="number" id="exportFill" value="0.8" min="0.1" max="1.0" step="0.1"></label>
<label class="option-control">上限<input class="option-limit" type="number" id="exportMaxSize" value="0" min="0" placeholder="0=不限制"></label>
<label class="option-control"><input type="checkbox" id="exportFull">全部数据</label>
</div>
<div id="batchOptions" style="display:none">
<div class="options-row">
<label class="option-control">占位符<input type="text" id="batchPlaceholder" value="{}"></label>
<label class="option-control">覆盖率<input type="number" id="batchFill" value="0.8" min="0.1" max="1.0" step="0.1"></label>
<label class="option-control">每目标上限<input class="option-limit" type="number" id="batchMaxSize" value="0" min="0" placeholder="0=不限制"></label>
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
<div class="table-container" style="border:none"><div class="empty-state" id="emptyState" style="display:none"></div><table id="resultsTable"><thead></thead><tbody></tbody></table></div>
</div>
</div>
<div class="query-loading" id="queryLoading" role="status" aria-live="polite" hidden></div>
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
<h3>提取 Icon Hash</h3>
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
  fofa:{categories:fieldCategories,fields:selectedFields,draft:""},
  hunter:{categories:__HUNTER_FIELD_CATEGORIES_JSON__,fields:__HUNTER_DEFAULT_FIELDS_JSON__,draft:""}
};
var instantProvider="fofa",searchFormProvider="fofa";
var currentMode="instant",currentResults=[],currentTotal=0,currentColumns=[],currentView=[],rowHeight=0,OVERSCAN=10,previewRendered=false,exportTaskId=null,exportPollTimer=null,sortColumn=null,sortAsc=true,historyActiveIndex=-1,historyVisibleItems=[],vsLastWindow=null;
var instantSearchRequestId=0;
var ACCOUNT_CONFIG_INTERVAL=5000,ACCOUNT_REFRESH_INTERVAL=180000;
var accountRefreshTimer=null,accountConfig=null,legacyAccountId="";
var accountSelections={fofa:makeAccountSelection("fofa","FOFA"),hunter:makeAccountSelection("hunter","Hunter")};
var fofaAccount=accountSelections.fofa,hunterAccount=accountSelections.hunter;
var accountPopupProvider="fofa",accountPopupShowsDetails=false;
var accountProfileNames=new Map(),accountProfileRetryAt=new Map(),accountProfileLoading=false;
var PREVIEW_CACHE_TTL=24*60*60*1000,PREVIEW_CACHE_MAX_BYTES=50*1024*1024,PREVIEW_CACHE_ENTRY_BYTES=5*1024*1024,PREVIEW_CACHE_MAX_ENTRIES=50;
var previewCacheDbPromise=null,previewCacheEnabled=true,previewCacheGeneration=0;
var previewCacheStats={hits:0,lookups:0};
function loadPreviewCacheStats(){try{var stats=JSON.parse(localStorage.getItem("fofa_preview_cache_stats")||"null");if(stats)previewCacheStats={hits:Number(stats.hits)||0,lookups:Number(stats.lookups)||0}}catch(e){}}
function savePreviewCacheStats(){try{localStorage.setItem("fofa_preview_cache_stats",JSON.stringify(previewCacheStats))}catch(e){}}
function previewCacheHitRate(){return (previewCacheStats.lookups?Math.round(previewCacheStats.hits*1000/previewCacheStats.lookups)/10:0)+"%"}
function updatePreviewCacheStats(){var el=document.getElementById("previewCacheStats");if(el)el.textContent="缓存命中 "+previewCacheStats.hits+" 次，命中率 "+previewCacheHitRate()}
function notePreviewCacheLookup(hit){loadPreviewCacheStats();previewCacheStats.lookups++;if(hit)previewCacheStats.hits++;savePreviewCacheStats();updatePreviewCacheStats()}
function openPreviewCache(){
  if(typeof indexedDB==="undefined")return Promise.resolve(null);
  if(!previewCacheDbPromise)previewCacheDbPromise=new Promise(function(resolve){
    var request;try{request=indexedDB.open("fofatoto_preview_cache",1)}catch(e){resolve(null);return}
    request.onupgradeneeded=function(){var store=request.result.createObjectStore("queries",{keyPath:"key"});store.createIndex("by_lru",["last_used","bytes","expires_at"])};
    request.onsuccess=function(){var db=request.result;db.onversionchange=function(){db.close();previewCacheDbPromise=null};resolve(db)};
    request.onerror=function(){resolve(null)};
  });
  return previewCacheDbPromise;
}
function previewCacheTransaction(mode,action){
  return openPreviewCache().then(function(db){
    if(!db)return null;
    return new Promise(function(resolve,reject){
      var tx=db.transaction("queries",mode),result=null;
      tx.oncomplete=function(){resolve(result)};
      tx.onabort=tx.onerror=function(){reject(tx.error)};
      action(tx.objectStore("queries"),function(value){result=value});
    });
  }).catch(function(){return null});
}
function previewCacheKey(scope,params){return scope?JSON.stringify([1,scope,params.query,params.fields,params.size,params.full]):""}
function previewCachePlan(entries,now,incoming){
  var remove=[],keep=[];
  entries.forEach(function(entry){if(entry.expires_at<=now||(incoming&&entry.key===incoming.key))remove.push(entry.key);else keep.push(entry)});
  if(incoming)keep.push({key:incoming.key,last_used:incoming.last_used,bytes:incoming.bytes,expires_at:incoming.expires_at});
  keep.sort(function(a,b){return a.last_used-b.last_used});
  var bytes=keep.reduce(function(sum,entry){return sum+entry.bytes},0);
  while(keep.length>PREVIEW_CACHE_MAX_ENTRIES||bytes>PREVIEW_CACHE_MAX_BYTES){var old=keep.shift();bytes-=old.bytes;remove.push(old.key)}
  return {remove:remove,count:keep.length,bytes:bytes,stored:!!incoming&&keep.some(function(entry){return entry.key===incoming.key})};
}
function prunePreviewCacheStore(store,incoming,finish){
  var entries=[],cursor=store.index("by_lru").openKeyCursor();
  cursor.onsuccess=function(){
    var item=cursor.result;
    if(item){entries.push({key:item.primaryKey,last_used:item.key[0],bytes:item.key[1],expires_at:item.key[2]});item.continue();return}
    var plan=previewCachePlan(entries,Date.now(),incoming);
    plan.remove.forEach(function(key){store.delete(key)});
    if(incoming&&plan.stored)store.put(incoming);
    finish(plan);
  };
}
function updatePreviewCacheSummary(stats){
  var el=document.getElementById("previewCacheSummary");
  if(el)el.textContent=stats?("缓存 "+stats.count+" 条 · 数据 "+(stats.bytes/1024/1024).toFixed(1)+" / 50 MiB"):"浏览器缓存不可用";
}
function cleanPreviewCache(){return previewCacheTransaction("readwrite",function(store,finish){prunePreviewCacheStore(store,null,finish)}).then(updatePreviewCacheSummary)}
function readPreviewCache(key){
  if(!previewCacheEnabled||!key)return Promise.resolve(null);
  return previewCacheTransaction("readwrite",function(store,finish){
    var request=store.get(key);
    request.onsuccess=function(){
      var entry=request.result;
      if(!entry)return;
      if(entry.expires_at<=Date.now()){store.delete(key);return}
      entry.last_used=Date.now();store.put(entry);finish(entry);
    };
  }).then(function(entry){if(!entry)return null;return entry.body.text().then(function(text){return {data:JSON.parse(text),created_at:entry.created_at}})}).catch(function(){return null});
}
function deletePreviewCacheEntry(key){return previewCacheTransaction("readwrite",function(store,finish){store.delete(key);finish(true)})}
function writePreviewCache(key,data,generation){
  if(!previewCacheEnabled||!key||generation!==previewCacheGeneration)return Promise.resolve("disabled");
  var body;try{body=new Blob([JSON.stringify(data)],{type:"application/json"})}catch(e){return Promise.resolve("unavailable")}
  var bytes=body.size+new Blob([key]).size;
  if(bytes>PREVIEW_CACHE_ENTRY_BYTES)return deletePreviewCacheEntry(key).then(function(){return "too_large"});
  var now=Date.now(),entry={key:key,body:body,bytes:bytes,created_at:now,last_used:now,expires_at:now+PREVIEW_CACHE_TTL};
  return previewCacheTransaction("readwrite",function(store,finish){
    if(!previewCacheEnabled||generation!==previewCacheGeneration){finish({skipped:true});return}
    prunePreviewCacheStore(store,entry,finish);
  }).then(function(stats){
    if(stats&&stats.skipped)return "disabled";
    updatePreviewCacheSummary(stats);
    return stats&&stats.stored?"stored":"unavailable";
  });
}
function setPreviewCacheSource(text,cacheHit){
  var el=document.getElementById("previewCacheSource"),btn=document.getElementById("refreshPreviewBtn");
  el.textContent=text||"";
  el.parentElement.hidden=!text;
  btn.style.display=cacheHit?"":"none";
  fitResultsHeight();
}
function togglePreviewCache(el){previewCacheEnabled=el.checked;previewCacheGeneration++;if(!previewCacheEnabled)setPreviewCacheSource("");try{localStorage.setItem("fofa_preview_cache_enabled",previewCacheEnabled?"1":"0")}catch(e){}}
function clearPreviewCache(){
  previewCacheGeneration++;
  return previewCacheTransaction("readwrite",function(store,finish){store.clear();finish({count:0,bytes:0})}).then(function(stats){
    if(stats)setPreviewCacheSource("");
    updatePreviewCacheSummary(stats);
  });
}
function initPreviewCache(){
  try{previewCacheEnabled=localStorage.getItem("fofa_preview_cache_enabled")!=="0"}catch(e){}
  var el=document.getElementById("previewCacheEnabled");if(el)el.checked=previewCacheEnabled;
  loadPreviewCacheStats();updatePreviewCacheStats();
  cleanPreviewCache();setInterval(cleanPreviewCache,60000);
}
function initFieldSelector(){renderChips();renderFieldPanel();var ctrl=document.getElementById("fieldControl");var trig=document.createElement("div");trig.className="field-trigger";trig.id="fieldTrigger";trig.textContent="+";trig.addEventListener("click",function(e){e.stopPropagation();toggleFieldPanel()});ctrl.appendChild(trig);document.getElementById("fpSearch").addEventListener("input",filterFields);var fieldRowDown=false;document.addEventListener("mousedown",function(e){fieldRowDown=!!(e.target.closest&&e.target.closest(".field-row"))},true);document.addEventListener("click",function(){var p=document.getElementById("fieldPanel");if(p.classList.contains("open")&&!fieldRowDown)p.classList.remove("open")});document.addEventListener("keydown",function(e){if(e.key==="Escape")document.getElementById("fieldPanel").classList.remove("open")})}
var dragField=null;
function clearChipDropClasses(){document.querySelectorAll("#fieldControl .chip").forEach(function(el){el.classList.remove("drop-before","drop-after")})}
function renderChips(){var c=document.getElementById("fieldControl");c.querySelectorAll(".chip").forEach(function(el){el.remove()});var trig=document.getElementById("fieldTrigger");selectedFields.forEach(function(f){var ch=document.createElement("span");ch.className="chip";ch.draggable=true;ch.dataset.field=f;ch.innerHTML='<span class="chip-label">'+escHtml(f)+'</span><span class="chip-remove">&times;</span>';ch.querySelector(".chip-remove").addEventListener("click",function(e){e.stopPropagation();removeField(f)});ch.addEventListener("dragstart",function(e){dragField=f;ch.classList.add("dragging");e.dataTransfer.effectAllowed="move";try{e.dataTransfer.setData("text/plain",f)}catch(_){}});ch.addEventListener("dragend",function(){dragField=null;ch.classList.remove("dragging");clearChipDropClasses()});ch.addEventListener("dragover",function(e){if(dragField===null||dragField===f)return;e.preventDefault();e.dataTransfer.dropEffect="move";var r=ch.getBoundingClientRect();clearChipDropClasses();ch.classList.add((e.clientX-r.left)<r.width/2?"drop-before":"drop-after")});ch.addEventListener("dragleave",function(){ch.classList.remove("drop-before","drop-after")});ch.addEventListener("drop",function(e){if(dragField===null||dragField===f)return;e.preventDefault();e.stopPropagation();var r=ch.getBoundingClientRect(),before=(e.clientX-r.left)<r.width/2;var from=selectedFields.indexOf(dragField);if(from<0)return;selectedFields.splice(from,1);var to=selectedFields.indexOf(f);if(!before)to++;selectedFields.splice(to,0,dragField);dragField=null;clearChipDropClasses();renderChips()});c.insertBefore(ch,trig)})}
function renderFieldPanel(){var body=document.getElementById("fpBody");body.innerHTML="";fieldCategories.forEach(function(cat){var div=document.createElement("div");div.className="fp-category";var hdr=document.createElement("div");hdr.className="fp-cat-name";hdr.textContent=cat.name;div.appendChild(hdr);var fd=document.createElement("div");fd.className="fp-cat-fields";cat.fields.forEach(function(f){var btn=document.createElement("button");btn.className="fp-field"+(selectedFields.indexOf(f)>-1?" selected":"");btn.dataset.field=f;btn.textContent=f;btn.addEventListener("click",function(){toggleField(f)});fd.appendChild(btn)});div.appendChild(fd);body.appendChild(div)})}
function toggleFieldPanel(){var p=document.getElementById("fieldPanel");p.classList.toggle("open");if(p.classList.contains("open")){document.getElementById("fpSearch").value="";filterFields();document.getElementById("fpSearch").focus()}}
function toggleField(f){var i=selectedFields.indexOf(f);if(i>-1)selectedFields.splice(i,1);else selectedFields.push(f);renderChips();renderFieldPanel()}
function removeField(f){var i=selectedFields.indexOf(f);if(i>-1){selectedFields.splice(i,1);renderChips();renderFieldPanel()}}
function filterFields(){var q=document.getElementById("fpSearch").value.trim().toLowerCase();var total=0;document.querySelectorAll("#fpBody .fp-category").forEach(function(cat){var v=0;cat.querySelectorAll(".fp-field").forEach(function(b){var m=!q||b.dataset.field.indexOf(q)>-1;b.classList.toggle("hidden",!m);if(m){v++;total++}});cat.style.display=v>0?"":"none"});var old=document.getElementById("fpEmpty");if(total===0&&q){if(!old){var el=document.createElement("div");el.id="fpEmpty";el.className="fp-empty";el.textContent="无匹配字段";document.getElementById("fpBody").appendChild(el)}}else if(old)old.remove()}
function getSelectedFields(){return selectedFields.join(",")}
document.addEventListener("DOMContentLoaded",function(){checkUpdate();initFieldSelector();initPreviewCache();setupAccountPicker();setupModeTabs();setupSearchShortcut();setupQueryDropTarget();var sh=document.getElementById("showHistory");if(sh)sh.checked=getShowHistory();updateLayout();startAccountRefresh();document.addEventListener("visibilitychange",onVisibilityChange);window.addEventListener("resize",function(){autoResizeQueryInput();updateLayout();renderVirtual()})});
function setupModeTabs(){document.querySelectorAll(".mode-tab").forEach(function(t){t.addEventListener("click",function(){switchMode(this.dataset.mode)})})}
function modeButtonText(){return currentMode==="instant"?"搜索":(currentMode==="export"?"导出":"批量查询")}
function refreshModeButton(){var btn=document.getElementById("searchBtn");btn.textContent=modeButtonText();btn.className="btn btn-primary"}
function searchAccount(){return currentMode==="instant"?accountSelections[instantProvider]:fofaAccount}
function syncSearchForm(){
  var provider=searchAccount().provider;
  if(provider===searchFormProvider)return;
  var input=document.getElementById("queryInput"),form=searchForms[provider],usingHunter=provider==="hunter";
  searchForms[searchFormProvider].draft=input.value;
  searchFormProvider=provider;
  input.value=form.draft;
  input.placeholder=usingHunter?'Hunter 查询语法，如 domain="example.com"':"FOFA 查询语法，如 domain=baidu.com";
  fieldCategories=form.categories;
  selectedFields=form.fields;
  document.querySelectorAll("[data-fofa-preview]").forEach(function(el){el.hidden=usingHunter});
  document.getElementById("hunterPreviewSize").hidden=!usingHunter;
  document.getElementById("fieldPanel").classList.remove("open");
  closeHistorySuggestions();
  renderChips();
  renderFieldPanel();
  autoResizeQueryInput();
}
function setInstantProvider(provider){
  if(provider===instantProvider)return;
  instantProvider=provider;
  document.getElementById("instantProvider").value=provider;
  instantSearchRequestId++;
  clearResults();
  if(currentMode==="instant")clearMessage();
  syncSearchForm();
}
function switchMode(mode){
  if(exportPollTimer&&currentMode!==mode){showMessage("error","已有导出任务正在运行，请先取消或等待完成");return}
  if(currentMode==="instant"&&mode!=="instant")instantSearchRequestId++;
  currentMode=mode;
  document.querySelectorAll(".mode-tab").forEach(function(t){t.classList.toggle("active",t.dataset.mode===mode)});
  document.getElementById("instantOptions").style.display=mode==="instant"?"":"none";
  document.getElementById("exportOptions").style.display=mode==="export"?"":"none";
  document.getElementById("batchOptions").style.display=mode==="batch"?"":"none";
  if(!document.getElementById("searchBtn").disabled)refreshModeButton();
  syncSearchForm();
  clearMessage();
}
function syncModeContent(){var results=document.getElementById("resultsArea"),panel=document.getElementById("exportPanel");if(results)results.style.display=currentMode==="instant"&&previewRendered?"block":"none";if(panel)panel.style.display=(currentMode==="export"||currentMode==="batch")&&panel.classList.contains("show")?"":"none"}
function autoResizeQueryInput(){var el=document.getElementById("queryInput");if(!el)return;el.style.height="auto";var h=el.scrollHeight;var maxH=el===document.activeElement?Math.floor(window.innerHeight-160):200;el.style.height=Math.max(34,Math.min(h,maxH))+"px";var dd=document.getElementById("historyDropdown");if(dd&&dd.classList.contains("show")){dd.style.top=el.getBoundingClientRect().height+4+"px";fitHistoryDropdown()}updateLayout()}
function setupSearchShortcut(){var input=document.getElementById("queryInput");input.addEventListener("focus",function(){renderHistorySuggestions(true);autoResizeQueryInput()});input.addEventListener("input",function(){renderHistorySuggestions(false);autoResizeQueryInput()});input.addEventListener("blur",function(){input.style.height="calc(1.5em + 18px)";var dd=document.getElementById("historyDropdown");if(dd)dd.style.top="";updateLayout()});input.addEventListener("keydown",function(e){var dd=document.getElementById("historyDropdown"),open=dd&&dd.classList.contains("show");if(e.key==="ArrowDown"){e.preventDefault();if(!open)renderHistorySuggestions(true);moveHistorySelection(1)}else if(e.key==="ArrowUp"){e.preventDefault();if(!open)renderHistorySuggestions(true);moveHistorySelection(-1)}else if(e.key==="Escape"){closeHistorySuggestions()}else if(e.key==="Enter"&&!e.shiftKey){e.preventDefault();if(open&&historyActiveIndex>-1&&pickActiveHistory()){return}closeHistorySuggestions();executeSearch()}})}
function dropFieldToQuery(fieldName){var input=document.getElementById("queryInput"),base=input.value.replace(/\s+$/,""),frag=fieldName+'=""',pos;if(!base){input.value=frag;pos=frag.length-1}else if(/(&&|\|\|)\s*$/.test(base)){input.value=base+" "+frag;pos=input.value.length-1}else{input.value=base+" || "+frag;pos=input.value.length-1}input.focus();closeHistorySuggestions();input.setSelectionRange(pos,pos);autoResizeQueryInput()}
function setupQueryDropTarget(){
  var input=document.getElementById("queryInput");
  input.addEventListener("dragover",function(e){
    if(dragField===null)return;
    e.preventDefault();
    if(searchFormProvider==="fofa"){
      e.dataTransfer.dropEffect="move";
      input.classList.add("drop-target");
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
    clearChipDropClasses();
    if(searchFormProvider==="fofa")dropFieldToQuery(field);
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
  var labels=accounts.map(function(account){return accountProfileNames.get(account.id)||account.name});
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
  var content=select.querySelector("selectedcontent"),text=select.selectedOptions[0]?.textContent||"";
  if(content&&content.textContent!==text)content.textContent=text;
  if(state===fofaAccount){
    var label=document.getElementById("accountName");
    label.textContent=displayName||"选择账号";
    label.title=displayName;
  }
}
function rememberAccountUsername(d){
  var username=typeof d.username==="string"?accountValueText(d.username):"—";
  if(username==="-")username="—";
  if((d.account_use_profile_name||d.provider==="hunter")&&d.server_ok===true){
    accountProfileNames.set(d.account_id,username==="—"?"":username);
    accountProfileRetryAt.delete(d.account_id);
  }
  return username;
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
    facts.push([state===fofaAccount?"接口用户名":"账号名称",username,true]);
  }
  facts.push(["服务地址",d.service_url,true],["服务器",d.server_ok?"正常":"异常",false,d.server_ok?"ok":"fail"]);
  if(state!==fofaAccount){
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
async function loadAccountProfileNames(){
  if(accountProfileLoading||document.hidden||!accountConfig)return;
  accountProfileLoading=true;
  try{
    for(var account of accountConfig.accounts){
      if(document.hidden||!accountConfig)break;
      var id=account.id,state=accountSelections[account.provider];
      if(!account.use_profile_name&&(state===fofaAccount||!document.getElementById("accountPicker").open))continue;
      if(accountProfileNames.has(id)||(id===state.id&&accountInfoVisible(state)))continue;
      if(Date.now()<(accountProfileRetryAt.get(id)||0))continue;
      accountProfileRetryAt.set(id,Date.now()+ACCOUNT_REFRESH_INTERVAL);
      try{
        var result=await(await fetch(accountUrl("/api/info",id))).json(),d=result.data;
        if(!result.success||!d||d.account_id!==id||accountProfileNames.has(id))continue;
        if(!state.accounts.some(function(a){return a.id===id}))continue;
        if(d.server_ok===true){
          rememberAccountUsername(d);
          renderAccountOptions(state);
          updateLayout();
        }else if(d.pending_refresh){
          accountProfileRetryAt.set(id,Date.now()+ACCOUNT_CONFIG_INTERVAL);
        }
      }catch(e){}
    }
  }finally{accountProfileLoading=false}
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
function dualAccountSelected(){return !!(fofaAccount.scope&&hunterAccount.scope)}
function renderAccountHeader(){
  var status=document.getElementById("accountStatus");
  status.hidden=!fofaAccount.accounts.length&&hunterAccount.accounts.length>0;
  if(!fofaAccount.scope){
    var message=accountConfig.accounts.length?missingAccountMessage(fofaAccount):"没有可用账号";
    if(status.textContent!==message)status.textContent=message;
    return;
  }
  var info=fofaAccount.info,dual=dualAccountSelected();
  var html=info&&info.server_ok!==null?accountStatusHtml(info,dual):
    info?.error?"账户信息不可用":"加载账号信息...";
  if(dual){
    html+=' | <span>Hunter 权益积分: <strong>'+escHtml(accountAmountText(hunterAccount.info?.rest_equity_point))+'</strong></span>';
  }
  if(status.innerHTML!==html)status.innerHTML=html;
}
function makeAccountSelection(provider,label){
  return {provider:provider,label:label,id:"",scope:"",accounts:[],storageKey:"fofatoto_web_account_id_"+provider,
    view:null,info:null,infoRequestId:0,lastRefresh:0,repoll:null};
}
function accountUrl(path,id=fofaAccount.id){return id?path+(path.includes("?")?"&":"?")+"account_id="+encodeURIComponent(id):path}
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
function missingAccountMessage(state){
  return state.accounts.length?"所选 "+state.label+" 账号不可用，请重新选择":"请先配置 "+state.label+" 账号";
}
function refreshAccountSelection(state){
  var account=state.accounts.find(function(entry){return entry.id===state.id});
  var scope=account?account.cache_scope:"";
  if(scope!==state.scope){
    state.scope=scope;
    resetAccountProfile(state);
    if(state.provider===instantProvider){
      clearResults();
      if(currentMode==="instant"&&document.getElementById("queryLoading").hidden)clearMessage();
    }
  }
  renderAccountOptions(state);
}
function accountInfoVisible(state){
  return state===fofaAccount||dualAccountSelected()||document.getElementById("accountPicker").open;
}
function refreshAccountInfo(state){
  if(state.scope&&accountInfoVisible(state)&&Date.now()-state.lastRefresh>=ACCOUNT_REFRESH_INTERVAL){
    if(!state.lastRefresh){
      showAccountDetailMessage(state,"加载账号信息...");
    }
    return loadAccountInfo(state);
  }
}
function syncAccountConfig(d){
  if(!d||!Array.isArray(d.accounts)||!Number.isSafeInteger(d.config_revision))return;
  // 各接口返回的是同一配置快照中的账号列表。只接受更新的快照，保留各服务的选择。
  if(accountConfig&&d.config_revision<=accountConfig.config_revision)return;
  var firstConfig=!accountConfig;
  accountConfig=d;
  for(var state of Object.values(accountSelections)){
    state.accounts=d.accounts.filter(function(account){return account.provider===state.provider});
    if(!state.id&&state.accounts.length){
      var initial=state.accounts.find(function(account){return account.id===legacyAccountId})
        ||state.accounts.find(function(account){return account.id===d.default_account_id})||state.accounts[0];
      rememberAccount(state,initial.id);
    }
    refreshAccountSelection(state);
  }
  if(firstConfig&&!fofaAccount.accounts.length&&hunterAccount.accounts.length)setInstantProvider("hunter");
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
}
function chooseAccount(state,id){
  if(id!==state.id&&state.accounts.some(function(account){return account.id===id})){
    rememberAccount(state,id);
    state.scope="";
    if(state.provider===instantProvider){
      instantSearchRequestId++;
      if(currentMode==="instant")clearMessage();
    }
    refreshAccountSelection(state);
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
}
async function reloadAccountConfig(silent,force=false){
  try{await readAccountConfig(force)}catch(e){if(!silent)showMessage("error",e.message)}
}
async function loadAccountInfo(state=fofaAccount){
  if(!state.id||!state.scope)return;
  clearTimeout(state.repoll);state.repoll=null;
  if(!accountInfoVisible(state)){state.lastRefresh=0;return}
  var id=state.id,requestId=++state.infoRequestId;
  var error=state.view.error;
  state.lastRefresh=Date.now();
  try{
    var data=await(await fetch(accountUrl("/api/info",id))).json();
    if(data.success)syncAccountConfig(data.data);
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
function startAccountRefresh(){if(accountRefreshTimer||document.hidden)return;accountRefreshTimer=setInterval(function(){reloadAccountConfig(true)},ACCOUNT_CONFIG_INTERVAL)}
function stopAccountRefresh(){if(accountRefreshTimer){clearInterval(accountRefreshTimer);accountRefreshTimer=null}}
function onVisibilityChange(){if(document.hidden)stopAccountRefresh();else{reloadAccountConfig(true);startAccountRefresh()}}
function executeSearch(forceRefresh){
  var q=document.getElementById("queryInput").value.trim(),account=searchAccount();
  if(!q||document.getElementById("searchBtn").disabled)return;
  if(!account.id||(!account.scope&&currentMode!=="instant")){
    showMessage("error",accountConfig?missingAccountMessage(account):"正在读取账号配置，请稍候");
    reloadAccountConfig(true);return;
  }
  closeHistorySuggestions();addToHistory(q);
  if(currentMode==="instant")doInstantSearch(q,!!forceRefresh,account);
  else if(currentMode==="export")doDeepExport(q);
  else doBatchSearch(q);
}
function openIconModal(){var ov=document.getElementById("iconOverlay"),inp=document.getElementById("iconTargetInput");document.getElementById("iconModalError").style.display="none";inp.value="";inp.onkeydown=function(e){if(e.key==="Enter"){e.preventDefault();submitIconExtract()}else if(e.key==="Escape"){closeIconModal()}};ov.classList.add("show");setTimeout(function(){inp.focus()},50)}
function closeIconModal(){document.getElementById("iconOverlay").classList.remove("show")}
function iconModalError(msg){var el=document.getElementById("iconModalError");el.textContent=msg;el.style.display="block"}
function submitIconExtract(){var inp=document.getElementById("iconTargetInput"),target=inp.value.trim();if(!target){iconModalError("请输入网站地址");return}var btn=document.getElementById("iconExtractBtn"),oldText=btn.textContent;btn.disabled=true;btn.textContent="提取中...";fetch("/api/icon",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({target:target})}).then(function(r){return r.json()}).then(function(data){if(!data.success){iconModalError(formatApiError(data,"icon 提取失败"));return}var hash=(data.data||{}).icon_hash;if(!hash){iconModalError("服务器返回数据缺少 icon_hash，请重试");return}var q='icon_hash="'+hash+'"';if(searchFormProvider!=="fofa"){searchForms.fofa.draft=q;return}var qin=document.getElementById("queryInput");qin.value=q;autoResizeQueryInput();closeIconModal();qin.focus()}).catch(function(e){iconModalError("网络错误: "+e.message)}).finally(function(){btn.disabled=false;btn.textContent=oldText})}
function applyInstantResults(data){clearMessage();currentResults=data.data.results||[];currentColumns=data.data.columns||[];currentTotal=(data.data&&data.data.total)||0;var box=getScrollBox();if(box)box.scrollTop=0;renderResults(data.data)}
async function readAccountConfig(force=false){
  var result=await(await fetch(force?"/api/config?reload=1":"/api/config")).json();
  if(!result.success)throw new Error(formatApiError(result,"无法读取配置"));
  syncAccountConfig(result.data);
}
async function doInstantSearch(query,forceRefresh,account){
  var requestId=++instantSearchRequestId,generation=previewCacheGeneration;
  var id=account.id,usingFofa=account===fofaAccount;
  var sizeInput=document.getElementById(usingFofa?"instantSize":"instantHunterSize");
  var params={query:query,size:parseInt(sizeInput.value)||100,fields:getSelectedFields(),full:usingFofa&&document.getElementById("instantFull").checked};
  clearResults();showMessage("info","查询中...");
  try{
    await readAccountConfig();
    if(requestId!==instantSearchRequestId)return;
    if(!account.scope){showMessage("error",missingAccountMessage(account));return}
    var scope=account.scope;
    if(previewCacheEnabled){
      var key=previewCacheKey(scope,params);
      if(forceRefresh)await deletePreviewCacheEntry(key);
      else{
        var cached=await readPreviewCache(key);
        if(requestId!==instantSearchRequestId)return;
        if(cached&&previewCacheEnabled&&generation===previewCacheGeneration){
          await readAccountConfig();
          if(requestId!==instantSearchRequestId)return;
          if(!account.scope){showMessage("error",missingAccountMessage(account));return}
          if(account.scope!==scope){showMessage("error","账号配置已更新，请重新查询");return}
        }
        if(previewCacheEnabled&&generation===previewCacheGeneration){
          notePreviewCacheLookup(!!cached);
          if(cached){applyInstantResults({data:cached.data});setPreviewCacheSource("缓存已命中，命中率 "+previewCacheHitRate(),true);return}
        }
      }
    }
    if(requestId!==instantSearchRequestId)return;
    var data=await(await fetch(accountUrl("/api/search",id),{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(params)})).json();
    if(!data.success)syncAccountConfig(data.data);
    if(requestId!==instantSearchRequestId){
      if(data.success&&data.data.account_id===account.id&&data.data.cache_scope===account.scope)loadAccountInfo(account);
      return;
    }
    await readAccountConfig();
    if(requestId!==instantSearchRequestId)return;
    if(!account.scope){showMessage("error",missingAccountMessage(account));return}
    var responseScope=data.success?data.data.cache_scope:scope;
    if(account.scope!==responseScope||(data.success&&(data.data.account_id!==id||data.data.provider!==account.provider))){
      showMessage("error","账号配置已更新，请重新查询");return;
    }
    if(!data.success){
      showMessage("error",formatApiError(data,"搜索失败"));return;
    }
    loadAccountInfo(account);
    var saved=writePreviewCache(previewCacheKey(responseScope,params),data.data,generation);
    applyInstantResults(data);setPreviewCacheSource("实时查询");
    saved.then(function(status){
      if(requestId===instantSearchRequestId&&previewRendered&&account.scope===responseScope){
        setPreviewCacheSource(status==="stored"?"实时查询 · 已缓存":status==="too_large"?"实时查询 · 结果超过 5 MiB，未缓存":status==="unavailable"?"实时查询 · 浏览器缓存不可用":"实时查询");
      }
    });
  }catch(e){if(requestId===instantSearchRequestId)showMessage("error","请求失败: "+e.message)}
}
function doDeepExport(query){var fill=parseFloat(document.getElementById("exportFill").value),maxSize=parseInt(document.getElementById("exportMaxSize").value)||0,fields=getSelectedFields(),full=document.getElementById("exportFull").checked;if(isNaN(fill))fill=0.8;if(fill<=0||fill>1){showMessage("error","覆盖率必须在 0 到 1 之间");return}if(maxSize<0){showMessage("error","上限不能小于 0");return}if(exportPollTimer){showMessage("error","已有导出任务正在运行，请先取消或等待完成");return}exportTaskId=null;clearMessage();showExportPanelStart(query,fill,maxSize,full);setSearchBusy(true,"导出中...");fetch(accountUrl("/api/export"),{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({query:query,fill_percent:fill,max_size:maxSize,fields:fields,full:full})}).then(function(r){return r.json()}).then(function(data){handleExportSubmission(data,"导出失败")}).catch(function(e){setSearchBusy(false);showExportPanelError("网络错误: "+e.message)})}
function doBatchSearch(baseQuery){var ph=document.getElementById("batchPlaceholder").value||"{}",targets=document.getElementById("batchTargets").value.trim(),fill=parseFloat(document.getElementById("batchFill").value)||0.8,maxSize=parseInt(document.getElementById("batchMaxSize").value)||0,fields=getSelectedFields();if(!targets){showMessage("error","请输入批量目标");return}if(baseQuery.indexOf(ph)===-1){showMessage("error","基础查询必须包含占位符: "+ph);return}if(maxSize<0){showMessage("error","每目标上限不能小于 0");return}if(exportPollTimer){showMessage("error","已有任务正在运行，请先取消或等待完成");return}var targetLines=targets.replace(/\r/g,"").split("\n").map(function(l){return l.trim()}).filter(function(l){return l&&l.charAt(0)!=="#"});if(!targetLines.length){showMessage("error","请输入批量目标");return}exportTaskId=null;clearMessage();showBatchPanelStart(baseQuery,targetLines.length,ph,fill,maxSize);setSearchBusy(true,"批量查询中...");fetch(accountUrl("/api/batch"),{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({base_query:baseQuery,targets:targetLines,placeholder:ph,fill_percent:fill,max_size:maxSize,fields:fields})}).then(function(r){return r.json()}).then(function(data){handleExportSubmission(data,"批量导出失败")}).catch(function(e){setSearchBusy(false);showExportPanelError("网络错误: "+e.message)})}
function handleExportSubmission(data,fallback){
  if(data.success){exportTaskId=data.task_id;pollProgress();return}
  if(data.data&&data.data.configured===false)reloadAccountConfig();
  setSearchBusy(false);showExportPanelError(formatApiError(data,fallback));
}
function exportMetaItem(label,value){return '<div class="export-meta-item"><span class="export-meta-label">'+escHtml(label)+'</span><span class="export-meta-value">'+escHtml(value)+'</span></div>'}
function exportTarget(d){return d.target_count||d.total_estimated||0}
function exportPanelTitle(kind){var name=document.getElementById("accountName").textContent;return (kind==="batch"?"批量查询":"深度导出")+(name?" · "+name:"")}
function showExportPanelStart(query,fill,maxSize,full){document.getElementById("exportPanel").classList.add("show");document.getElementById("exportPanelTitle").textContent=exportPanelTitle("export");document.getElementById("exportPanelState").textContent="启动中";document.getElementById("exportPanelFill").style.width="0%";document.getElementById("exportPanelMessage").textContent="正在创建导出任务，完成后可下载 CSV / JSON / TXT。";document.getElementById("exportPanelMeta").innerHTML=exportMetaItem("查询",query)+exportMetaItem("覆盖率",Math.round(fill*100)+"%")+exportMetaItem("上限",maxSize>0?maxSize.toLocaleString():"不限制")+exportMetaItem("数据范围",full?"全部数据":"基础字段");document.getElementById("exportPanelActions").innerHTML='<button class="btn btn-secondary" onclick="cancelExport()">取消</button>';updateLayout()}
function showBatchPanelStart(baseQuery,targetCount,placeholder,fill,maxSize){document.getElementById("exportPanel").classList.add("show");document.getElementById("exportPanelTitle").textContent=exportPanelTitle("batch");document.getElementById("exportPanelState").textContent="启动中";document.getElementById("exportPanelFill").style.width="0%";document.getElementById("exportPanelMessage").textContent="正在创建批量查询任务，完成后可下载 CSV / JSON / TXT。";document.getElementById("exportPanelMeta").innerHTML=exportMetaItem("基础查询",baseQuery)+exportMetaItem("占位符",placeholder)+exportMetaItem("目标数",targetCount.toLocaleString())+exportMetaItem("覆盖率",Math.round(fill*100)+"%")+exportMetaItem("每目标上限",maxSize>0?maxSize.toLocaleString():"不限制");document.getElementById("exportPanelActions").innerHTML='<button class="btn btn-secondary" onclick="cancelExport()">取消</button>';updateLayout()}
function showExportPanelError(message){document.getElementById("exportPanel").classList.add("show");document.getElementById("exportPanelState").textContent="失败";document.getElementById("exportPanelMessage").innerHTML='<span style="color:#dc2626">'+escHtml(message)+"</span>";document.getElementById("exportPanelActions").innerHTML='<button class="btn btn-secondary" onclick="hideExportPanel()">关闭</button>';updateLayout()}
function updateExportPanel(d,pct){var target=exportTarget(d),fetched=d.fetched||0,elapsed=d.elapsed_seconds?d.elapsed_seconds+" 秒":"刚开始";document.getElementById("exportPanel").classList.add("show");document.getElementById("exportPanelFill").style.width=pct+"%";document.getElementById("exportPanelState").textContent=d.status==="done"?(d.partial?"部分完成":"完成"):(d.status==="error"?"失败":pct+"%");document.getElementById("exportPanelMessage").textContent=d.status==="done"?(d.partial?("部分导出完成，已保留 "+fetched.toLocaleString()+" 条可用结果。"):"导出文件已生成，可选择格式下载。"):(d.message||(d.kind==="batch"?"正在批量查询...":"正在按时间游标分批拉取 FOFA 数据..."));document.getElementById("exportPanelMeta").innerHTML=d.kind==="batch"?exportMetaItem("目标",(d.current_target||0)+" / "+(d.total_targets||0))+exportMetaItem("当前",(d.current_fetched||0).toLocaleString()+" / ~"+(d.current_target_count||d.current_total_estimated||0).toLocaleString())+exportMetaItem("累计",(d.fetched||0).toLocaleString())+exportMetaItem("失败",(d.failed_count||0).toLocaleString())+exportMetaItem("耗时",elapsed):exportMetaItem("已获取",fetched.toLocaleString())+exportMetaItem("目标",target?("~"+target.toLocaleString()):"估算中")+exportMetaItem("总匹配",((d.total_estimated||0).toLocaleString()))+exportMetaItem("独立 IP",((d.unique_ips||0).toLocaleString()))+exportMetaItem("配额",((d.total_quota_used||0).toLocaleString()))+exportMetaItem("耗时",elapsed);if(d.status==="done"){document.getElementById("exportPanelActions").innerHTML='<button class="btn btn-primary" onclick="downloadExport(\'csv\')">下载 CSV</button><button class="btn btn-secondary" onclick="downloadExport(\'json\')">下载 JSON</button><button class="btn btn-secondary" onclick="downloadExport(\'txt\')">下载 TXT</button><button class="btn btn-secondary" onclick="hideExportPanel()">收起</button>'}else if(d.status==="error"){document.getElementById("exportPanelActions").innerHTML='<button class="btn btn-secondary" onclick="hideExportPanel()">关闭</button>';document.getElementById("exportPanelMessage").innerHTML='<span style="color:#dc2626">'+escHtml(d.error||"未知错误")+"</span>"}else{document.getElementById("exportPanelActions").innerHTML='<button class="btn btn-secondary" onclick="cancelExport()">取消</button>'}updateLayout()}
function hideExportPanel(){document.getElementById("exportPanel").classList.remove("show");updateLayout()}
function setSearchBusy(busy,label){var btn=document.getElementById("searchBtn");btn.disabled=!!busy;if(busy)btn.textContent=label||"处理中...";else refreshModeButton()}
function pollProgress(){if(!exportTaskId)return;if(exportPollTimer)clearInterval(exportPollTimer);exportPollTimer=setInterval(function(){fetch("/api/progress?task_id="+exportTaskId).then(function(r){return r.json()}).then(function(data){if(!data.success){clearInterval(exportPollTimer);exportPollTimer=null;setSearchBusy(false);showExportPanelError(formatApiError(data,"任务状态不可用"));return}var d=data.data,pct=(Math.max(0,Math.min(d.progress||0,1))*100).toFixed(1);updateExportPanel(d,pct);if(d.status==="done"||d.status==="error"){clearInterval(exportPollTimer);exportPollTimer=null;setSearchBusy(false);loadAccountInfo()}}).catch(function(e){clearInterval(exportPollTimer);exportPollTimer=null;setSearchBusy(false);showExportPanelError("网络错误: "+e.message)})},800)}
function cancelExport(){if(exportTaskId)document.getElementById("cancelOverlay").classList.add("show")}
function confirmCancel(save){if(!exportTaskId)return;document.getElementById("cancelOverlay").classList.remove("show");var discard=save?"0":"1";document.getElementById("exportPanelState").textContent="取消中";document.getElementById("exportPanelActions").innerHTML="";document.getElementById("exportPanelMessage").textContent="取消请求已发送，正在等待当前请求结束...";fetch("/api/progress/cancel?task_id="+exportTaskId+"&discard="+discard,{method:"POST"})}
function hideCancelConfirm(){document.getElementById("cancelOverlay").classList.remove("show")}
function downloadExport(format){if(!exportTaskId)return;fetch("/api/export/download?task_id="+exportTaskId+"&format="+format).then(function(r){if(!r.ok)return r.json().then(function(j){throw new Error(j.error||("HTTP "+r.status))});var cd=r.headers.get("Content-Disposition")||"",m=cd.match(/filename="([^"]*)"/),name=m&&m[1]?m[1]:("fofa_export."+format);return r.blob().then(function(b){var u=URL.createObjectURL(b),a=document.createElement("a");a.href=u;a.download=name;document.body.appendChild(a);a.click();a.remove();setTimeout(function(){URL.revokeObjectURL(u)},1000)})}).catch(function(e){showMessage("error","下载失败: "+e.message)})}
function renderResults(data){var area=document.getElementById("resultsArea"),rows=data.results||[],table=document.getElementById("resultsTable"),empty=document.getElementById("emptyState");previewRendered=true;syncModeContent();var pickBtns='<button class="mini-btn" id="pickFilterBtn" onclick="enterPickMode(\'filter\')">不看</button>';
  if(instantProvider==="fofa")pickBtns+='<button class="mini-btn" id="pickQueryBtn" onclick="enterPickMode(\'query\')">选取查询</button>';
  var actions=rows.length>0?'<div class="stats-actions"><span class="preview-status" id="previewStatus"></span>'+pickBtns+'<button class="mini-btn" onclick="exportPreview(&quot;csv&quot;)">导出 CSV</button><button class="mini-btn" onclick="exportPreview(&quot;json&quot;)">JSON</button><button class="mini-btn" onclick="exportPreview(&quot;txt&quot;)">TXT</button></div>':(excludedFilters.length?'<div class="stats-actions"><span class="preview-status" id="previewStatus"></span></div>':"");document.getElementById("statsBar").innerHTML='<div class="stats-metrics"><span class="stat-item"><span class="stat-dot" style="background:var(--accent)"></span>总计: <span class="stat-value">'+(data.total||0).toLocaleString()+'</span></span><span class="stat-item"><span class="stat-dot" style="background:var(--success)"></span>独立IP: <span class="stat-value">'+(data.unique_ips||0).toLocaleString()+'</span></span><span class="stat-item"><span class="stat-dot" style="background:var(--warning)"></span>结果: <span class="stat-value">'+rows.length.toLocaleString()+'</span></span></div>'+actions;var cols=data.columns||[];if(cols.length===0&&rows.length>0)cols=Object.keys(rows[0]);currentColumns=cols;if(rows.length===0){table.style.display="none";empty.style.display="block";empty.textContent=excludedFilters.length?"所有结果已被「不看」排除，移除排除项可恢复显示。":((data.total||0)>0?"当前预览没有返回记录，可调大数量或更换字段后重试。":"没有匹配结果。");document.querySelector("#resultsTable thead").innerHTML="";document.querySelector("#resultsTable tbody").innerHTML="";updateLayout();return}table.style.display="table";empty.style.display="none";var thead="";cols.forEach(function(col){var sc=sortColumn===col?" sorted":"";thead+="<th class=\""+sc+"\" onclick=\"sortBy('"+escHtml(col)+"')\">"+(sortColumn===col?(sortAsc?"▲ ":"▼ "):"")+escHtml(col)+"</th>"});document.querySelector("#resultsTable thead").innerHTML="<tr>"+thead+"</tr>";currentView=rows;vsLastWindow=null;stabilizeColumnWidths();setupVirtualScroll();updateLayout();renderVirtual()}
function buildUrl(host,protocol,port){host=host==null?"":String(host);if(!host)return"";if(host.indexOf("http")===0)return host;var hasPort=false,rb=host.lastIndexOf("]"),tail=rb>=0?host.slice(rb+1):host,colon=tail.lastIndexOf(":");if(colon>=0&&(rb>=0||host.indexOf(":")===colon)){var ps=tail.slice(colon+1),n=+ps;hasPort=/^\d+$/.test(ps)&&n<=65535}port=port==null||port===""?"":String(port);protocol=protocol?String(protocol).toLowerCase():(port==="443"||port==="8443"||port==="4443"?"https":"http");if(protocol.indexOf(",")>-1)protocol=protocol.split(",")[0];if(!hasPort&&port){if((protocol==="http"&&port==="80")||(protocol==="https"&&port==="443"))return protocol+"://"+host;return protocol+"://"+host+":"+port}return protocol+"://"+host}
function buildRowsHtml(pageRows,cols){var html="";pageRows.forEach(function(row){html+="<tr>";cols.forEach(function(col){var val=previewValue(row[col]),cls=(col==="ip"||col==="port"||col==="host")?" mono":"";if((col==="host"||col==="url")&&val&&(instantProvider==="fofa"||/^https?:\/\//i.test(val))){var url=instantProvider==="hunter"?val:buildUrl(val,row.protocol,row.port);html+='<td class="'+escAttr(cls)+'"><a href="'+escAttr(url)+'" target="_blank" rel="noopener">'+escHtml(val)+"</a></td>"}else html+='<td class="'+escAttr(cls)+'" title="'+escAttr(val)+'">'+escHtml(val)+"</td>"});html+="</tr>"});return html}
function getScrollBox(){return document.getElementById("resultsTable").parentElement}
function measureRowHeight(){var cols=currentColumns,probe=currentView[0]||{},tbody=document.querySelector("#resultsTable tbody");var n=Math.min(8,currentView.length||1),rows=[];for(var k=0;k<n;k++)rows.push(probe);tbody.innerHTML=buildRowsHtml(rows,cols);vsLastWindow=null;var h=tbody.offsetHeight;return h>0?h/n:31}
var colWidthsRef=null;var fitToWindow=true;function toggleFitToWindow(el){fitToWindow=el.checked;colWidthsRef=null;stabilizeColumnWidths();renderVirtual()}function stabilizeColumnWidths(){var table=document.getElementById("resultsTable");var oldCg=table.querySelector("colgroup");if(colWidthsRef===currentResults&&oldCg)return;colWidthsRef=currentResults;var cols=currentColumns;if(oldCg)oldCg.remove();if(!cols.length||!currentResults.length){table.style.tableLayout="";table.style.width="";return}var tbody=document.querySelector("#resultsTable tbody");var probeRows=currentResults.slice(0,Math.min(100,currentResults.length));tbody.innerHTML=buildRowsHtml(probeRows,cols);var firstRow=tbody.querySelector("tr");if(!firstRow){table.style.tableLayout="";table.style.width="";return}table.style.width="auto";table.style.tableLayout="auto";var stackH=tbody.offsetHeight;if(stackH>0&&probeRows.length>1){var eff=stackH/probeRows.length;if(eff>0)rowHeight=eff}else{var h=firstRow.offsetHeight;if(h>0)rowHeight=h}var widths=[];firstRow.querySelectorAll("td").forEach(function(td){widths.push(td.offsetWidth)});table.style.width="";var cg=document.createElement("colgroup");if(fitToWindow){var total=0;widths.forEach(function(w){total+=w});cols.forEach(function(col,i){var el=document.createElement("col");var w=widths[i]||100;el.style.width=total>0?((w/total)*100).toFixed(3)+"%":w+"px";cg.appendChild(el)})}else{cols.forEach(function(col,i){var el=document.createElement("col");el.style.width=(widths[i]||100)+"px";cg.appendChild(el)})}table.insertBefore(cg,table.firstChild);table.style.tableLayout="fixed";vsLastWindow=null}
function renderVirtual(){var box=getScrollBox();if(!box)return;var total=currentView.length,tbody=document.querySelector("#resultsTable tbody");if(total===0){if(tbody.childNodes.length)tbody.innerHTML="";vsLastWindow=null;return}if(!rowHeight)rowHeight=measureRowHeight();var cols=currentColumns,vh=box.clientHeight||parseFloat(box.style.maxHeight)||0;if(vh<=0)return;var st=box.scrollTop;var start=Math.max(0,Math.floor(st/rowHeight)-OVERSCAN);var end=Math.min(total,Math.ceil((st+vh)/rowHeight)+OVERSCAN);if(vsLastWindow&&vsLastWindow[0]===start&&vsLastWindow[1]===end&&vsLastWindow[2]===cols.length)return;if(!vsLastWindow){tbody.innerHTML=""}else if(vsLastWindow[2]!==cols.length){tbody.innerHTML=""}if(!tbody.childNodes.length){tbody.appendChild(document.createElement("tr"));tbody.appendChild(document.createElement("tr"))}var topSpacer=tbody.firstChild,bottomSpacer=tbody.lastChild;var need=2+(end-start);while(tbody.childNodes.length>need)tbody.removeChild(bottomSpacer.previousSibling);while(tbody.childNodes.length<need)tbody.insertBefore(document.createElement("tr"),bottomSpacer);topSpacer.style.height=(start*rowHeight)+"px";topSpacer.style.padding="0";topSpacer.style.border="0";if(topSpacer._striped!==false){topSpacer.classList.remove("vs-stripe");topSpacer._striped=false}topSpacer._idx=null;var tds=topSpacer.childNodes;while(tds.length>1)topSpacer.removeChild(tds.lastChild);if(!tds.length){var td=document.createElement("td");td.colSpan=cols.length;td.style.padding="0";td.style.border="0";topSpacer.appendChild(td)}else{tds[0].colSpan=cols.length;tds[0].style.padding="0";tds[0].style.border="0";if(tds[0].innerHTML)tds[0].innerHTML=""}bottomSpacer.style.height=((total-end)*rowHeight)+"px";bottomSpacer.style.padding="0";bottomSpacer.style.border="0";if(bottomSpacer._striped!==false){bottomSpacer.classList.remove("vs-stripe");bottomSpacer._striped=false}bottomSpacer._idx=null;var btds=bottomSpacer.childNodes;while(btds.length>1)bottomSpacer.removeChild(btds.lastChild);if(!btds.length){var btd=document.createElement("td");btd.colSpan=cols.length;btd.style.padding="0";btd.style.border="0";bottomSpacer.appendChild(btd)}else{btds[0].colSpan=cols.length;btds[0].style.padding="0";btds[0].style.border="0";if(btds[0].innerHTML)btds[0].innerHTML=""}var dataNodes=[];for(var k=1;k<tbody.childNodes.length-1;k++)dataNodes.push(tbody.childNodes[k]);var stale=[];for(var k=0;k<dataNodes.length;k++){var n=dataNodes[k];if(n._idx>=start&&n._idx<end){}else{stale.push(n)}}var stalePos=0;for(var i=start;i<end;i++){var match=null;for(var k=0;k<dataNodes.length;k++){var n=dataNodes[k];if(n._idx===i){match=n;break}}if(match){tbody.insertBefore(match,bottomSpacer)}else{var reuse=stalePos<stale.length?stale[stalePos++]:null;if(reuse){updateRowNode(reuse,currentView[i],cols,i);reuse._idx=i;tbody.insertBefore(reuse,bottomSpacer)}else{var fresh=document.createElement("tr");updateRowNode(fresh,currentView[i],cols,i);fresh._idx=i;tbody.insertBefore(fresh,bottomSpacer)}}}vsLastWindow=[start,end,cols.length]}
function updateRowNode(tr,row,cols,rowIndex){if(tr.style.height)tr.style.height="";if(tr.style.padding)tr.style.padding="";if(tr.style.border)tr.style.border="";var striped=rowIndex%2===1;if(tr._striped!==striped){tr.classList.toggle("vs-stripe",striped);tr._striped=striped}var need=cols.length,cells=tr.childNodes;while(cells.length>need)tr.removeChild(cells.lastChild);for(var c=0;c<need;c++){var col=cols[c],val=previewValue(row[col]),isLink=(col==="host"||col==="url")&&val&&(instantProvider==="fofa"||/^https?:\/\//i.test(val)),cls=(col==="ip"||col==="port"||col==="host")?" mono":"",td=cells[c];if(!td){td=document.createElement("td");tr.appendChild(td)}else{if(td.style.padding)td.style.padding="";if(td.style.border)td.style.border="";if(td.style.height)td.style.height="";if(td.colSpan&&td.colSpan!==1)td.colSpan=1}if(td.className!==cls)td.className=cls;if(isLink){var url=instantProvider==="hunter"?val:buildUrl(val,row.protocol,row.port);var a=td.firstChild;if(!a||a.tagName!=="A"){td.innerHTML="";a=document.createElement("a");a.target="_blank";a.rel="noopener";td.appendChild(a)}if(a.getAttribute("href")!==url)a.setAttribute("href",url);if(a.textContent!==val)a.textContent=val}else{var n=td.firstChild;if(td.childNodes.length!==1||n.nodeType!==3){td.innerHTML="";td.appendChild(document.createTextNode(val))}else if(n.nodeValue!==val){n.nodeValue=val}if(td.getAttribute("title")!==val)td.setAttribute("title",val)}}}
function setupVirtualScroll(){var box=getScrollBox();if(!box||box._vsBound)return;box._vsBound=true;var tick=false,scrollTimer=null;var table=document.getElementById("resultsTable");box.addEventListener("scroll",function(){if(table)table.classList.add("scrolling");if(scrollTimer)clearTimeout(scrollTimer);scrollTimer=setTimeout(function(){scrollTimer=null;if(table)table.classList.remove("scrolling")},180);if(tick)return;tick=true;requestAnimationFrame(function(){tick=false;renderVirtual()})})}
function previewTimestamp(){return new Date().toISOString().replace(/[-:]/g,"").replace(/\..+/,"").replace("T","_")}
function previewColumns(){return currentColumns.length?currentColumns:Object.keys(currentResults[0]||{})}
function previewValue(value){return value==null?"":(typeof value==="object"?JSON.stringify(value):String(value))}
function filteredPreviewRows(){
  if(!excludedFilters.length)return currentResults;
  return currentResults.filter(function(row){
    return !excludedFilters.some(function(filter){return previewValue(row[filter.field]).trim()===filter.value});
  });
}
function previewRows(src){var cols=previewColumns();return src.map(function(row){var out={};cols.forEach(function(col){out[col]=row[col]!==undefined&&row[col]!==null?row[col]:""});return out})}
function csvCell(v){var s=previewValue(v);return /[",\r\n]/.test(s)?'"'+s.replace(/"/g,'""')+'"':s}
function previewUrl(row){var val=row.url||row.link||row.host||"";if(!val&&row.ip)val=row.ip;if(val&&row.host&&String(val).indexOf("http")!==0)val=buildUrl(val,row.protocol,row.port);return val}
function downloadPreviewBlob(content,filename,type){var blob=new Blob([content],{type:type}),url=URL.createObjectURL(blob),a=document.createElement("a");a.href=url;a.download=filename;document.body.appendChild(a);a.click();a.remove();setTimeout(function(){URL.revokeObjectURL(url)},1000)}
function showPreviewStatus(text){var el=document.getElementById("previewStatus");if(el){el.textContent=text;updateLayout()}}
function exportPreview(format){if(!currentResults.length){showMessage("error","当前预览没有可导出的结果");return}var src=filteredPreviewRows(),cols=previewColumns(),rows=previewRows(src),ts=previewTimestamp(),content="",filename="fofatoto_preview_"+ts+"."+format,type="text/plain;charset=utf-8";var exportedCount=0;if(format==="csv"){content="\ufeff"+[cols.map(csvCell).join(",")].concat(rows.map(function(row){return cols.map(function(col){return csvCell(row[col])}).join(",")})).join("\r\n")+"\r\n";type="text/csv;charset=utf-8";exportedCount=rows.length}else if(format==="json"){content=JSON.stringify(rows,null,2)+"\n";type="application/json;charset=utf-8";exportedCount=rows.length}else{var values;if(cols.length===1&&cols[0]==="ip")values=src.map(function(row){return row.ip||""});else if(cols.length===1&&cols[0]==="domain")values=src.map(function(row){return row.domain||""});else values=src.map(previewUrl);values=values.filter(function(v){return v});exportedCount=values.length;content=values.join("\n")+"\n"}downloadPreviewBlob(content,filename,type);clearMessage();showPreviewStatus("已导出 "+exportedCount.toLocaleString()+" 条")}
function sortValueCompare(a,b){var na=Number(a),nb=Number(b);if(a!==""&&b!==""&&!isNaN(na)&&!isNaN(nb))return na<nb?-1:(na>nb?1:0);return a<b?-1:(a>b?1:0)}
function sortBy(col){if(sortColumn===col){sortAsc=!sortAsc}else{sortColumn=col;sortAsc=true}currentResults.sort(function(a,b){var r=sortValueCompare(previewValue(a[col]),previewValue(b[col]));return sortAsc?r:-r});renderCurrentView()}
var pickModeActive=false,pickModeAction="query",excludedFilters=[];
function enterPickMode(mode){if(!currentResults.length){showMessage("error","当前预览没有可选取的结果");return}if(pickModeActive)return;pickModeActive=true;pickModeAction=mode;var t=document.getElementById("resultsTable");t.classList.add("picking");var bId=mode==="filter"?"pickFilterBtn":"pickQueryBtn",b=document.getElementById(bId);if(b)b.classList.add("pick-active");t.addEventListener("click",pickTableClick,true);document.addEventListener("keydown",pickKeyHandler);showPreviewStatus(mode==="filter"?"不看：点击单元格排除该值，Esc 取消":"加入查询：点击单元格选取值加入查询，Esc 取消")}
function exitPickMode(){if(!pickModeActive)return;pickModeActive=false;var t=document.getElementById("resultsTable");if(t){t.classList.remove("picking");t.removeEventListener("click",pickTableClick,true)}["pickFilterBtn","pickQueryBtn"].forEach(function(id){var b=document.getElementById(id);if(b)b.classList.remove("pick-active")});document.removeEventListener("keydown",pickKeyHandler);showPreviewStatus(excludedFilters.length?("已排除 "+excludedFilters.length+" 项"):"")}
function pickTableClick(e){if(!pickModeActive)return;var td=e.target.closest?e.target.closest("td"):null;if(!td)return;e.preventDefault();e.stopPropagation();var idx=td.cellIndex;if(idx<0||idx>=currentColumns.length)return;var field=currentColumns[idx],value=(td.textContent||"").trim();exitPickMode();if(pickModeAction==="filter")addExclusion(field,value);else applyQueryPick(field,value)}
function pickKeyHandler(e){if(e.key==="Escape"){e.preventDefault();exitPickMode()}}
function applyQueryPick(field,value){var safe=value.replace(/"/g,'\\"');var frag=field+'="'+safe+'"';var input=document.getElementById("queryInput"),cur=input.value.trim();if(!cur)input.value=frag;else if(/(&&|\|\|)\s*$/.test(cur))input.value=cur+" "+frag;else input.value=cur+" && "+frag;autoResizeQueryInput();input.focus();if(document.getElementById("instantAutoQuery").checked)executeSearch()}
function addExclusion(field,value){for(var i=0;i<excludedFilters.length;i++){if(excludedFilters[i].field===field&&excludedFilters[i].value===value)return}excludedFilters.push({field:field,value:value});renderCurrentView()}
function removeExclusion(index){if(index<0||index>=excludedFilters.length)return;excludedFilters.splice(index,1);renderCurrentView()}
function renderExclusionChips(){var c=document.getElementById("exclusionChips");if(!c)return;var h="";excludedFilters.forEach(function(f,i){h+='<span class="exc-chip">不看 '+escHtml(f.field)+'="'+escHtml(f.value)+'"<span class="exc-x" onclick="removeExclusion('+i+')">&times;</span></span>'});c.innerHTML=h}
function renderCurrentView(){var view=filteredPreviewRows(),ips={};view.forEach(function(r){if(r.ip)ips[r.ip]=1});renderResults({results:view,columns:currentColumns,total:currentTotal,unique_ips:Object.keys(ips).length});renderExclusionChips();if(excludedFilters.length)showPreviewStatus("已排除 "+excludedFilters.length+" 项，显示 "+view.length+"/"+currentResults.length)}
function toggleSettings(e){if(e)e.stopPropagation();var p=document.getElementById("settingsPopup");p.classList.toggle("show");if(p.classList.contains("show")){loadPreviewCacheStats();updatePreviewCacheStats();cleanPreviewCache()}}
function toggleLogoutItem(show){var b=document.getElementById("logoutBtn");if(b)b.style.display=show?"block":"none"}
function logoutWebAuth(){fetch("/api/auth/logout",{method:"POST"}).then(function(r){return r.json()}).then(function(){location.href="/"}).catch(function(){location.href="/"})}
function clearResults(){exitPickMode();excludedFilters=[];currentView=[];rowHeight=0;vsLastWindow=null;renderExclusionChips();previewRendered=false;document.getElementById("resultsArea").style.display="none";document.getElementById("resultsTable").style.display="table";document.getElementById("emptyState").style.display="none";document.querySelector("#resultsTable thead").innerHTML="";document.querySelector("#resultsTable tbody").innerHTML="";currentResults=[];currentColumns=[];currentTotal=0;sortColumn=null;setPreviewCacheSource("");updateLayout()}
function updateShellHeight(){var header=document.querySelector(".header");if(header)document.documentElement.style.setProperty("--header-height",Math.ceil(header.getBoundingClientRect().height)+"px")}
function showAccountPane(provider){accountPopupProvider=provider;positionAccountPopup()}
function toggleAccountPopupDetails(){accountPopupShowsDetails=!accountPopupShowsDetails;positionAccountPopup()}
function positionAccountPopup(){
  var picker=document.getElementById("accountPicker");
  if(!picker.open)return;
  var popup=picker.querySelector(".account-popup"),trigger=picker.querySelector("summary");
  var viewport=document.documentElement,margin=14;
  var headerBottom=Math.ceil(document.querySelector(".header").getBoundingClientRect().bottom);
  var top=headerBottom+8,compact=viewport.clientHeight-top-margin<260;
  var both=fofaAccount.accounts.length&&accountSelections.hunter.accounts.length;
  var layout=both?(viewport.clientWidth<552+2*margin?"tabs":"columns"):"single";
  if(!accountSelections[accountPopupProvider].accounts.length)accountPopupProvider=fofaAccount.accounts.length?"fofa":"hunter";
  popup.dataset.layout=layout;
  popup.dataset.provider=accountPopupProvider;
  popup.dataset.compact=String(compact);
  for(const state of Object.values(accountSelections)){
    document.getElementById(state.provider+"AccountTab").setAttribute("aria-pressed",String(state.provider===accountPopupProvider));
  }
  var hasDetails=layout==="tabs"?!!accountSelections[accountPopupProvider].scope:Object.values(accountSelections).some(function(state){return state.scope});
  var details=compact&&hasDetails&&accountPopupShowsDetails;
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
function showMessage(type,text){var el=document.getElementById(type==="info"?"queryLoading":"queryFeedback"),other=document.getElementById(type==="info"?"queryFeedback":"queryLoading");other.textContent="";other.hidden=true;el.textContent=text;el.classList.toggle("error",type==="error");el.hidden=false;updateLayout()}
function clearMessage(){["queryLoading","queryFeedback"].forEach(function(id){var el=document.getElementById(id);el.textContent="";el.hidden=true});updateLayout()}
function getHistory(){try{return JSON.parse(localStorage.getItem("fofa_query_history")||"[]")}catch(e){return[]}}
function saveHistory(history){localStorage.setItem("fofa_query_history",JSON.stringify(history))}
function getShowHistory(){try{return localStorage.getItem("fofa_show_history")!=="0"}catch(e){return true}}
function setShowHistory(v){try{localStorage.setItem("fofa_show_history",v?"1":"0")}catch(e){}}
function toggleShowHistory(el){setShowHistory(el.checked);if(!el.checked)closeHistorySuggestions()}
function addToHistory(query){try{var history=getHistory();history=history.filter(function(h){return h.query!==query||(h.provider||"fofa")!==searchFormProvider});history.unshift({query:query,mode:currentMode,provider:searchFormProvider});if(history.length>50)history=history.slice(0,50);saveHistory(history)}catch(e){}}
function fitHistoryDropdown(){var dd=document.getElementById("historyDropdown");if(!dd||!dd.classList.contains("show"))return;var rect=dd.getBoundingClientRect(),minH=window.innerHeight<520?120:160,maxH=Math.max(minH,shellBottom()-rect.top-12);dd.style.maxHeight=Math.min(320,maxH)+"px"}
function renderHistorySuggestions(showAll){var dd=document.getElementById("historyDropdown"),input=document.getElementById("queryInput");if(!dd||!input)return false;if(!getShowHistory())return false;var q=showAll?"":input.value.trim().toLowerCase(),history=getHistory(),items=[];history.forEach(function(h,i){if((h.provider||"fofa")===searchFormProvider&&(!q||String(h.query||"").toLowerCase().indexOf(q)>-1))items.push({item:h,index:i})});historyVisibleItems=items.slice(0,20);historyActiveIndex=-1;if(!historyVisibleItems.length){closeHistorySuggestions();return false}var html="";historyVisibleItems.forEach(function(entry){var h=entry.item,ml=h.mode==="instant"?"即":(h.mode==="export"?"深":"批");html+='<div class="history-item" data-history-index="'+entry.index+'" onclick="insertHistory('+entry.index+')"><span class="query-text" title="'+escAttr(h.query)+'">['+ml+"] "+escHtml(h.query)+'</span><span class="history-actions"><button class="h-act del" onclick="event.stopPropagation();deleteHistory('+entry.index+')">删除</button></span></div>'});dd.innerHTML=html;dd.classList.add("show");fitHistoryDropdown();return true}
function closeHistorySuggestions(){var dd=document.getElementById("historyDropdown");if(dd){dd.classList.remove("show");dd.style.maxHeight="";dd.innerHTML=""}historyActiveIndex=-1;historyVisibleItems=[]}
function moveHistorySelection(step){if(!historyVisibleItems.length)return;historyActiveIndex=(historyActiveIndex+step+historyVisibleItems.length)%historyVisibleItems.length;document.querySelectorAll("#historyDropdown .history-item").forEach(function(el,i){el.classList.toggle("active",i===historyActiveIndex);if(i===historyActiveIndex)el.scrollIntoView({block:"nearest"})})}
function pickActiveHistory(){if(historyActiveIndex<0||!historyVisibleItems[historyActiveIndex])return false;insertHistory(historyVisibleItems[historyActiveIndex].index);return true}
function insertHistory(index){try{var history=getHistory();if(history[index]){switchMode(history[index].mode||"instant");document.getElementById("queryInput").value=history[index].query;autoResizeQueryInput();closeHistorySuggestions();document.getElementById("queryInput").focus()}}catch(e){}}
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
    revision: int

    def web_auth_settings(self) -> tuple[bool, str, str]:
        return self.web_auth_enabled, self.web_auth_secret, self.web_auth_error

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
            "config_revision": self.revision,
            "web_auth_enabled": self.web_auth_enabled,
            "cache_scope": account.cache_scope if account else "",
        }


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
        # None 表示尚未成功读取；文件身份也参与比较，识别原子替换。
        self._cache_key: Optional[tuple] = None
        self._load_lock = threading.Lock()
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
            with self.config_file.open("x", encoding="utf-8") as file:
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
            # 微秒可由 JavaScript 精确表示。单调时钟也允许浏览器跨进程重启比较。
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
                self._snapshot_revision,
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
            data = tomllib.loads(source) if self.config_format == "TOML" else json.loads(source)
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
        except ValueError:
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
        secret = web_auth.get("secret", "")
        if not isinstance(secret, str):
            return "web_auth.secret 需要填写文本"
        self.web_auth_enabled = enabled
        self.web_auth_secret = secret
        return ""

    @property
    def config_issues(self) -> list[str]:
        return [self._config_read_error] if self._config_read_error else self._account_issues

    def is_valid(self) -> bool:
        return bool(self._accounts)

    def web_auth_settings(self) -> tuple[bool, str, str]:
        return self.snapshot().web_auth_settings()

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

_update_lock = threading.Lock()
_update_status: Optional["UpdateStatus"] = None
_update_inflight = False
_update_announce = False
_update_check_forced_off = False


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


def suppress_update_check() -> None:
    """本次进程不再检查更新（--no-update-check）。"""
    global _update_check_forced_off
    _update_check_forced_off = True


def update_check_disabled() -> bool:
    if _update_check_forced_off:
        return True
    return os.environ.get("FOFATOTO_NO_UPDATE_CHECK", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _reset_update_check_state() -> None:
    """清空内存中的检查状态。测试隔离用。"""
    global _update_status, _update_inflight, _update_announce, _update_check_forced_off
    with _update_lock:
        _update_status = None
        _update_inflight = False
        _update_announce = False
        _update_check_forced_off = False


def parse_version(value: str) -> Optional[tuple[int, ...]]:
    """解析 v1.2.3 / 1.2.3。预发布后缀与其他文本返回 None。"""
    if not isinstance(value, str):
        return None
    matched = re.fullmatch(r"[vV]?(\d+(?:\.\d+){0,3})", value.strip())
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
    if re.fullmatch(r"[vV]?\d+(?:\.\d+){0,3}", safe_tag):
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
    except Exception:
        return None
    if not raw:
        return None
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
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


def _status_from_mapping(data: dict, now: float) -> Optional[UpdateStatus]:
    if not isinstance(data, dict):
        return None
    try:
        checked_at = float(data.get("checked_at"))
    except (TypeError, ValueError):
        return None
    if checked_at > now + 120:
        return None
    ok = bool(data.get("ok"))
    if now - checked_at >= _cache_ttl(ok):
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


def _memory_if_fresh(now: float) -> Optional[UpdateStatus]:
    status = _update_status
    if status is None:
        return None
    if status.checked_at > now + 120:
        return None
    if now - status.checked_at >= _cache_ttl(status.ok):
        return None
    return status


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


def _remember(status: UpdateStatus) -> None:
    global _update_status
    with _update_lock:
        _update_status = status


def _fresh_status(now: Optional[float] = None) -> Optional[UpdateStatus]:
    now = time.time() if now is None else now
    with _update_lock:
        status = _memory_if_fresh(now)
    if status is not None:
        return status
    loaded = _read_disk_cache(now)
    if loaded is None:
        return None
    _remember(loaded)
    return loaded


def _fetch_and_store() -> UpdateStatus:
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
    _remember(status)
    _write_disk_cache(status)
    return status


def _print_update_notice(status: UpdateStatus) -> None:
    if not status.update_available or not status.latest or not status.url:
        return
    print(
        f"{YELLOW}[*] 发现新版本 v{status.latest}（当前 v{status.current}）: {status.url}{RESET}"
    )


def _start_async_update(*, announce: bool) -> None:
    global _update_inflight, _update_announce
    with _update_lock:
        if _update_inflight:
            if announce:
                _update_announce = True
            return
        _update_inflight = True
        if announce:
            _update_announce = True
    threading.Thread(
        target=_update_worker, name="fofatoto-update", daemon=True
    ).start()


def _update_worker() -> None:
    global _update_inflight, _update_announce
    try:
        status = _fetch_and_store()
        with _update_lock:
            announce = _update_announce
        if announce:
            _print_update_notice(status)
    finally:
        with _update_lock:
            _update_inflight = False
            _update_announce = False


def announce_update(*, blocking: bool) -> None:
    """CLI 阻塞检查；Web 启动后后台检查并在有新版本时打印一行。"""
    try:
        if update_check_disabled():
            return
        cached = _fresh_status()
        if cached is not None:
            _print_update_notice(cached)
            return
        if not blocking:
            _start_async_update(announce=True)
            return
        _print_update_notice(_fetch_and_store())
    except Exception:
        return


def snapshot_update() -> dict:
    """Web `/api/update` 的载荷。缓存未命中时后台检查，并标记 pending。"""
    try:
        if update_check_disabled():
            return _empty_update_public()
        cached = _fresh_status()
        if cached is not None:
            return cached.to_public()
        _start_async_update(announce=False)
        return _empty_update_public(pending=True)
    except Exception:
        return _empty_update_public()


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


_validate_web_field_categories()


# 进度事件协议：search_all_efficient 经 progress_callback 发出的 dict 的 event 名。
# 生产端（FofaClient）与消费端（CLI 控制台回调、Web 任务回调）共用同一份
# 协议，收敛为常量防止两端字符串拼写漂移。
EVENT_NO_MATCH = "no_match"
EVENT_INIT = "init"
EVENT_SKIP_ZERO_TARGET = "skip_zero_target"
EVENT_PROGRESS = "progress"
EVENT_TARGET_REACHED = "target_reached"
EVENT_RETRY = "retry"
EVENT_ERROR_PARTIAL = "error_partial"
EVENT_INTERRUPTED = "interrupted"
EVENT_DONE = "done"


@dataclass
class SearchStats:
    """查询统计信息"""

    total: int = 0
    unique_ips: int = 0
    results: list = field(default_factory=list)
    total_quota_used: int = 0
    partial: bool = False


class FofaAPIError(Exception):
    """FOFA API 错误"""

    pass


def _is_retryable_api_error(message: str) -> bool:
    text = str(message).lower()
    retryable_markers = (
        "[-501]",
        "服务错误",
        "稍候重试",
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
    parsed = urlparse(host if host.startswith("http") else f"//{host}")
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


_ICON_HASH_RE = re.compile(r"^-?\d+$")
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
# 单元测试会替换 urllib.request.urlopen。生产路径不走它：默认 opener 会跟随
# 重定向（含 ftp）并再次解析域名。
_STDLIB_URLOPEN = urllib.request.urlopen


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


def _check_icon_url(url: str) -> str:
    """校验协议并解析出可连接的全球 IP。返回用于实际连接的地址字面量。"""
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
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, OSError, UnicodeError):
        raise _icon_fetch_error("dns", url) from None
    pinned: list[str] = []
    for info in infos:
        raw = info[4][0]
        literal = raw.split("%", 1)[0]
        try:
            parsed = ipaddress.ip_address(literal)
        except ValueError:
            raise _icon_fetch_error("dns", url) from None
        if _icon_ip_blocked(parsed):
            raise _icon_fetch_error("blocked-address", url) from None
        if raw not in pinned:
            pinned.append(raw)
    if not pinned:
        raise _icon_fetch_error("dns", url) from None
    return pinned[0]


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


def _icon_urlopen(req, timeout, context, pinned_ip):
    urlopen = urllib.request.urlopen
    if urlopen is not _STDLIB_URLOPEN:
        return urlopen(req, timeout=timeout, context=context)
    return _open_pinned_icon_request(req, timeout, context, pinned_ip)


def _fetch_url(url: str, max_bytes: int, accept: str = "*/*") -> tuple[bytes, str, str]:
    """下载 URL 内容，返回 (bytes, 最终 URL, content_type)。

    只接受 http/https。每一跳（含重定向）都先解析并拒绝非全球地址，再直连该 IP。
    HTTPS 校验证书。失败时调用方只看到「图标抓取失败」。
    """
    current = url
    context = _icon_ssl_context()
    redirects = 0
    while True:
        pinned = _check_icon_url(current)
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
            opened = _icon_urlopen(req, _FETCH_TIMEOUT, context, pinned)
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


def _resolve_icon_from_url(url: str) -> tuple[bytes, str]:
    """抓取网页解析 icon 标签；目标本身是图片时直接作为 icon。

    返回 (icon_bytes, icon 来源 URL)。失败时调用方只看到「图标抓取失败」，
    不带回地址，也不按超限、空响应、解析失败或没有图标拆开文案。
    """
    # 直接图片目标按图标上限（5MB）抓取；未识别为图片时再单独施加 HTML 上限（2MB）
    data, final_url, ctype = _fetch_url(
        url, _MAX_ICON_BYTES, accept="text/html,application/xhtml+xml,image/*;q=0.8,*/*;q=0.5"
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
            raw, icon_final, _ = _fetch_url(icon_url, _MAX_ICON_BYTES, accept="image/*,*/*;q=0.8")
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


def resolve_icon(target: str, allow_file: bool = True) -> dict:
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

    if _ICON_HASH_RE.match(target):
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
            raw, icon_url = _resolve_icon_from_url(url)
            return _result(raw, icon_url, "url")
        except IconExtractError as e:
            errors.append(str(e))
        except Exception:
            errors.append(str(_icon_fetch_error("error", url)))
    if not errors or all(item == _ICON_FETCH_FAIL for item in errors):
        raise IconExtractError(_ICON_FETCH_FAIL)
    raise IconExtractError("；".join(errors))


_ICON_CACHE: dict[str, dict] = {}
_ICON_CACHE_MAX = 64
_ICON_CACHE_LOCK = threading.Lock()


def resolve_icon_cached(target: str) -> dict:
    """resolve_icon 的带缓存版本（Web 端用，禁用本地文件输入）"""
    key = (target or "").strip()
    with _ICON_CACHE_LOCK:
        hit = _ICON_CACHE.get(key)
    if hit is not None:
        return hit
    info = resolve_icon(key, allow_file=False)
    # 接口只需要派生字段（icon_hash/icon_md5 等），缓存剔除原始 icon_bytes，避免长驻内存膨胀
    info = {k: v for k, v in info.items() if k != "icon_bytes"}
    with _ICON_CACHE_LOCK:
        while len(_ICON_CACHE) >= _ICON_CACHE_MAX:
            _ICON_CACHE.pop(next(iter(_ICON_CACHE)))
        _ICON_CACHE[key] = info
    return info


def _read_api_json(url: str, key: str, error_prefix: str, *, timeout: int = 10) -> dict:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            data = json.loads(resp.read().decode())
    except Exception as e:
        raise FofaAPIError(f"{error_prefix}: {_redact_sensitive(e, key)}") from None
    if not isinstance(data, dict):
        raise FofaAPIError(f"{error_prefix}: 接口需要返回 JSON 对象")
    return data


class HunterClient:
    """Hunter 个人和企业账号共用的用量与语法查询接口。"""

    def __init__(self, url: str, key: str, *, account_name: str = "", account_id: str = ""):
        self.base_url = url.rstrip("/")
        self.key = key
        self.account_name = account_name
        self.account_id = account_id

    def _get(self, endpoint: str, params: dict, error_prefix: str, *, timeout: int = 10) -> dict:
        query_string = urlencode({"api-key": self.key, **params})
        url = f"{self.base_url}/openApi/{endpoint}?{query_string}"
        response = _read_api_json(url, self.key, error_prefix, timeout=timeout)
        if response.get("code") not in (200, "200"):
            detail = response.get("message") or response.get("msg") or f"状态码 {response.get('code', '未知')}"
            raise FofaAPIError(f"{error_prefix}: {_redact_sensitive(detail, self.key)}")
        data = response.get("data")
        if not isinstance(data, dict):
            raise FofaAPIError(f"{error_prefix}: Hunter 接口的 data 需要是 JSON 对象")
        return data

    def get_usage(self) -> dict:
        data = self._get("userInfo", {}, "获取用量失败")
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

    def search(self, query: str, *, size: int, fields: list[str]) -> SearchStats:
        """查询第一页，按所选字段保留 Hunter 原生的结果字典。"""
        unknown_fields = set(fields) - HUNTER_FIELD_NAMES
        if unknown_fields:
            raise FofaAPIError(f"Hunter 不支持返回字段 {', '.join(sorted(unknown_fields))}")
        data = self._get(
            "search",
            {
                "search": base64.urlsafe_b64encode(query.encode("utf-8")).decode("ascii"),
                "page": 1,
                "page_size": max(1, min(size, HUNTER_PREVIEW_MAX_SIZE)),
                "is_web": 3,
                "fields": ",".join(fields),
            },
            "Hunter 查询失败",
            timeout=45,
        )
        try:
            total = max(0, int(data["total"]))
        except (KeyError, TypeError, ValueError, OverflowError):
            raise FofaAPIError("Hunter 查询失败: 响应中的 total 无效") from None
        rows = data.get("arr")
        if rows is None and total == 0:
            rows = []
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise FofaAPIError("Hunter 查询失败: 响应中的 arr 需要是对象列表")
        unique_ips = {row["ip"] for row in rows if isinstance(row.get("ip"), str) and row["ip"]}
        results = [{name: row[name] for name in fields if name in row} for row in rows]
        return SearchStats(total=total, unique_ips=len(unique_ips), results=results)


class FofaClient:
    """FOFA API 客户端"""

    def __init__(self, url: str, key: str, info_api: str = "", *, account_name: str = "", account_id: str = ""):
        self.base_url = url.rstrip("/")
        self.key = key
        self.info_api = info_api  # 中转站账户信息 API（由 _detect_relay_info_api 自动填充）
        self.account_name = account_name
        self.account_id = account_id

    def get_usage(self) -> dict:
        if self.info_api:
            return self._get_usage_relay()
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
    ) -> SearchStats:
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

        data = None
        for attempt in range(1, max_retries + 1):
            try:
                with urllib.request.urlopen(url, timeout=45) as resp:
                    data = json.loads(resp.read().decode())
            except Exception as e:
                detail = _redact_sensitive(e, self.key)
                if attempt >= max_retries:
                    raise FofaAPIError(f"请求失败: {detail}") from None
                if retry_callback:
                    retry_callback(attempt, max_retries, FofaAPIError(detail))
                _sleep_interruptible(_retry_sleep_seconds(e, attempt), cancel_check)
                continue

            if data.get("error"):
                errmsg = data.get("errmsg", "未知错误")
                api_error = FofaAPIError(f"API 错误: {_redact_sensitive(errmsg, self.key)}")
                if attempt < max_retries and _is_retryable_api_error(errmsg):
                    if retry_callback:
                        retry_callback(attempt, max_retries, api_error)
                    _sleep_interruptible(
                        _retry_sleep_seconds(api_error, attempt), cancel_check
                    )
                    continue
                raise api_error

            break

        results = []
        fields_list = _field_names(fields) or list(DEFAULT_FIELD_LIST)
        unique_ips = set()
        for item in data.get("results", []):
            if isinstance(item, str):
                item = [item]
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

        # 累计返回条数与成功查询次数，供 /api/info 估算中转站额度
        _note_quota_used(len(results), self)
        total = data.get("size", 0)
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
        fill_percent: float = 0.8,
        api_rate_limit: float = 5.0,
        full: bool = False,
        progress_callback: Optional[callable] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> SearchStats:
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

        _sleep_interruptible(current_rate_limit, cancel_check)

        if total_estimated == 0:
            trigger_cb(EVENT_NO_MATCH)
            return SearchStats(
                total=0,
                unique_ips=0,
                results=[],
                total_quota_used=total_quota_used,
            )

        raw_target_count = int(total_estimated * fill_percent)
        target_count = raw_target_count
        if max_size > 0 and target_count > max_size:
            target_count = max_size
        # 覆盖率取整会把小总量变成 0（1 * 0.8 → 0）。有匹配时至少抓 1 条，
        # 否则深度导出直接返回空结果，Web 与 -l max 都会写出空文件。
        if total_estimated > 0 and target_count < 1:
            target_count = 1
        trigger_cb(
            EVENT_INIT,
            total_estimated=total_estimated,
            target_count=target_count,
            raw_target_count=raw_target_count,
            max_size=max_size,
            fill_percent=fill_percent,
        )

        if target_count <= 0:
            trigger_cb(EVENT_SKIP_ZERO_TARGET)
            return SearchStats(
                total=total_estimated,
                unique_ips=0,
                results=[],
                total_quota_used=total_quota_used,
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
                min_tail_size = 1000 if target_count > 10000 else 0
                request_size = min(10000, max(remaining, min_tail_size))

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
                        trigger_cb(
                            EVENT_ERROR_PARTIAL,
                            error=str(e),
                            fetched=len(all_results),
                            target_count=target_count,
                            total_estimated=total_estimated,
                        )
                        break
                    raise
                total_quota_used += len(slice_stats.results)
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

                if len(all_results) >= target_count:
                    trigger_cb(
                        EVENT_TARGET_REACHED,
                        fetched=len(all_results),
                        total_estimated=total_estimated,
                        target_count=target_count,
                        fill_percent=fill_percent,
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

        return SearchStats(
            total=total_estimated,
            unique_ips=len(unique_ips),
            results=all_results,
            total_quota_used=total_quota_used,
            partial=interrupted,
        )


# ============ 导出相关 ============


def build_url(r: FofaResult) -> str:
    """根据 host、protocol、port 组装完整 URL"""
    if not r.host:
        return ""
    if r.host.startswith("http"):
        return r.host

    parsed = urlparse(f"//{r.host}")
    try:
        host_has_port = parsed.port is not None
    except ValueError:
        host_has_port = False

    protocol = (
        r.protocol.lower()
        if r.protocol
        else ("https" if r.port in ("443", "8443", "4443") else "http")
    )
    # 处理协议字段中的脏数据，例如 "http,https" 或 "socks5"
    if "," in protocol:
        protocol = protocol.split(",")[0]

    if not host_has_port and r.port:
        if (protocol == "http" and r.port == "80") or (
            protocol == "https" and r.port == "443"
        ):
            return f"{protocol}://{r.host}"
        return f"{protocol}://{r.host}:{r.port}"

    return f"{protocol}://{r.host}"


def unique_path(path: Path, *, reserve: bool = False) -> Path:
    """如果文件存在，自动重命名。reserve=True 时独占创建文件。"""
    stem = path.stem
    suffix = path.suffix
    parent = path.parent
    candidate = path
    n = 1
    while True:
        if reserve:
            try:
                candidate.touch(mode=0o600, exist_ok=False)
            except FileExistsError:
                pass
            else:
                return candidate
        elif not candidate.exists():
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

    def _iter_dict_data(self):
        """逐行产出 dict（含动态 url 拼接），供 CSV/JSON 流式写出。

        生成器而非列表：大批量导出时不再把整表复制成第二份 dict 列表。
        """
        for r in self.results:
            d = r.to_dict()
            if self.requested_has_url and not d.get("url"):
                d["url"] = build_url(r)
            yield d

    def export_csv(self, output_path: Path) -> int:
        if self.requested_fields:
            fieldnames = self.requested_fields.copy()
        else:
            fieldnames = ALL_FIELD_NAMES.copy()

        # 动态额外列 = 各行 _extra 里的自定义字段（to_dict 原样带出），
        # 按首次出现顺序排列，无需先物化整表扫描键集合
        seen = set(fieldnames)
        dynamic_extra = []
        for r in self.results:
            for name in r._extra:
                if name in KNOWN_FIELDS or name.startswith("_") or name in seen:
                    continue
                seen.add(name)
                dynamic_extra.append(name)

        with output_path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(
                f, fieldnames=fieldnames + dynamic_extra, extrasaction="ignore"
            )
            writer.writeheader()
            for row in self._iter_dict_data():
                writer.writerow(row)

        return len(self.results)

    def export_json(self, output_path: Path) -> int:
        if not self.results:
            output_path.write_text("[]\n", encoding="utf-8")
            return 0

        # 逐行流式写出，输出与 json.dumps(list, indent=2) 逐字节一致，
        # 避免为整表再建一份 dict 列表加一个巨型 JSON 字符串
        with output_path.open("w", encoding="utf-8") as f:
            f.write("[")
            first = True
            for d in self._iter_dict_data():
                if self.requested_fields:
                    d = {k: d.get(k, "") for k in self.requested_fields}
                else:
                    d = {k: v for k, v in d.items() if v != "" and v is not None}
                item = json.dumps(d, ensure_ascii=False, indent=2)
                f.write(("\n  " if first else ",\n  ") + item.replace("\n", "\n  "))
                first = False
            f.write("]" if first else "\n]")

        return len(self.results)

    def export_txt(self, output_path: Path) -> int:
        if not self.results:
            output_path.write_text("", encoding="utf-8")
            return 0

        user_fields = set(self.requested_fields)

        if user_fields == {"ip"}:
            output_type = "ip"
        elif user_fields == {"domain"}:
            output_type = "domain"
        else:
            output_type = "url"

        count = 0
        with output_path.open("w", encoding="utf-8", newline="\n") as f:
            for r in self.results:
                if output_type == "ip":
                    if r.ip:
                        f.write(f"{r.ip}\n")
                        count += 1
                elif output_type == "domain":
                    if r.domain:
                        f.write(f"{r.domain}\n")
                        count += 1
                else:
                    if r.host:
                        f.write(f"{build_url(r)}\n")
                        count += 1
                    elif r.ip:
                        f.write(f"{r.ip}\n")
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
            raw_target_count = state.get("raw_target_count", target_count)
            max_size = state.get("max_size", 0)
            fill_percent = state.get("fill_percent", 0)
            target_note = (
                "数量限制"
                if max_size > 0 and target_count < raw_target_count
                else f"{int(fill_percent * 100)}%"
            )
            print(
                f"\n[*] 匹配总量: {total_estimated:,} | 目标: {target_count:,} ({target_note})"
            )
            print()

        elif event == EVENT_SKIP_ZERO_TARGET:
            finish_progress_line()
            print("[*] 目标为 0，跳过批量抓取")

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
            fill_percent = state.get("fill_percent", 0)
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
                percent = (
                    int(fetched / total_estimated * 100) if total_estimated > 0 else 0
                )
                print(
                    f"[*] {GREEN}查询完成{RESET} (API消耗: {RED}{total_quota_used}{RESET} 配额)"
                )
                print(
                    f"[*] 获取数据: {GREEN}{fetched:,}{RESET} 条 (覆盖率 ~{percent}%)"
                )
                if target_count != total_estimated:
                    print(f"[*] 有效目标: {CYAN}{target_count:,}{RESET} 条")
                print(f"[*] 独立 IP: {CYAN}{unique_ips:,}{RESET}")
            else:
                print(f"[*] 获取数据: {GREEN}{fetched:,}{RESET} 条")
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
  %(prog)s "domain=baidu.com" -l max -o all.csv   # 导出全部匹配数据
  %(prog)s "ip=1.1.1.1/24" -json -o ips.json      # 输出 JSON 格式
  %(prog)s "domain=baidu.com" -f "ip,port"        # 指定查询字段
  %(prog)s --icon https://example.com              # 查询使用相同图标的网站（同框架/同产品）
  %(prog)s --icon https://example.com "port=443"   # Icon 同款 + 附加过滤条件
  %(prog)s --icon ./favicon.ico -l max -csv        # 本地 icon 文件直接导出
  %(prog)s -c                                      # 快速检测账户状态
  %(prog)s -w --config official.toml              # 指定配置文件启动 Web UI
        """,
    )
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
        help="最大返回数量，支持 >10000 或 'max'（导出全部）",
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
        "--fill",
        type=float,
        default=0.8,
        help="多次查询完成百分比（(0, 1]），仅 -l>10000 或 max 时生效",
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


def print_account_status(client: FofaClient | HunterClient):
    """检查并打印账号状态"""
    try:
        user_info = client.get_usage()
        if user_info:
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
    except FofaAPIError as e:
        print(f"[!] 用量检查失败: {_redact_sensitive(e, client.key)}", file=sys.stderr)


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

        if not any([args.csv, args.txt, args.json]):
            args.csv = True

        args.output = determine_output_filename(args, prefix="fofa_batch")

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
    except FofaAPIError as e:
        print(f"[-] API 错误: {_redact_sensitive(e, client.key)}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"[-] 错误: {_redact_sensitive(e, client.key)}", file=sys.stderr)
        sys.exit(1)


def handle_icon_mode(client: FofaClient, args):
    """Icon 同款查询：提取目标 favicon 的 icon_hash 后走单查询链路"""
    try:
        info = resolve_icon(args.icon)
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
    if not any([args.csv, args.txt, args.json]):
        args.csv = True

    args.output = determine_output_filename(args, prefix="fofa_results")

    try:
        is_max, limit_value = parse_limit_value(args.limit)

        if args.verbose:
            print(f"[*] 查询: {args.query}")
            print(f"[*] 数量限制: {'无限制(max)' if is_max else limit_value}")

        query_fields = _merge_dedup_fields(args.fields, args.dedup)

        if limit_value > 10000 or is_max:
            max_size = 0 if is_max else limit_value
            if args.full:
                print(f"[*] 搜索全部数据（不止一年）")
            if args.verbose:
                print(f"[*] 目标: {int(args.fill * 100)}%")
            stats = client.search_all_efficient(
                args.query,
                max_size=max_size,
                fields=query_fields,
                fill_percent=args.fill,
                full=args.full,
                progress_callback=create_console_progress_callback(),
            )
        else:
            stats = client.search(
                args.query, size=limit_value, fields=query_fields, full=args.full
            )

        results = stats.results

        print(f"[*] 找到 {YELLOW}{stats.total:,}{RESET} 条匹配结果")

        if not results:
            print("[-] 没有找到结果")
            sys.exit(0)

        export_results(results, args)

    except FofaAPIError as e:
        print(f"[-] API 错误: {_redact_sensitive(e, client.key)}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"[-] 错误: {_redact_sensitive(e, client.key)}", file=sys.stderr)
        sys.exit(1)


# ============ Web UI 相关 ============

_export_tasks: dict = {}
_export_lock = threading.Lock()
_EXPORT_TASK_TTL = 1800  # 终态任务完成 30 分钟后自动清理
_MAX_REQUEST_BODY = 8 * 1024 * 1024  # Web API 请求体上限，挡住异常 Content-Length
_export_cleanup_thread: Optional[threading.Thread] = None
_export_cleanup_stop = threading.Event()


def _remove_web_export_files(files: dict) -> None:
    for filepath in files.values():
        try:
            Path(filepath).unlink(missing_ok=True)
        except OSError:
            pass


def _cleanup_export_tasks():
    """清理过期的导出任务及其临时文件，防止内存和磁盘泄漏。

    TTL 从任务完成时刻（finished_at）起算而非创建时刻，保证运行超过
    30 分钟的深度导出完成后仍有完整的 30 分钟下载窗口。
    """
    now = time.time()
    expired = []
    with _export_lock:
        for tid, task in list(_export_tasks.items()):
            if task.status in ("done", "error") and (
                now - (task.finished_at or task.created_at)
            ) > _EXPORT_TASK_TTL:
                expired.append(dict(task.output_files))
                del _export_tasks[tid]
    for files in expired:
        _remove_web_export_files(files)


def _cleanup_loop() -> None:
    """后台循环：每 60 秒清理一次过期任务与临时文件。

    仅 Web UI 模式下启动（`start_export_cleanup_timer`），
    随服务器关闭时停止（`stop_export_cleanup_timer`）。
    """
    while not _export_cleanup_stop.wait(60):
        _cleanup_export_tasks()


def start_export_cleanup_timer() -> None:
    """启动后台 TTL 清理线程（幂等）。"""
    global _export_cleanup_thread
    if _export_cleanup_thread and _export_cleanup_thread.is_alive():
        return
    _export_cleanup_stop.clear()
    t = threading.Thread(target=_cleanup_loop, daemon=True, name="export-cleanup")
    t.start()
    _export_cleanup_thread = t


def stop_export_cleanup_timer() -> None:
    """停止后台 TTL 清理线程。"""
    _export_cleanup_stop.set()


def _has_running_export_task() -> bool:
    """是否已有未取消的导出/批量任务在运行。

    前端已限制单页一个任务，这里在服务端兜底，防止多标签页或脚本
    并发多个任务、各自独立限流地消耗 FOFA 配额。已请求取消的任务
    不再计入（其线程即将退出）。

    注意：调用方必须已持有 _export_lock——与任务注册放在同一临界区，
    避免检查与注册之间被并发请求插入（TOCTOU）。
    """
    return any(
        t.status == "running" and not t.cancelled for t in _export_tasks.values()
    )


def _finish_export_task(task_id: str, status: str, **fields) -> None:
    """在锁内将任务置为终态（done/error）并记录完成时间。

    集中处理终态迁移，保证 finished_at 与 status 同步写入，
    TTL 清理据此起算。
    """
    discarded_files = {}
    with _export_lock:
        task = _export_tasks.get(task_id)
        if task:
            # 写文件期间也可能收到取消；与终态发布一起裁决，关闭最后一段竞态。
            if status == "done":
                if task.discard or (
                    task.cancelled and not fields.get("fetched", task.fetched)
                ):
                    status = "error"
                    discarded_files = fields.get("output_files", {})
                    fields.update(error="已取消", partial=False, output_files={})
                elif task.cancelled:
                    fields["partial"] = True
            task.finished_at = time.time()
            for name, value in fields.items():
                setattr(task, name, value)
            # 轮询看到终态时，结果字段已就绪。
            task.status = status
    _remove_web_export_files(discarded_files)


def _start_export_thread(task_id: str, target: Callable, args: tuple) -> None:
    """启动导出/批量任务线程；启动失败时将已注册任务就地置为终态。

    任务注册先于线程启动：start() 失败（如线程资源耗尽）时若任务
    停留在 running，会永久卡住服务端并发守卫。失败时置为 error 后
    原样抛出，由调用方返回错误响应。
    """
    thread = threading.Thread(target=target, args=args, daemon=True)
    try:
        thread.start()
    except Exception:
        _finish_export_task(task_id, "error", error="任务线程启动失败")
        raise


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
    output_files: dict = field(default_factory=dict)
    error: str = ""
    partial: bool = False
    created_at: float = field(default_factory=time.time)
    finished_at: float = 0.0
    cancelled: bool = False
    discard: bool = False
    account_name: str = ""


def _redact_sensitive(text: object, *secrets: str) -> str:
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
    return re.sub(r"(key=)[^&\s]+", r"\1***", safe_text, flags=re.IGNORECASE)


def _make_task_cancel_check(task_id: str):
    """构造任务的取消检查函数：供 _sleep_interruptible 在限流/重试休眠中
    及时响应「取消导出」，语义与进度回调中的取消一致。"""

    def cancel_check() -> bool:
        with _export_lock:
            task = _export_tasks.get(task_id)
            return bool(task and task.cancelled)

    return cancel_check


def _create_web_progress_callback(task_id: str):
    def progress_callback(state: dict):
        cancelled = False
        with _export_lock:
            task = _export_tasks.get(task_id)
            if not task:
                return
            cancelled = task.cancelled
            discard = task.discard
            event = state.get("event")
            if event == EVENT_NO_MATCH:
                task.message = "未找到匹配数据"
                task.progress = 0.99
            elif event == EVENT_INIT:
                task.total_estimated = state.get("total_estimated", 0)
                task.target_count = state.get("target_count", 0)
                task.message = "正在按时间游标分批拉取数据"
            elif event == EVENT_PROGRESS:
                task.fetched = state.get("fetched", 0)
                task.total_estimated = state.get("total_estimated", 1)
                task.target_count = state.get("target_count", task.target_count)
                task.total_quota_used = state.get("total_quota_used", 0)
                if not cancelled:
                    target_count = task.target_count or task.total_estimated
                    task.progress = min(task.fetched / max(target_count, 1), 0.99)
            elif event == EVENT_RETRY:
                stage = state.get("stage", "request")
                batch_num = state.get("batch_num", 0)
                attempt = state.get("attempt", 0)
                max_attempts = state.get("max_attempts", 0)
                rate_limit = state.get("rate_limit", 0)
                label = "统计总量" if stage == "count" else f"批次 {batch_num}"
                task.message = (
                    f"{label} 请求失败，正在重试 {attempt}/{max_attempts - 1}；"
                    f"后续间隔 {rate_limit:.1f}s"
                )
            elif event == EVENT_TARGET_REACHED:
                task.progress = 0.99
                task.fetched = state.get("fetched", 0)
                task.message = "已达到目标数量，正在整理文件"
            elif event == EVENT_DONE:
                task.progress = 0.99
                if state.get("interrupted"):
                    task.partial = True
                    task.message = "部分结果已获取，正在生成导出文件"
                else:
                    task.message = "正在生成导出文件"
                task.fetched = state.get("fetched", 0)
                task.unique_ips = state.get("unique_ips", 0)
                task.total_quota_used = state.get("total_quota_used", 0)
        if cancelled and (discard or event not in (EVENT_INTERRUPTED, EVENT_DONE)):
            raise KeyboardInterrupt()

    return progress_callback


def _create_web_batch_progress_callback(
    task_id: str, batch_idx: int, total_queries: int, base_count: int,
    base_quota_used: int,
):
    def progress_callback(state: dict):
        with _export_lock:
            task = _export_tasks.get(task_id)
            if not task:
                return
            event = state.get("event")
            if task.cancelled and (task.discard or event not in (EVENT_INTERRUPTED, EVENT_DONE)):
                raise KeyboardInterrupt()

            task.current_target = batch_idx + 1
            task.total_targets = total_queries
            if event == EVENT_INIT:
                task.current_total_estimated = state.get("total_estimated", 0)
                task.current_target_count = state.get("target_count", 0)
            elif event == EVENT_PROGRESS:
                task.current_fetched = state.get("fetched", 0)
                task.current_total_estimated = state.get("total_estimated", 0)
                task.current_target_count = state.get(
                    "target_count", task.current_target_count
                )
                task.total_quota_used = base_quota_used + state.get("total_quota_used", 0)
            elif event == EVENT_RETRY:
                attempt = state.get("attempt", 0)
                max_attempts = state.get("max_attempts", 0)
                rate_limit = state.get("rate_limit", 0)
                task.message = (
                    f"目标 {batch_idx + 1}/{total_queries} 请求失败，正在重试 "
                    f"{attempt}/{max_attempts - 1}；后续间隔 {rate_limit:.1f}s"
                )
            elif event == EVENT_DONE:
                task.current_fetched = state.get("fetched", task.current_fetched)
                task.total_quota_used = base_quota_used + state.get("total_quota_used", 0)

            current_target = task.current_target_count or task.current_total_estimated
            current_ratio = min(task.current_fetched / max(current_target, 1), 1)
            task.progress = min((batch_idx + current_ratio) / max(total_queries, 1), 0.99)
            task.fetched = base_count + task.current_fetched
            if event != EVENT_RETRY:
                task.message = f"正在查询目标 {batch_idx + 1}/{total_queries}"

    return progress_callback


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


def _web_export_dir() -> Path:
    """Web 导出临时目录。收成仅当前用户可进入，避免共享机器上其他用户读到结果。"""
    output_dir = Path(tempfile.gettempdir()) / "fofa_web_exports"
    output_dir.mkdir(exist_ok=True)
    try:
        os.chmod(output_dir, 0o700)
    except OSError:
        pass
    return output_dir


def _restrict_export_file(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _write_web_exports(prefix: str, results: list, fields: str) -> dict:
    """把同一批结果写成 CSV/JSON/TXT，返回格式到路径的映射。"""
    output_dir = _web_export_dir()
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    exporter = Exporter(results, fields=fields)
    output_files = {}
    try:
        for fmt in ("csv", "json", "txt"):
            path = unique_path(output_dir / f"{prefix}_{timestamp}.{fmt}", reserve=True)
            # 独占创建后记录路径，失败时也能清理当前只写了一部分的文件。
            output_files[fmt] = str(path)
            getattr(exporter, f"export_{fmt}")(path)
            _restrict_export_file(path)
    except BaseException:
        _remove_web_export_files(output_files)
        raise
    return output_files


# 成功的轮询与浏览器探测不进 CLI。页面本身在短时间内的重复打开也合并成一行。
_WEB_QUIET_PATHS = frozenset({"/api/progress", "/api/config"})
_WEB_LOG_METHOD_WIDTH = 6
_WEB_LOG_PATH_WIDTH = 24
_WEB_LOG_STATUS_WIDTH = 7  # 容纳 “dropped” 这类非数字状态，来源 IP 列保持对齐
_WEB_HOME_BURST_SEC = 30.0
_web_log_lock = threading.Lock()
_web_home_seen: dict[tuple[str, int], float] = {}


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


def _homepage_burst(method: str, target: str, status: Optional[int], peer: str) -> bool:
    """同一来源短时间反复打开页面时只保留第一行。"""
    if method.upper() != "GET" or target != "/" or status is None or status >= 400:
        return False
    now = time.monotonic()
    key = (peer, status)
    with _web_log_lock:
        last = _web_home_seen.get(key)
        _web_home_seen[key] = now
        if len(_web_home_seen) > 64:
            cutoff = now - _WEB_HOME_BURST_SEC
            for stale in [item for item, seen in _web_home_seen.items() if seen < cutoff]:
                _web_home_seen.pop(stale, None)
        return last is not None and (now - last) < _WEB_HOME_BURST_SEC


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


def _write_web_log(line: str) -> None:
    with _web_log_lock:
        sys.stderr.write(line)
        sys.stderr.flush()


# ============ 账户信息缓存与本地计次（/api/info） ============
# FOFA 的账户信息接口与搜索共用频率限制：搜索高峰期 /api/info 频繁失败，
# 右上角账户状态跟着显示异常。策略：
# - 进程内缓存最近一次成功的账户信息，接口一律先回缓存；
# - 每次 search 按返回条数本地累计（_note_quota_used），回缓存时从中转站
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
_account_info_lock = threading.Lock()


@dataclass
class _AccountInfo:
    data: Optional[dict] = None
    fetched_at: float = 0.0
    error: str = ""
    inflight: bool = False
    rows: int = 0
    queries: int = 0
    quota_mark: int = 0
    query_mark: int = 0


_account_info_states: dict[str, _AccountInfo] = defaultdict(_AccountInfo)


def _note_quota_used(rows: int, client: FofaClient) -> None:
    scope = _preview_cache_scope(client.base_url, client.key)
    with _account_info_lock:
        state = _account_info_states[scope]
        state.rows += max(int(rows), 0)
        state.queries += 1


def _reset_account_info_state() -> None:
    """清空账户信息缓存与本地计次。测试隔离用。"""
    with _account_info_lock:
        _account_info_states.clear()


def _web_idle_for_account_refresh() -> bool:
    """闲时 = 没有导出/批量任务在跑，账户信息刷新不与搜索抢频率限制。"""
    with _export_lock:
        return not _has_running_export_task()


def _fetch_account_info(client: FofaClient | HunterClient, state: _AccountInfo) -> dict:
    """刷新已标记为 inflight 的账号，保留该账号最近一次成功的数据。"""
    now = time.time()
    payload = None
    error = ""
    try:
        info = client.get_usage()
        payload = {"server_ok": True}
        for name in _ACCOUNT_INFO_FIELDS:
            if name not in info:
                continue
            value = info[name]
            if isinstance(value, str):
                value = _redact_sensitive(value, client.key)
            if value is None or isinstance(value, (str, int, float)):
                payload[name] = value
        return payload
    except FofaAPIError as e:
        error = _redact_sensitive(str(e), client.key) or "账户信息获取失败"
        return {"server_ok": False, "error": error}
    finally:
        with _account_info_lock:
            state.fetched_at = now
            state.error = error
            state.inflight = False
            if payload is not None:
                state.data = payload
                state.quota_mark = state.rows
                state.query_mark = state.queries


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
    return (int(time.time()) - int(issued)) < WEB_AUTH_TOKEN_TTL


# 登录失败全局限流（所有客户端共享一份计数）：滑动窗口内失败超过阈值后进入
# 冷却。冷却期间新的失败请求直接快速拒绝——单请求 sleep(1) 在
# ThreadingHTTPServer（每连接一线程）下不构成全局限流：并行连接各自休眠仍可
# 全速爆破，还会占满线程。冷却期不再逐请求 sleep，线程立即释放，同时把并行
# 爆破的有效速率压到窗口阈值。
# 是否 sleep 必须与记账在同一把锁里决定。先放开锁再比对密钥、失败后再记账的话，
# 并行请求会同时看到空窗口，全部 sleep(1)，阈值挡不住线程占用。
_WEB_AUTH_LOGIN_WINDOW = 60.0  # 失败统计窗口（秒）
_WEB_AUTH_LOGIN_MAX_FAILS = 5  # 窗口内允许的失败次数
_WEB_AUTH_LOGIN_COOLDOWN = 60.0  # 达到阈值后的冷却时长（秒）

_web_login_fails: list[float] = []  # 窗口内的失败时间戳
_web_login_lock = threading.Lock()


def _prune_login_fails(now: float) -> float:
    """清理过期失败并返回剩余冷却秒数。调用方须已持有 _web_login_lock。"""
    while _web_login_fails and now - _web_login_fails[0] > _WEB_AUTH_LOGIN_WINDOW:
        _web_login_fails.pop(0)
    if len(_web_login_fails) >= _WEB_AUTH_LOGIN_MAX_FAILS:
        return max(
            0.0,
            _WEB_AUTH_LOGIN_COOLDOWN - (now - _web_login_fails[-1]),
        )
    return 0.0


def _login_cooldown_remaining(now: float) -> float:
    """返回登录冷却剩余秒数；0 表示当前不在冷却期。顺带清理过期记录。"""
    with _web_login_lock:
        return _prune_login_fails(now)


def _register_login_fail(now: float) -> bool:
    """记一次登录失败。窗口已满时不追加并返回 False，调用方应快速 429 而不是 sleep。"""
    with _web_login_lock:
        _prune_login_fails(now)
        if len(_web_login_fails) >= _WEB_AUTH_LOGIN_MAX_FAILS:
            return False
        _web_login_fails.append(now)
        return True


def _reset_login_fails() -> None:
    with _web_login_lock:
        _web_login_fails.clear()


WEB_LOGIN_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>FOFATOTO - 访问鉴权</title>
<style>
:root{--primary-dark:#0f2440;--accent:#3182ce;--accent-hover:#2b6cb0;--accent-border:rgba(49,130,206,0.3);--bg:#e6e9ee;--card-bg:#fff;--text:#1a202c;--text-secondary:#64748b;--border:#d0d5dd;--danger:#dc2626}
*{box-sizing:border-box;margin:0;padding:0}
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
        "/api/search": "_handle_search",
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
        target = _web_log_target(getattr(self, "path", "") or "/")
        status = _http_status_code(code)
        if _web_access_quiet(target.split("?", 1)[0], status):
            return
        method = getattr(self, "command", None) or "-"
        peer = _web_peer_label(getattr(self, "client_address", None))
        if _homepage_burst(method, target, status, peer):
            return
        _write_web_log(_format_web_access(method, target, code, peer))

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
        _write_web_log(f"[web] {prefix}{message}\n")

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
            _write_web_log(_format_web_access(method, target, "dropped", peer))

    def _send_json(
        self,
        data: dict,
        status: int = 200,
        extra_headers: Optional[list] = None,
    ):
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        for name, value in extra_headers or []:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(json.dumps(data, ensure_ascii=False).encode("utf-8"))

    def _request_web_secret(self) -> str:
        config = self._request_config or getattr(self, "config_manager", None)
        secret = getattr(config, "web_auth_secret", "")
        return secret if isinstance(secret, str) else ""

    def _safe_error(self, error, client: FofaClient | HunterClient | None = None) -> str:
        return _redact_sensitive(error, client.key if client else "", self._request_web_secret())

    def _send_error(
        self, error, status: int = 200, data: Optional[dict] = None, *,
        client: FofaClient | HunterClient | None = None,
    ):
        payload = {"success": False, "error": self._safe_error(error, client)}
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
        self.end_headers()
        self.wfile.write(html.encode("utf-8"))

    def _send_file(self, path: Path, filename: str):
        if not path.exists():
            self._send_json({"success": False, "error": "File not found"}, 404)
            return
        try:
            size = path.stat().st_size
        except OSError:
            self._send_json({"success": False, "error": "File not found"}, 404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        # 分块流式写回：大导出文件下载不再整读进内存
        with path.open("rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)

    def _read_body(self) -> dict:
        length = _request_body_length(self.headers.get("Content-Length"))
        if length == 0:
            return {}
        body = self.rfile.read(length)
        try:
            data = json.loads(body.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            raise FofaAPIError(f"Invalid request body: {e}")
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
        remaining = _login_cooldown_remaining(now)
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
            if not _register_login_fail(now):
                remaining = _login_cooldown_remaining(now)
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
        _reset_login_fails()  # 登录成功即清账，不把历史失败留给下一个合法用户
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
        self._send_json(
            {"success": True, "data": data},
            extra_headers=[("Cache-Control", "no-store")],
        )

    def _handle_info(self, parsed=None):
        account, data = self._requested_account_status(parsed)
        if account is None:
            data["server_ok"] = False
        else:
            data.update(self._account_info_payload(account.make_client()))
        self._send_json(
            {"success": True, "data": data},
            extra_headers=[("Cache-Control", "no-store")],
        )

    def _account_info_payload(self, client: FofaClient | HunterClient) -> dict:
        """按凭据分别缓存；同一账号只允许一个余额请求在途。"""
        now = time.time()
        provider = "hunter" if isinstance(client, HunterClient) else "fofa"
        scope = _preview_cache_scope(client.base_url, client.key, provider)
        idle = _web_idle_for_account_refresh()
        with _account_info_lock:
            state = _account_info_states[scope]
            first = state.fetched_at == 0.0
            ttl = _ACCOUNT_INFO_FAIL_TTL if state.error else _ACCOUNT_INFO_TTL
            refresh = not state.inflight and (first or (idle and now - state.fetched_at >= ttl))
            if refresh:
                state.inflight = True
            payload = _account_cached_payload(now, state)
            payload["pending_refresh"] = state.inflight
        if refresh and first:
            return _fetch_account_info(client, state)
        if refresh:
            try:
                threading.Thread(
                    target=_fetch_account_info,
                    args=(client, state),
                    daemon=True,
                    name="account-info-refresh",
                ).start()
            except RuntimeError:
                with _account_info_lock:
                    state.inflight = False
                payload["pending_refresh"] = False
        return payload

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

            try:
                size = int(body.get("size", 100))
            except (TypeError, ValueError):
                size = 100
            size = max(1, min(size, 10000))
            if isinstance(client, HunterClient):
                provider = "hunter"
                columns = _field_names(body.get("fields") or "") or HUNTER_DEFAULT_FIELD_LIST
                stats = client.search(query, size=size, fields=columns)
                results = stats.results
            else:
                provider = "fofa"
                fields = body.get("fields") or DEFAULT_FIELDS
                full = bool(body.get("full", False))
                stats = client.search(query, size=size, fields=fields, full=full)
                columns = [f.strip() for f in fields.split(",") if f.strip()]
                has_url = "url" in columns
                results = []
                for r in stats.results:
                    d = r.to_dict()
                    if has_url:
                        d["url"] = build_url(r)
                    results.append(d)

            self._send_json(
                {
                    "success": True,
                    "data": {
                        "total": stats.total,
                        "unique_ips": stats.unique_ips,
                        "columns": columns,
                        "results": results,
                        "provider": provider,
                        "account_name": client.account_name,
                        "account_id": client.account_id,
                        "cache_scope": _preview_cache_scope(client.base_url, client.key, provider),
                    },
                }
            )
        except Exception as e:
            self._send_error(e, client=client)

    def _handle_icon(self, parsed=None):
        try:
            body = self._read_body()
            target = str(body.get("target", "")).strip()
            if not target:
                self._send_error("Target is required")
                return
            info = resolve_icon_cached(target)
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
        client = None
        try:
            client = self._require_client(parsed)
            if not client:
                return
            body = self._read_body()
            query = body.get("query", "")
            if not query:
                self._send_error("Query is required")
                return

            fields = body.get("fields") or DEFAULT_FIELDS
            try:
                fill_percent = float(body.get("fill_percent", 0.8))
            except (TypeError, ValueError):
                fill_percent = 0.8
            if not (0 < fill_percent <= 1):
                fill_percent = 0.8
            try:
                max_size = int(body.get("max_size", 0))
            except (TypeError, ValueError):
                max_size = 0
            if max_size < 0:
                max_size = 0
            full = bool(body.get("full", False))

            task_id = uuid.uuid4().hex[:12]
            task = ExportTask(task_id=task_id, kind="export", account_name=client.account_name)

            _cleanup_export_tasks()
            # 检查与注册在同一临界区，防止两个并发请求同时通过检查
            with _export_lock:
                blocked = _has_running_export_task()
                if not blocked:
                    _export_tasks[task_id] = task
            if blocked:
                self._send_error("已有导出任务正在运行，请先取消或等待完成")
                return

            _start_export_thread(
                task_id,
                self._run_export_task,
                (task_id, client, query, fields, fill_percent, max_size, full, self._request_web_secret()),
            )

            self._send_json({"success": True, "task_id": task_id})
        except Exception as e:
            self._send_error(e, client=client)

    def _run_export_task(self, task_id, client, query, fields, fill_percent, max_size, full, web_secret=""):
        try:
            stats = client.search_all_efficient(
                query,
                max_size=max_size,
                fields=fields,
                fill_percent=fill_percent,
                full=full,
                progress_callback=_create_web_progress_callback(task_id),
                cancel_check=_make_task_cancel_check(task_id),
            )

            cancelled = False
            discard = False
            with _export_lock:
                task = _export_tasks.get(task_id)
                if task:
                    cancelled = task.cancelled
                    discard = task.discard

            if discard:
                _finish_export_task(task_id, "error", error="已取消")
                return

            if not stats.results and cancelled:
                _finish_export_task(task_id, "error", error="已取消")
                return

            output_files = _write_web_exports("fofa_export", stats.results, fields)

            _finish_export_task(
                task_id,
                "done",
                progress=1.0,
                partial=cancelled or stats.partial,
                fetched=len(stats.results),
                total_estimated=stats.total,
                total_quota_used=stats.total_quota_used,
                unique_ips=stats.unique_ips,
                output_files=output_files,
            )
        except KeyboardInterrupt:
            _finish_export_task(task_id, "error", error="已取消")
        except Exception as e:
            _finish_export_task(task_id, "error", error=_redact_sensitive(e, client.key, web_secret))

    def _handle_progress(self, parsed):
        params = parse_qs(parsed.query)
        task_id = params.get("task_id", [None])[0]

        if not task_id:
            self._send_error("task_id required")
            return

        with _export_lock:
            task = _export_tasks.get(task_id)

        if not task:
            self._send_error("Task not found")
            return

        self._send_json(
            {
                "success": True,
                "data": {
                    "status": task.status,
                    "kind": task.kind,
                    "account_name": task.account_name,
                    "progress": task.progress,
                    "message": task.message,
                    "fetched": task.fetched,
                    "total_estimated": task.total_estimated,
                    "target_count": task.target_count,
                    "unique_ips": task.unique_ips,
                    "total_quota_used": task.total_quota_used,
                    "current_target": task.current_target,
                    "total_targets": task.total_targets,
                    "current_fetched": task.current_fetched,
                    "current_total_estimated": task.current_total_estimated,
                    "current_target_count": task.current_target_count,
                    "failed_count": task.failed_count,
                    "partial": task.partial,
                    "elapsed_seconds": max(0, int(time.time() - task.created_at)),
                    "error": task.error,
                },
            }
        )

    def _handle_export_download(self, parsed):
        params = parse_qs(parsed.query)
        task_id = params.get("task_id", [None])[0]
        fmt = params.get("format", ["csv"])[0]

        with _export_lock:
            task = _export_tasks.get(task_id)

        if not task:
            self._send_error(
                "导出任务不存在或已过期（任务完成后约 30 分钟自动清理），请重新导出", 404
            )
            return
        if task.status != "done":
            self._send_error("Export not ready", 404)
            return

        filepath = task.output_files.get(fmt)
        if not filepath:
            self._send_error(f"No {fmt} file", 404)
            return

        path = Path(filepath)
        self._send_file(path, path.name)

    def _handle_batch(self, parsed=None):
        client = None
        try:
            client = self._require_client(parsed)
            if not client:
                return
            body = self._read_body()
            base_query = body.get("base_query", "")
            targets = normalize_batch_targets(body.get("targets", []))
            placeholder = body.get("placeholder", "{}")
            fields = body.get("fields") or DEFAULT_FIELDS
            try:
                fill_percent = float(body.get("fill_percent", 0.8))
            except (TypeError, ValueError):
                fill_percent = 0.8
            if not (0 < fill_percent <= 1):
                fill_percent = 0.8
            try:
                max_size = int(body.get("max_size", 0))
            except (TypeError, ValueError):
                max_size = 0
            if max_size < 0:
                max_size = 0

            if not base_query or not targets:
                self._send_error("Base query and targets required")
                return

            queries = expand_placeholder_query(base_query, targets, placeholder)

            task_id = uuid.uuid4().hex[:12]
            task = ExportTask(
                task_id=task_id,
                kind="batch",
                total_targets=len(queries),
                target_count=len(queries),
                account_name=client.account_name,
            )

            _cleanup_export_tasks()
            # 检查与注册在同一临界区，防止两个并发请求同时通过检查
            with _export_lock:
                blocked = _has_running_export_task()
                if not blocked:
                    _export_tasks[task_id] = task
            if blocked:
                self._send_error("已有导出任务正在运行，请先取消或等待完成")
                return

            _start_export_thread(
                task_id,
                self._run_batch_task,
                (task_id, client, queries, fields, fill_percent, max_size, self._request_web_secret()),
            )

            self._send_json({"success": True, "task_id": task_id})
        except Exception as e:
            self._send_error(e, client=client)

    def _run_batch_task(self, task_id, client, queries, fields, fill_percent, max_size=0, web_secret=""):
        try:
            all_results = []
            total_queries = len(queries)
            failed_count = 0
            total_quota_used = 0
            partial = False
            cancelled = False
            cancel_check = _make_task_cancel_check(task_id)

            try:
                for batch_idx, query in enumerate(queries):
                    base_count = len(all_results)
                    with _export_lock:
                        task = _export_tasks.get(task_id)
                        if task and task.cancelled:
                            raise KeyboardInterrupt()
                        if task:
                            task.current_target = batch_idx + 1
                            task.total_targets = total_queries
                            task.current_fetched = 0
                            task.current_total_estimated = 0
                            task.current_target_count = max_size if 0 < max_size <= 10000 else 0
                            task.message = f"正在查询目标 {batch_idx + 1}/{total_queries}"

                    stats = None
                    try:
                        # 与 CLI 批量一致：上限不超过单次查询上限时不做时间游标，
                        # 否则每个目标都会先探测再额外等待限流。
                        if 0 < max_size <= 10000:
                            stats = client.search(
                                query,
                                size=max_size,
                                fields=fields,
                                cancel_check=cancel_check,
                            )
                        else:
                            stats = client.search_all_efficient(
                                query,
                                max_size=max_size,
                                fields=fields,
                                fill_percent=fill_percent,
                                progress_callback=_create_web_batch_progress_callback(
                                    task_id, batch_idx, total_queries, base_count,
                                    total_quota_used,
                                ),
                                cancel_check=cancel_check,
                            )
                        all_results.extend(stats.results)
                        total_quota_used += stats.total_quota_used
                        partial = partial or stats.partial
                    except FofaAPIError:
                        failed_count += 1

                    progress = (batch_idx + 1) / total_queries
                    with _export_lock:
                        task = _export_tasks.get(task_id)
                        if task:
                            task.progress = progress
                            task.fetched = len(all_results)
                            task.current_fetched = len(stats.results) if stats else 0
                            task.message = f"正在查询目标 {batch_idx + 1}/{total_queries}"
                            task.failed_count = failed_count
                            task.total_quota_used = total_quota_used

                    if batch_idx < total_queries - 1:
                        # 目标间隔同样可被取消中断，补齐批量模式的取消响应
                        _sleep_interruptible(2, cancel_check)
            except KeyboardInterrupt:
                cancelled = True

            # 最后一次请求返回后也检查取消；保存结果与正常完成共用写入路径，
            # 写文件失败时仍由外层 except 收尾，不留下 running 任务。
            with _export_lock:
                task = _export_tasks.get(task_id)
                cancelled = cancelled or bool(task and task.cancelled)
                discard = bool(task and task.discard)
            if discard or (cancelled and not all_results):
                _finish_export_task(task_id, "error", error="已取消")
                return

            # 一个结果都没有且每个目标都是 API 错误时记失败，不把空文件当成完成。
            # 成功但 0 条不计入 failed_count：只要不是全部 API 错误，就写出导出，
            # 有失败目标时标 partial。
            if total_queries and failed_count == total_queries and not all_results:
                _finish_export_task(
                    task_id,
                    "error",
                    fetched=0,
                    failed_count=failed_count,
                    error="全部目标查询失败",
                )
                return

            output_files = _write_web_exports("fofa_batch", all_results, fields)

            _finish_export_task(
                task_id,
                "done",
                progress=1.0,
                partial=cancelled or partial or failed_count > 0,
                fetched=len(all_results),
                output_files=output_files,
                failed_count=failed_count,
                total_quota_used=total_quota_used,
            )
        except KeyboardInterrupt:
            _finish_export_task(task_id, "error", error="已取消")
        except Exception as e:
            _finish_export_task(task_id, "error", error=_redact_sensitive(e, client.key, web_secret))

    def _handle_cancel(self, parsed=None):
        parsed = parsed or urlparse(self.path)
        params = parse_qs(parsed.query)
        task_id = params.get("task_id", [None])[0]
        discard = params.get("discard", ["0"])[0] == "1"

        with _export_lock:
            task = _export_tasks.get(task_id)
            if task:
                task.cancelled = True
                if discard:
                    task.discard = True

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
        _write_web_log(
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

        # _FofaHTTPServer 继承 ThreadingHTTPServer，默认已启用 daemon_threads
        # 与 allow_reuse_address（HTTPServer 类属性），无需重复设置
        self.httpd = _FofaHTTPServer((self.host, self.port), FofaWebHandler)
        start_export_cleanup_timer()

        is_wildcard = self.host == "0.0.0.0"
        url_host = "127.0.0.1" if is_wildcard else self.host
        print(f"\n{GREEN}[*] Web UI 已启动: {CYAN}http://{url_host}:{self.port}{RESET}")
        if is_wildcard:
            for ip in _lan_ips():
                print(f"[*] 局域网访问: {CYAN}http://{ip}:{self.port}{RESET}")
        enabled, secret, startup_error = self.config_manager.web_auth_settings()
        auth_active = enabled and bool(secret)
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
        if self.host not in ("127.0.0.1", "localhost", "::1") and not enabled and not startup_error:
            print(
                f"{YELLOW}[!] 监听地址为非回环地址且访问鉴权未生效，"
                f"局域网内任何人可访问并使用你的 FOFA 配额；"
                f"建议在配置文件中开启 web_auth 访问鉴权{RESET}"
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
            stop_export_cleanup_timer()
            self.httpd.shutdown()


# ============ 主函数 ============


def main():
    # stdout 非 TTY 时 Python 默认块缓冲：docker logs / 重定向下，横幅和
    # Web 启动信息滞留在缓冲区，只能看到 stderr 的访问日志（stdout 缓冲
    # 在进程退出前都不落盘）。改为行缓冲，stdout 与 stderr 按时间顺序出现。
    if not INTERACTIVE_OUTPUT:
        try:
            sys.stdout.reconfigure(line_buffering=True)
        except Exception:
            pass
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
    print_account_status(client)

    if args.check:
        return

    if args.fill <= 0 or args.fill > 1:
        print("[!] --fill 取值范围必须在 (0, 1]", file=sys.stderr)
        sys.exit(1)

    if args.batch_file:
        handle_batch_mode(client, args)
    elif args.icon:
        handle_icon_mode(client, args)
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
    all_results = []
    total_queries = len(queries)
    is_max, limit_value = parse_limit_value(args.limit)
    query_fields = _merge_dedup_fields(args.fields, args.dedup)
    use_deep = limit_value > 10000 or is_max

    for idx, query in enumerate(queries, 1):
        query = query.strip()
        if not query:
            continue

        print(f"\n{CYAN}[{idx}/{total_queries}] 查询:{RESET} {query}")

        try:
            if use_deep:
                max_size = 0 if is_max else limit_value
                stats = client.search_all_efficient(
                    query,
                    max_size=max_size,
                    fields=query_fields,
                    fill_percent=args.fill,
                    full=args.full,
                    progress_callback=create_console_progress_callback(),
                )
            else:
                stats = client.search(
                    query, size=limit_value, fields=query_fields, full=args.full
                )

            all_results.extend(stats.results)
            print(f"    {GREEN}+{RESET} 获取 {len(stats.results)} 条结果")

        except FofaAPIError as e:
            print(f"    {RED}!{RESET} API 错误: {_redact_sensitive(e, client.key)}")
        except Exception as e:
            print(f"    {RED}!{RESET} 错误: {_redact_sensitive(e, client.key)}")

        if idx < total_queries:
            time.sleep(2)

    return all_results


def export_results(results, args):
    """导出结果"""
    output_path = Path(args.output)

    formats = []
    if args.csv:
        formats.append(("csv", ".csv", "CSV"))
    if args.txt:
        formats.append(("txt", ".txt", "TXT"))
    if args.json:
        formats.append(("json", ".json", "JSON"))

    exporter = Exporter(results, fields=args.fields, dedup_field=args.dedup)

    def resolve_output_path(suffix: str) -> Path:
        if len(formats) == 1:
            target = output_path
            if output_path.suffix.lower() != suffix:
                target = output_path.with_suffix(suffix)
            return unique_path(target)
        if output_path.suffix:
            target = output_path.with_suffix(suffix)
        else:
            target = output_path.parent / f"{output_path.name}{suffix}"
        return unique_path(target)

    if args.csv:
        csv_path = resolve_output_path(".csv")
        count = exporter.export_csv(csv_path)
        print(f"[+] 已导出 CSV: {csv_path} ({count} 条)")

    if args.txt:
        txt_path = resolve_output_path(".txt")
        count = exporter.export_txt(txt_path)
        print(f"[+] 已导出 TXT: {txt_path} ({count} 条)")

    if args.json:
        json_path = resolve_output_path(".json")
        count = exporter.export_json(json_path)
        print(f"[+] 已导出 JSON: {json_path} ({count} 条)")


if __name__ == "__main__":
    main()
